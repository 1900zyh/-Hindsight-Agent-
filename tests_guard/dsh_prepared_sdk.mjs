// Three real SDK processes exercise preparation, durable queue mutation and recovery.
// stdout carries only synthetic protocol records to a parent-owned test host.
import assert from 'node:assert/strict'
import { mkdirSync, realpathSync, writeFileSync, readFileSync, existsSync } from 'node:fs'
import { join, isAbsolute } from 'node:path'
import { Socket } from 'node:net'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'

const [rootArg, upstream, sdk, repo, project, phase] = process.argv.slice(2)
assert.equal(process.argv.length, 8)
assert.ok(['prepare', 'consume', 'recover'].includes(phase))
assert.ok(isAbsolute(rootArg))
const root = realpathSync(rootArg), marker = join(root, '.prepared-sdk-fixture')
if (phase === 'prepare') writeFileSync(marker, 'synthetic-prepared-sdk-v1', { flag: 'wx' })
else assert.equal(readFileSync(marker, 'utf8'), 'synthetic-prepared-sdk-v1')
const originalCwd = process.cwd(), originalEnv = process.env
const originalFetch = globalThis.fetch, originalConnect = Socket.prototype.connect
const receipt = { phase, production: false, providers: 'scripted', realModelCalls: 0, networkAttempts: 0,
  scriptedCalls: 0, prepareRequests: 0, storeRequests: 0, publicReads: 0, queueFlushes: 0,
  actualCommands: false, versions: {}, memoryFailures: [], streamErrors: [], observations: [], descriptors: [],
  queueMutationsViaController: false, cleanupBypassed: phase !== 'recover', actualUserMessages: [] }
const input = createInterface({ input: process.stdin, crlfDelay: Infinity })
const initial = Promise.withResolvers(), waiting = new Map()
let serial = 0, initialized = false, ctx, controllerPlugin
const handles = [], bindings = [], maintenance = []
const emit = value => new Promise((resolve, reject) => process.stdout.write(JSON.stringify(value) + String.fromCharCode(10), error => error ? reject(error) : resolve()))
input.on('line', line => {
  try {
    const value = JSON.parse(line)
    if (!initialized) {
      assert.equal(value.type, 'init')
      initialized = true
      initial.resolve(value)
      return
    }
    const row = waiting.get(value.id)
    assert.ok(row && value.type === row.type)
    waiting.delete(value.id)
    clearTimeout(row.timer)
    row.resolve(value.result)
  } catch (error) { initial.reject(error); for (const row of waiting.values()) row.reject(error); waiting.clear() }
})
function host(type, payload) {
  const id = ++serial
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { waiting.delete(id); reject(new Error('Parent protocol timeout')) }, 30000)
    waiting.set(id, { type: type + '-result', resolve, reject, timer })
    void emit({ type, id, payload }).catch(reject)
  })
}
const text = value => [{ type: 'text', text: value }]
try {
  const init = await initial.promise
  const cwd = join(root, 'checkout'), home = join(root, 'home')
  if (phase === 'prepare') { mkdirSync(cwd); mkdirSync(home) }
  const config = join(home, 'synthetic-config.json')
  process.chdir(cwd)
  process.env = { SYSTEMROOT: originalEnv.SYSTEMROOT, WINDIR: originalEnv.WINDIR, PATH: originalEnv.PATH,
    HOME: home, USERPROFILE: home, APPDATA: home, LOCALAPPDATA: home, TEMP: root, TMP: root, TMPDIR: root,
    HINDSIGHT_CONFIG: config, MEMORY_GUARD_HOME: home, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => { receipt.networkAttempts++; throw new Error('Network prohibited') }
  const { identity } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/identity.mjs')).href)
  const { stage } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/stage.mjs')).href)
  const { stageDshController } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/dsh_controller_stage.mjs')).href)
  const { bindDshControllerIntake } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/dsh_controller.mjs')).href)
  const { preparedMessageDigest, foldPreparedMessage } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/dsh_recovery.mjs')).href)
  const stamp = identity('dsh', project, cwd), copy = join(root, 'plugin-' + phase)
  stage(upstream, copy)
  writeFileSync(config, JSON.stringify({ autoInject: 'none', sessionContext: [], mapPathToBank: { [cwd]: project },
    harnesses: { dsh: { memoryGuardIdentities: { [project]: stamp } } } }))
  const staged = stageDshController(join(sdk, 'dsh-api-session-controller'), join(root, 'controller-' + phase + '.mjs'))
  receipt.controllerSourceSha256 = staged.sourceSha256
  const services = ['dsh-session-persistence-jsonl', 'dsh-session-data-persisted', 'dsh-session-store',
    'dsh-session-projection', 'dsh-session-query', 'dsh-agent', 'dsh-system-prompt', 'dsh-tools', 'dsh-tool-registry-native', 'dsh-agent-loop']
  const modules = {}
  for (const name of ['cordis', ...services]) {
    receipt.versions[name] = JSON.parse(readFileSync(join(sdk, name, 'package.json'), 'utf8')).version
    modules[name] = await import(pathToFileURL(join(sdk, name, 'lib/index.js')).href)
  }
  ctx = new modules.cordis.Context()
  ctx.provide('llm', { async prepareCall(configValue) { return { config: configValue, adapterDefaults: {}, async *stream() {
    receipt.scriptedCalls++
    yield { type: 'block-start', index: 0, blockType: 'text' }
    yield { type: 'text-delta', index: 0, text: 'scripted-ok' }
    yield { type: 'block-end', index: 0, block: text('scripted-ok')[0] }
    yield { type: 'finish', reason: { kind: 'stop' } }
  } } } })
  for (const name of services) {
    const m = modules[name]
    await ctx.plugin(m.default ?? m, name === 'dsh-session-persistence-jsonl' ?
      { root: join(root, 'sessions'), compression: 'none' } : name === 'dsh-tool-registry-native' ? { allow: [] } : {}).await()
  }
  ctx.provide('attachments', { imageLimits: { maxImageBytes: 1048576, maxImagesPerMessage: 1,
    maxMessageImageBytes: 1048576, maxImagePixels: 1048576, maxImageDimension: 1024, mediaTypes: ['image/png'] },
    admitPromptContent: async content => content })
  ctx.provide('fileUploads', { registerAgentResolver() { return () => {} }, retirePrompt() {},
    bindPrompt() { return { commit() {}, [Symbol.dispose]() {} } } })
  ctx.provide('agentDefaultModel', { currentSelection: () => ({ provider: 'fixture', model: 'scripted' }) })
  ctx.provide('remoteAccess', { allows: () => true })
  ctx.provide('typert', { resources: { register() {} }, lookups: { configure() {} }, contexts: { configureHost() {} } })
  ctx.provide('typertGateway', {})
  ctx.provide('workspaceRegistry', { archivedSessionIds: [] })
  ctx.on('agent/error', ({ error }) => {
    receipt.streamErrors.push(error?.name ?? 'Agent error')
    process.stderr.write((error?.stack ?? 'Synthetic agent failure') + String.fromCharCode(10))
  })
  ctx.on('session/event', (session, event) => {
    if (event.type === 'user/message' && event.data.source.kind === 'user') receipt.actualUserMessages.push({
      session_id: session.id, message_id: event.data.id, request_id: event.data.source.rpcId,
      message_digest: preparedMessageDigest(event.data), text: event.data.content.map(part => part.text).join(String.fromCharCode(10)) })
  })
  const { apply } = await import(pathToFileURL(join(copy, 'dist/dsh.js')).href)
  await ctx.plugin({ name: 'hindsight', apply }).await()
  const { SessionController } = await import(pathToFileURL(staged.output).href)
  controllerPlugin = ctx.plugin(SessionController, {})
  await controllerPlugin.await()
  const controller = ctx.sessionController
  assert.equal(controller.commands.constructor.name, 'SessionCommandController')
  receipt.actualCommands = true
  const owner = ctx.extend({ invocation: { peer: { principal: { kind: 'owner' } } } })
  function held(agent) {
    const gate = Promise.withResolvers(), entered = Promise.withResolvers()
    const work = agent.runMaintenance(async () => { entered.resolve(); await gate.promise })
    maintenance.push({ gate, work })
    return entered.promise
  }
  async function readOne(descriptor) {
    const admission = descriptor.admission
    const handle = await ctx.sessionPersistence.open(admission.session_id, 'read')
    try {
      const read = await handle.read()
      const log = { header: handle.header, inheritedEventCount: handle.inheritedEventCount, events: read.events }
      const prepared = { ...admission, source_version: descriptor.source_version, message_digest: descriptor.message_digest }
      const folded = foldPreparedMessage(log, prepared)
      const result = { turn_id: descriptor.turn_id, admission, source_version: descriptor.source_version,
        message_digest: descriptor.message_digest, state: folded.state, sequence: folded.sequence,
        text: folded.message ? folded.message.content.map(part => part.text).join(String.fromCharCode(10)) : null,
        durable: true, publicRead: true, inheritedEventCount: log.inheritedEventCount,
        eventCount: log.events.length, session_id: log.header.id }
      receipt.publicReads++
      return result
    } finally { await handle.close() }
  }
  if (phase === 'prepare') {
    assert.deepEqual(init.descriptors, [])
    for (const name of ['queued', 'consumed', 'changed', 'removed']) {
      const handle = await ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'scripted' } })
      handles.push(handle)
      const { agent } = handle
      await held(agent)
      const requestId = name + '50', content = 'driver / version = ' + name.toUpperCase() + '50'
      const grants = new Map()
      const binding = bindDshControllerIntake({ controller, ctx, agent, ownerPrimarySession: true, project,
        cwd, scopeStamp: stamp, identity,
        isAuthorized(admission) { return grants.get(admission.request_id) === admission.message_id },
        reviewOriginal(requestValue, message) {
          grants.set(requestValue.requestId, message.id)
          return { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
            project_only: false, quoted: false, chunked: false, sensitive: [] },
          provenance: { version: 'v1', context: '', sources: [] }, topic: null }
        },
        async prepareOriginal(requestValue, message, approval) {
          const admission = { session_id: agent.id, message_id: message.id, request_id: requestValue.requestId,
            owner: true, primary_session: true, scope_identity: stamp }
          const source = { source_client: 'dsh', session_client: 'dsh', project,
            turn_id: JSON.stringify([agent.id, message.id]), role: 'user', text: content,
            key: '', context: '', version: 'v1', origin: 'user_turn', sources: [], ...approval.policy }
          const message_digest = preparedMessageDigest(message)
          receipt.prepareRequests++
          const result = await host('prepare', { source, admission, message_digest })
          assert.ok(['prepared', 'duplicate'].includes(result.status))
          receipt.descriptors.push({ turn_id: source.turn_id, source_version: source.version, admission, message_digest })
          return { prepared: true, session_id: agent.id, message_id: message.id,
            request_id: requestValue.requestId, source_version: 'v1' }
        },
        async applyExcludedOriginal() { throw new Error('No excluded input in this fixture') },
        async storeOriginal() { receipt.storeRequests++; throw new Error('Consumption should happen after process exit') },
        onMemoryFailure: code => receipt.memoryFailures.push(code),
      })
      bindings.push(binding)
      assert.deepEqual(await owner.sessionController.prompt({ sessionId: agent.id, requestId,
        mode: 'queue', clientTimeZone: 'UTC', content: text(content) }, new AbortController().signal), { accepted: true })
      assert.equal(binding.acceptance(requestId).state, 'durable')
      assert.equal(binding.status().durableAccepted, 1)
      receipt.queueFlushes++
      assert.equal(agent.inbox.nextTurn.length, 1)
      assert.equal(agent.inbox.nextTurn[0].source.rpcId, requestId)
      assert.equal(receipt.actualUserMessages.length, 0)
      binding.dispose()
    }
    assert.equal(receipt.prepareRequests, 4)
    assert.equal(receipt.scriptedCalls, 0)
    assert.equal(receipt.storeRequests, 0)
    assert.deepEqual(receipt.memoryFailures, [])
    receipt.exitCode = 81
    await emit({ type: 'checkpoint', receipt })
    process.exit(81)
  }
  assert.equal(init.descriptors.length, 4)
  const descriptors = init.descriptors
  for (const descriptor of descriptors) {
    const observation = await readOne(descriptor)
    receipt.observations.push(observation)
    const result = await host('observe', observation)
    assert.equal(result.confirmed, phase === 'recover' && observation.state === 'consumed')
  }
  if (phase === 'consume') {
    assert.deepEqual(receipt.observations.map(value => value.state), Array(4).fill('queued'))
    for (const kind of ['changed', 'removed']) {
      const descriptor = descriptors.find(value => value.admission.request_id === kind + '50')
      const handle = await ctx.agents.resume({ resumeSessionId: descriptor.admission.session_id,
        agentOptions: { provider: 'fixture', model: 'scripted' } })
      handles.push(handle)
      assert.equal(handle.agent.status, 'idle')
      await held(handle.agent)
      assert.deepEqual(await owner.sessionController.updateQueue({ sessionId: handle.agent.id,
        itemId: descriptor.admission.message_id, action: kind === 'changed' ?
          { kind: 'edit', content: text('driver / version = EDITED50') } : { kind: 'remove' } }), { accepted: true })
      await ctx.sessions.flush(handle.agent.session)
      receipt.queueFlushes++
    }
    receipt.queueMutationsViaController = true
    const target = descriptors.find(value => value.admission.request_id === 'consumed50')
    assert.deepEqual(await owner.sessionController.resumeQueue({ sessionId: target.admission.session_id }), { accepted: true })
    const agent = ctx.agents.get(target.admission.session_id)
    await agent.whenIdle()
    await ctx.sessions.flush(agent.session)
    receipt.queueFlushes++
    assert.equal(receipt.scriptedCalls, 1)
    assert.equal(receipt.storeRequests, 0)
    assert.equal(receipt.actualUserMessages.length, 1)
    receipt.afterMutation = []
    for (const descriptor of descriptors) receipt.afterMutation.push(await readOne(descriptor))
    assert.deepEqual(receipt.afterMutation.map(value => value.state), ['queued', 'consumed', 'changed', 'removed'])
    receipt.exitCode = 82
    await emit({ type: 'checkpoint', receipt })
    process.exit(82)
  }
  assert.deepEqual(receipt.observations.map(value => value.state), ['queued', 'consumed', 'changed', 'removed'])
  assert.equal(receipt.scriptedCalls, 0)
  assert.equal(receipt.networkAttempts, 0)
  assert.deepEqual(receipt.streamErrors, [])
  receipt.status = 'passed'
} catch (error) {
  receipt.status = 'failed'
  receipt.error = 'Prepared SDK composition failed'
  process.stderr.write((error?.stack ?? 'Unknown error') + String.fromCharCode(10))
  process.exitCode = 1
} finally {
  for (const binding of bindings) binding.dispose()
  for (const row of maintenance) row.gate.resolve()
  await Promise.allSettled(maintenance.map(row => row.work))
  if (controllerPlugin) await controllerPlugin.dispose()
  for (const handle of handles) await handle.dispose()
  if (ctx) await ctx.fiber.dispose()
  process.chdir(originalCwd)
  process.env = originalEnv
  globalThis.fetch = originalFetch
  Socket.prototype.connect = originalConnect
  input.close()
  process.stdin.pause()
  receipt.sharedFixturePreserved = existsSync(root)
  await emit({ type: 'done', receipt })
}
