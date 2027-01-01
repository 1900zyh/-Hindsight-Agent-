// Two real primary SDK sessions share one staged public controller.
// All data is synthetic. The parent owns two explicitly bound storage objects.
import assert from 'node:assert/strict'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { Socket } from 'node:net'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'

const [root, upstream, sdk, repo, projectA, projectB] = process.argv.slice(2)
assert.equal(process.argv.length, 8)
const initialEnv = process.env, initialCwd = process.cwd()
const oldFetch = globalThis.fetch, oldConnect = Socket.prototype.connect
const receipt = { synthetic: true, providers: 'scripted', realModelCalls: 0, networkAttempts: 0,
  scriptedCalls: 0, status: 'running', actualCommands: false, sameController: false,
  memoryFailures: { a: [], b: [] }, actualUsers: [], publicLogs: {}, stages: {}, versions: {} }
const text = value => [{ type: 'text', text: value }]
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })
const pending = new Map(), handles = [], holds = [], lifecycles = []
let serial = 0, ctx, controllerPlugin, complete = false
function emit(value) { process.stdout.write(JSON.stringify(value) + '\n') }
function rejectPending() {
  for (const row of pending.values()) { clearTimeout(row.timer); row.reject(new Error('Parent channel unavailable')) }
  pending.clear()
}
lines.on('line', line => {
  try {
    const value = JSON.parse(line), row = pending.get(value.id)
    if (!row || value.type !== 'storage-result' || !value.result) throw new Error()
    pending.delete(value.id); clearTimeout(row.timer); row.resolve(value.result)
  } catch { rejectPending() }
})
lines.on('close', () => { if (!complete) rejectPending() })
function request(slot, operation, payload, { signal } = {}) {
  if (signal?.aborted) return Promise.reject(new Error('Memory operation cancelled'))
  const id = ++serial
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('Storage response timed out')) }, 30000)
    pending.set(id, { resolve, reject, timer })
    emit({ type: 'storage', id, slot, operation, payload })
  }).then(result => { signal?.throwIfAborted(); return result })
}
try {
  const cwdA = join(root, 'checkout-a'), cwdB = join(root, 'checkout-b'), home = join(root, 'home')
  for (const path of [cwdA, cwdB, home]) mkdirSync(path, { recursive: true })
  const config = join(home, 'synthetic.json')
  process.chdir(root)
  process.env = { SYSTEMROOT: initialEnv.SYSTEMROOT, WINDIR: initialEnv.WINDIR, PATH: initialEnv.PATH,
    HOME: home, USERPROFILE: home, APPDATA: home, LOCALAPPDATA: home, TEMP: root, TMP: root, TMPDIR: root,
    HINDSIGHT_CONFIG: config, MEMORY_GUARD_HOME: home, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => { receipt.networkAttempts++; throw new Error('Fixture network prohibited') }
  const load = name => import(pathToFileURL(join(repo, 'memory_guard/bridge', name + '.mjs')).href)
  const { identity } = await load('identity')
  const { stage } = await load('stage')
  const { stageDshController } = await load('dsh_controller_stage')
  const { createDshLifecycle } = await load('dsh_lifecycle')
  const { foldPreparedMessage } = await load('dsh_recovery')
  const stampA = identity('dsh', projectA, cwdA), stampB = identity('dsh', projectB, cwdB)
  writeFileSync(config, JSON.stringify({ autoInject: 'none', sessionContext: [],
    mapPathToBank: { [cwdA]: projectA, [cwdB]: projectB },
    harnesses: { dsh: { memoryGuardIdentities: { [projectA]: stampA, [projectB]: stampB } } } }))
  stage(upstream, join(root, 'plugin'))
  const staged = stageDshController(join(sdk, 'dsh-api-session-controller'), join(root, 'controller.mjs'))
  receipt.controllerSourceSha256 = staged.sourceSha256
  const services = ['dsh-session-persistence-jsonl', 'dsh-session-data-persisted', 'dsh-session-store',
    'dsh-session-projection', 'dsh-session-query', 'dsh-agent', 'dsh-system-prompt', 'dsh-tools',
    'dsh-tool-registry-native', 'dsh-agent-loop']
  const modules = {}
  for (const name of ['cordis', ...services]) {
    receipt.versions[name] = JSON.parse(readFileSync(join(sdk, name, 'package.json'), 'utf8')).version
    modules[name] = await import(pathToFileURL(join(sdk, name, 'lib/index.js')).href)
  }
  ctx = new modules.cordis.Context()
  ctx.provide('llm', { async prepareCall(selection) { return { config: selection, adapterDefaults: {},
    async *stream({ messages }) {
      assert.ok(messages.some(row => row.source?.kind === 'user'))
      receipt.scriptedCalls++
      yield { type: 'block-start', index: 0, blockType: 'text' }
      yield { type: 'text-delta', index: 0, text: 'scripted-ok' }
      yield { type: 'block-end', index: 0, block: text('scripted-ok')[0] }
      yield { type: 'finish', reason: { kind: 'stop' } }
    } } } })
  for (const name of services) {
    const module = modules[name]
    await ctx.plugin(module.default ?? module, name === 'dsh-session-persistence-jsonl' ?
      { root: join(root, 'sessions'), compression: 'none' } : name === 'dsh-tool-registry-native' ? { allow: [] } : {}).await()
  }
  ctx.provide('attachments', { imageLimits: {}, admitPromptContent: async content => content })
  ctx.provide('fileUploads', { registerAgentResolver() { return () => {} }, retirePrompt() {},
    bindPrompt() { return { commit() {}, [Symbol.dispose]() {} } } })
  ctx.provide('agentDefaultModel', { currentSelection: () => ({ provider: 'fixture', model: 'scripted' }) })
  ctx.provide('remoteAccess', { allows: () => true })
  ctx.provide('typert', { resources: { register() {} }, lookups: { configure() {} }, contexts: { configureHost() {} } })
  ctx.provide('typertGateway', {})
  ctx.provide('workspaceRegistry', { archivedSessionIds: [] })
  ctx.on('agent/error', ({ error }) => { process.stderr.write((error?.stack ?? 'Agent error') + '\n'); receipt.agentError = true })
  ctx.on('session/event', (session, event) => {
    if (event.type === 'user/message' && event.data.source.kind === 'user') receipt.actualUsers.push({
      sessionId: session.id, messageId: event.data.id, requestId: event.data.source.rpcId,
      text: event.data.content.map(part => part.text).join('\n') })
  })
  const { apply } = await import(pathToFileURL(join(root, 'plugin/dist/dsh.js')).href)
  await ctx.plugin({ name: 'hindsight', apply }).await()
  const { SessionController } = await import(pathToFileURL(staged.output).href)
  controllerPlugin = ctx.plugin(SessionController, {})
  await controllerPlugin.await()
  const controller = ctx.sessionController
  receipt.actualCommands = controller.commands.constructor.name === 'SessionCommandController'
  const owner = ctx.extend({ invocation: { peer: { principal: { kind: 'owner' } } } })
  receipt.agentDisposedEvents = []
  ctx.on('agent/disposed', event => { receipt.agentDisposedEvents.push(event.agent.id) })
  async function hold(agent) {
    const entered = Promise.withResolvers(), release = Promise.withResolvers()
    const work = agent.runMaintenance(async () => { entered.resolve(); await release.promise })
    const row = { release, work }; holds.push(row); await entered.promise; return row
  }
  const slots = {}
  async function addSlot(slot, project, cwd, scopeStamp) {
    const handle = await ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'scripted' } })
    handles.push(handle)
    const { agent } = handle, grants = new Map(), prepared = []
    const lifecycle = createDshLifecycle({ ctx, controller, agent, ownerPrimarySession: true, project, cwd, scopeStamp, identity,
      isAuthorized(admission) { return admission.session_id === agent.id && grants.get(admission.request_id) === admission.message_id },
      reviewOriginal(requestValue, message) {
        assert.equal(requestValue.sessionId, agent.id)
        grants.set(requestValue.requestId, message.id)
        return { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
          project_only: false, quoted: false, chunked: false, sensitive: [] },
          provenance: { version: 'v1', context: '', sources: [] }, topic: null }
      },
      async request(operation, payload, options) {
        const result = await request(slot, operation, payload, options)
        if (operation === 'prepare') prepared.push({ sequence: result.sequence, turn_id: result.turn_id,
          source_version: result.source_version, admission: payload.admission, message_digest: payload.message_digest })
        return result
      },
      onMemoryFailure(code) { receipt.memoryFailures[slot].push(code) },
    })
    slots[slot] = { project, agent, handle, grants, lifecycle, prepared, held: await hold(agent) }
    lifecycles.push(lifecycle)
  }
  await addSlot('a', projectA, cwdA, stampA)
  await addSlot('b', projectB, cwdB, stampB)
  receipt.sameController = true
  await Promise.all(Object.values(slots).map(row => row.lifecycle.start()))
  async function prompt(slot, requestId, body, signal = new AbortController().signal) {
    const row = slots[slot]
    assert.deepEqual(await owner.sessionController.prompt({ sessionId: row.agent.id, requestId, mode: 'queue',
      clientTimeZone: 'UTC', content: text(body) }, signal), { accepted: true })
  }
  await Promise.all([prompt('a', 'shared54', 'driver / version = A54'), prompt('b', 'shared54', 'driver / version = B54')])
  for (const row of Object.values(slots)) {
    assert.equal(row.lifecycle.acceptance('shared54').state, 'durable')
    assert.equal(row.prepared.length, 1)
    assert.equal(row.lifecycle.status().stored, 0)
    row.held.release.resolve()
  }
  await Promise.all(Object.values(slots).map(row => row.agent.whenIdle()))
  await Promise.all(Object.values(slots).map(row => row.lifecycle.flush()))
  assert.equal(receipt.scriptedCalls, 2)
  await Promise.all([prompt('a', 'shared54', 'driver / version = A54'), prompt('b', 'shared54', 'driver / version = B54')])
  assert.equal(receipt.scriptedCalls, 2)
  receipt.stages.initial = { a: slots.a.lifecycle.status(), b: slots.b.lifecycle.status() }
  slots.a.held = await hold(slots.a.agent)
  const cancelled = new AbortController()
  await prompt('a', 'cancel54', 'driver / version = CANCELEDA54', cancelled.signal)
  cancelled.abort()
  await prompt('b', 'cancel54', 'driver / version = NEXTB54')
  await slots.b.agent.whenIdle(); await slots.b.lifecycle.flush()
  assert.equal(slots.b.lifecycle.status().stored, 2)
  slots.a.held.release.resolve(); await slots.a.agent.whenIdle()
  assert.equal(slots.a.lifecycle.status().stored, 1)
  assert.equal(slots.a.lifecycle.status().intake.cancelled, 1)
  receipt.stages.cancelled = { a: slots.a.lifecycle.status(), b: slots.b.lifecycle.status() }
  slots.a.held = await hold(slots.a.agent)
  await prompt('a', 'revoke54', 'driver / version = REVOKEDA54')
  slots.a.grants.delete('revoke54')
  assert.equal((await request('a', 'control', { action: 'revoke' })).authorized, false)
  slots.a.held.release.resolve()
  await prompt('b', 'revoke54', 'driver / version = REVOKEB54')
  await Promise.all(Object.values(slots).map(row => row.agent.whenIdle()))
  await slots.b.lifecycle.flush()
  assert.equal(slots.b.lifecycle.status().stored, 3)
  assert.equal(slots.a.lifecycle.status().stored, 1)
  receipt.stages.revoked = { a: slots.a.lifecycle.status(), b: slots.b.lifecycle.status() }
  async function publicLog(slot, row) {
    const handle = await ctx.sessionPersistence.open(row.agent.id, 'read')
    try {
      const read = await handle.read(), log = { header: handle.header, inheritedEventCount: handle.inheritedEventCount, events: read.events }
      assert.deepEqual(log.events.map(event => event.seq), log.events.map((_, index) => index))
      receipt.publicLogs[slot] = { sessionId: log.header.id, inheritedEventCount: log.inheritedEventCount,
        events: log.events.length, actualRequests: log.events.filter(event => event.type === 'user/message' &&
          event.data.source.kind === 'user').map(event => event.data.source.rpcId),
        preparedStates: row.prepared.map(item => ({ requestId: item.admission.request_id,
          state: foldPreparedMessage(log, { ...item.admission, source_version: item.source_version, message_digest: item.message_digest }).state })) }
    } finally { await handle.close() }
  }
  assert.equal(await ctx.sessions.flush(slots.a.agent.session), true)
  await publicLog('a', slots.a)
  const disposedA = slots.a
  await disposedA.handle.dispose()
  assert.ok(receipt.agentDisposedEvents.includes(disposedA.agent.id))
  assert.equal(disposedA.lifecycle.status().state, 'revoked')
  assert.equal(disposedA.lifecycle.status().intake.disposed, true)
  await prompt('b', 'disposed54', 'driver / version = DISPOSEDB54')
  await slots.b.agent.whenIdle(); await slots.b.lifecycle.flush()
  assert.equal(slots.b.lifecycle.status().stored, 4)
  assert.deepEqual(slots.b.lifecycle.status().intake.errors, [])
  receipt.stages.agentDisposed = { a: disposedA.lifecycle.status(), b: slots.b.lifecycle.status() }
  assert.equal((await request('a', 'control', { action: 'grant' })).authorized, true)
  await addSlot('a', projectA, cwdA, stampA)
  await slots.a.lifecycle.start()
  slots.b.held = await hold(slots.b.agent)
  await Promise.all([prompt('a', 'unload54', 'driver / version = UNLOADEDA54'),
    prompt('b', 'unload54', 'driver / version = UNLOADB54')])
  for (const row of Object.values(slots)) assert.equal(row.lifecycle.acceptance('unload54').state, 'durable')
  await controllerPlugin.dispose()
  const operationsBeforeRejectedCalls = serial
  for (const row of Object.values(slots)) {
    assert.equal(row.lifecycle.status().intake.disposed, true)
    assert.equal(row.lifecycle.status().intake.controllerBound, false)
    await assert.rejects(row.lifecycle.recover())
    await assert.rejects(row.lifecycle.beforeRead())
    row.held.release.resolve()
  }
  assert.equal(serial, operationsBeforeRejectedCalls)
  receipt.controllerUnloadBlockedRecoveryAndRead = true
  receipt.controllerUnloadRejectedCallsAddedRpc = serial - operationsBeforeRejectedCalls
  await Promise.all(Object.values(slots).map(row => row.agent.whenIdle()))
  receipt.stages.controllerUnloaded = { a: slots.a.lifecycle.status(), b: slots.b.lifecycle.status() }
  for (const row of Object.values(slots)) assert.equal(row.lifecycle.status().state, 'revoked')
  assert.equal(slots.a.lifecycle.status().stored, 0)
  assert.equal(slots.b.lifecycle.status().stored, 4)
  for (const [slot, row] of Object.entries(slots)) {
    assert.equal(await ctx.sessions.flush(row.agent.session), true)
    await publicLog(slot === 'a' ? 'aReplacement' : slot, row)
  }
  assert.equal(receipt.scriptedCalls, 9)
  assert.equal(receipt.actualUsers.length, 9)
  assert.equal(new Set(receipt.actualUsers.map(row => row.messageId)).size, 9)
  assert.equal(new Set(receipt.actualUsers.map(row => row.sessionId)).size, 3)
  assert.equal(receipt.networkAttempts, 0)
  assert.equal(receipt.agentError, undefined)
  assert.deepEqual(receipt.memoryFailures.b, [])
  receipt.status = 'passed'
} catch (error) {
  receipt.status = 'failed'
  process.stderr.write((error?.stack ?? 'Multi-session SDK failure') + '\n')
  process.exitCode = 1
} finally {
  for (const row of holds) row.release.resolve()
  await Promise.allSettled(holds.map(row => row.work))
  await Promise.allSettled(lifecycles.map(lifecycle => lifecycle.shutdown()))
  if (controllerPlugin) await controllerPlugin.dispose()
  for (const handle of handles) await handle.dispose()
  if (ctx) await ctx.fiber.dispose()
  process.chdir(initialCwd); process.env = initialEnv
  globalThis.fetch = oldFetch; Socket.prototype.connect = oldConnect
  complete = true; rejectPending(); lines.close(); process.stdin.pause()
  emit({ type: 'done', receipt })
}
