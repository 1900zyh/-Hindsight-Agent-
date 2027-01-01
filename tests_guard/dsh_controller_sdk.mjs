// Actual public SessionController and constructor-created command admission.
// Only disposable data and scripted provider replies are used. The parent
// protocol owns the bank, encrypted outbox, engine, and storage authorization.
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, realpathSync, rmSync, writeFileSync, existsSync, readFileSync } from 'node:fs'
import { Socket } from 'node:net'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'
import { setImmediate } from 'node:timers/promises'

const [rootTmp, upstream, sdk, repo, project] = process.argv.slice(2)
assert.equal(process.argv.length, 7)
assert.ok(rootTmp && upstream && sdk && repo && project)
const root = realpathSync(mkdtempSync(join(realpathSync(rootTmp), 'sdk-controller-')))
const originalCwd = process.cwd(), originalEnvironment = process.env
const originalFetch = globalThis.fetch, originalConnect = Socket.prototype.connect
const services = ['dsh-session-persistence-jsonl', 'dsh-session-data-persisted', 'dsh-session-store',
  'dsh-session-projection', 'dsh-agent', 'dsh-system-prompt', 'dsh-tools', 'dsh-tool-registry-native', 'dsh-agent-loop']
const receipt = { status: 'running', production: false, providers: 'scripted', phase: 'staging',
  realModelCalls: 0, networkAttempts: 0, scriptedCalls: 0, authorizationChecks: 0,
  parentRetainRequests: 0, parentExcludeRequests: 0, realCommands: false, duplicateRequestChecked: false,
  concurrentDuplicateChecked: false, unboundConcurrentDuplicateChecked: false, recreatedControllerDuplicateChecked: false,
  steerChecked: false, nonownerBypassChecked: false, unloadChecked: false, persistenceChecked: false,
  versions: {}, memoryFailures: [], turnOutcomes: [], streamErrors: [], actualUserMessages: [],
  acceptedOriginals: [], documents: [], fixtureServices: ['attachments-text-only', 'fileUploads-empty',
    'agentDefaultModel', 'remoteAccess', 'sessionQuery-unused', 'typert-registry', 'typertGateway-unused', 'workspaceRegistry'] }
const text = value => [{ type: 'text', text: value }]
const emit = value => process.stdout.write(JSON.stringify(value) + '\n')
const pending = new Map()
let serial = 0, ctx, handle, intake, controllerPlugin, finished = false
const input = createInterface({ input: process.stdin, crlfDelay: Infinity })
function rejectPending() {
  for (const row of pending.values()) { clearTimeout(row.timer); row.reject(new Error('Parent protocol failed')) }
  pending.clear()
}
input.on('line', line => {
  try {
    const value = JSON.parse(line), row = pending.get(value.id)
    if (!row || value.type !== row.type || !value.result || typeof value.result !== 'object') throw new Error()
    pending.delete(value.id)
    clearTimeout(row.timer)
    row.resolve(value.result)
  } catch { rejectPending() }
})
input.on('close', () => { if (!finished) rejectPending() })
function request(type, payload) {
  const id = ++serial
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('Parent response timed out')) }, 30000)
    pending.set(id, { type: type + '-result', resolve, reject, timer })
    if (type === 'retain') receipt.parentRetainRequests++
    else receipt.parentExcludeRequests++
    emit({ type, id, payload })
  })
}
try {
  const cwd = join(root, 'checkout'), home = join(root, 'home'), copy = join(root, 'plugin')
  const config = join(home, 'synthetic-config.json')
  mkdirSync(cwd)
  mkdirSync(home)
  process.chdir(cwd)
  process.env = { SYSTEMROOT: originalEnvironment.SYSTEMROOT, WINDIR: originalEnvironment.WINDIR,
    PATH: originalEnvironment.PATH, HOME: root, USERPROFILE: root, TEMP: root, TMP: root, TMPDIR: root,
    MEMORY_GUARD_HOME: home, HINDSIGHT_CONFIG: config, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => { receipt.networkAttempts++; throw new Error('Network prohibited') }
  const { stage } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/stage.mjs')).href)
  const { identity } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/identity.mjs')).href)
  const { stageDshController } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/dsh_controller_stage.mjs')).href)
  const { bindDshControllerIntake } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/dsh_controller.mjs')).href)
  stage(upstream, copy)
  const staged = stageDshController(join(sdk, 'dsh-api-session-controller'), join(root, 'controller.mjs'))
  receipt.controllerSourceSha256 = staged.sourceSha256
  receipt.controllerStagedSha256 = staged.stagedSha256
  const scopeStamp = identity('dsh', project, cwd)
  writeFileSync(config, JSON.stringify({ autoInject: 'none', sessionContext: [],
    mapPathToBank: { [cwd]: project }, harnesses: { dsh: { memoryGuardIdentities: { [project]: scopeStamp } } } }))
  const modules = {}
  for (const key of ['cordis', ...services]) {
    receipt.versions[key] = JSON.parse(readFileSync(join(sdk, key, 'package.json'), 'utf8')).version
    modules[key] = await import(pathToFileURL(join(sdk, key, 'lib/index.js')).href)
  }
  receipt.versions['dsh-api-session-controller'] = JSON.parse(readFileSync(join(sdk, 'dsh-api-session-controller/package.json'), 'utf8')).version
  ctx = new modules.cordis.Context()
  ctx.provide('llm', { async prepareCall(selection) { return { config: selection, adapterDefaults: {}, async *stream({ messages }) {
    try {
      receipt.scriptedCalls++
      assert.ok(messages.some(row => row.role === 'user'))
      assert.equal(messages.filter(row => row.source?.kind === 'plugin:hindsight').length, 0)
      yield { type: 'block-start', index: 0, blockType: 'text' }
      yield { type: 'text-delta', index: 0, text: 'scripted-ok' }
      yield { type: 'block-end', index: 0, block: text('scripted-ok')[0] }
      yield { type: 'finish', reason: { kind: 'stop' } }
    } catch { receipt.streamErrors.push('Scripted stream failed'); throw new Error('Scripted stream failed') }
  } } } })
  for (const key of services) {
    const service = modules[key]
    await ctx.plugin(service.default ?? service, key === 'dsh-session-persistence-jsonl' ?
      { root: join(root, 'sessions'), compression: 'none' } : key === 'dsh-tool-registry-native' ? { allow: [] } : {}).await()
  }
  // Unrelated host capabilities are explicit fixtures. Prompt admission itself,
  // request-id deduplication, messages, persistence, and agent scheduling are real.
  ctx.provide('attachments', { imageLimits: {}, admitPromptContent: async content => content })
  ctx.provide('fileUploads', { registerAgentResolver() { return () => {} },
    bindPrompt() { return { commit() {}, [Symbol.dispose]() {} } } })
  ctx.provide('agentDefaultModel', {})
  ctx.provide('remoteAccess', { allows: () => true })
  ctx.provide('sessionQuery', {})
  ctx.provide('typert', { resources: { register() {} }, lookups: { configure() {} }, contexts: { configureHost() {} } })
  ctx.provide('typertGateway', {})
  ctx.provide('workspaceRegistry', { archivedSessionIds: [] })
  ctx.on('agent/error', ({ error }) => receipt.streamErrors.push(error?.name ?? 'Agent error'))
  ctx.on('session/event', (session, event) => {
    if (event.type === 'turn/end') receipt.turnOutcomes.push(event.data.reason.kind)
    if (event.type === 'user/message') receipt.actualUserMessages.push({ sessionId: session.id,
      messageId: event.data.id, requestId: event.data.source.rpcId,
      text: event.data.content.map(part => part.text).join('\n'),
      principal: event.data.source.principal?.kind ?? 'omitted' })
  })
  const { apply } = await import(pathToFileURL(join(copy, 'dist/dsh.js')).href)
  await ctx.plugin({ name: 'hindsight', apply }).await()
  handle = await ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'scripted' } })
  const { agent } = handle
  const { SessionController } = await import(pathToFileURL(staged.output).href)
  controllerPlugin = ctx.plugin(SessionController, {})
  await controllerPlugin.await()
  const controller = ctx.sessionController
  assert.equal(controller.commands.constructor.name, 'SessionCommandController')
  receipt.realCommands = true
  const ownerContext = ctx.extend({ invocation: { peer: { principal: { kind: 'owner' } } } })
  const otherContext = ctx.extend({ invocation: { peer: { principal: { kind: 'capability', id: 'fixture-peer' } } } })
  const grants = new Map()
  function reviewOriginal(requestValue, message) {
    const excluded = requestValue.requestId === 'excluded'
    grants.set(requestValue.requestId, { sessionId: agent.id, messageId: message.id, active: true })
    return { policy: { record: !excluded, withdrawn: false, subagent: false, temporary: false,
      project_only: false, quoted: false, chunked: false, sensitive: [] },
    provenance: { version: 'v1', context: '', sources: [] }, topic: null }
  }
  function isAuthorized(admission) {
    receipt.authorizationChecks++
    const grant = grants.get(admission.request_id)
    return grant?.active === true && grant.sessionId === admission.session_id && grant.messageId === admission.message_id &&
      admission.owner === true && admission.primary_session === true && admission.scope_identity === scopeStamp &&
      identity('dsh', project, agent.session.header.cwd) === scopeStamp
  }
  intake = bindDshControllerIntake({ controller, ctx, agent, ownerPrimarySession: true, project, cwd, scopeStamp,
    identity, isAuthorized, reviewOriginal, onMemoryFailure: code => receipt.memoryFailures.push(code),
    async applyExcludedOriginal(requestValue, message, approval) {
      const source = { source_client: 'dsh', session_client: 'dsh', project,
        turn_id: JSON.stringify([agent.id, message.id]), role: 'user', text: message.content.map(part => part.text).join('\n'),
        key: '', context: approval.provenance.context, version: approval.provenance.version, origin: 'user_turn',
        sources: approval.provenance.sources, ...approval.policy }
      const admission = { session_id: agent.id, message_id: message.id, request_id: requestValue.requestId,
        owner: true, primary_session: true, scope_identity: scopeStamp }
      assert.equal(isAuthorized(admission), true)
      assert.equal((await request('exclude', { source, candidate: null, admission })).status, 'excluded')
    },
    async storeOriginal(payload, { signal }) {
      signal.throwIfAborted()
      assert.equal(isAuthorized(payload.admission), true)
      const actual = receipt.actualUserMessages.find(row => row.messageId === payload.admission.message_id)
      assert.ok(actual, 'Actual user event must precede original storage')
      assert.equal(actual.text, payload.source.text)
      assert.equal(actual.requestId, payload.admission.request_id)
      receipt.acceptedOriginals.push({ ...actual, version: payload.source.version })
      const result = await request('retain', payload)
      signal.throwIfAborted()
      assert.equal(isAuthorized(payload.admission), true)
      assert.ok(['retained', 'duplicate'].includes(result.status))
      assert.ok(typeof result.document_id === 'string' && result.document_id)
      assert.ok(['metadata', 'disabled'].includes(result.trace_mode))
      assert.equal(result.turn_id, payload.source.turn_id)
      assert.equal(result.source_version, payload.source.version)
      receipt.documents.push({ status: result.status, document_id: result.document_id, trace_mode: result.trace_mode })
      return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
    },
  })
  async function prompt(context, requestId, content, mode = 'queue', flush = true) {
    const requestValue = { sessionId: agent.id, requestId, mode, clientTimeZone: 'UTC', content: text(content) }
    assert.deepEqual(await context.sessionController.prompt(requestValue, new AbortController().signal), { accepted: true })
    await agent.whenIdle()
    await setImmediate()
    if (flush) await intake.flush()
    assert.deepEqual(receipt.streamErrors, [])
    return requestValue
  }
  receipt.phase = 'queue-owner'
  await Promise.all([prompt(ownerContext, 'first', 'driver / version = CONTROLLER49'),
    prompt(ownerContext, 'first', 'driver / version = CONTROLLER49')])
  assert.equal(receipt.parentRetainRequests, 1)
  assert.equal(receipt.actualUserMessages.length, 1)
  receipt.concurrentDuplicateChecked = true
  const before = { events: receipt.actualUserMessages.length, calls: receipt.scriptedCalls, retain: receipt.parentRetainRequests }
  receipt.phase = 'duplicate-request'
  await prompt(ownerContext, 'first', 'driver / version = CONTROLLER49')
  assert.deepEqual({ events: receipt.actualUserMessages.length, calls: receipt.scriptedCalls, retain: receipt.parentRetainRequests }, before)
  receipt.duplicateRequestChecked = true
  receipt.phase = 'excluded-owner'
  await prompt(ownerContext, 'excluded', 'hidden / version = EXCLUDED49')
  assert.equal(receipt.parentExcludeRequests, 1)
  receipt.phase = 'steer-owner'
  await prompt(ownerContext, 'following', 'panel / version = NEXT49', 'steer')
  assert.equal(receipt.parentRetainRequests, 2)
  receipt.steerChecked = true
  receipt.phase = 'nonowner'
  await prompt(otherContext, 'nonowner', 'other / version = BYPASS49')
  assert.equal(receipt.parentRetainRequests, 2)
  assert.equal(receipt.actualUserMessages.at(-1).principal, 'capability')
  receipt.nonownerBypassChecked = true
  receipt.intakeStatus = await intake.flush()
  receipt.bindingStatus = intake.status()
  assert.equal(receipt.intakeStatus.stored, 2)
  assert.equal(receipt.intakeStatus.skipped, 1)
  receipt.phase = 'unload'
  await controllerPlugin.dispose()
  assert.equal(intake.status().disposed, true)
  assert.equal(intake.status().controllerBound, false)
  controllerPlugin = ctx.plugin(SessionController, {})
  await controllerPlugin.await()
  assert.notEqual(ctx.sessionController.commands, controller.commands)
  const previousEvents = receipt.actualUserMessages.length
  await prompt(ownerContext, 'first', 'driver / version = CONTROLLER49', 'queue', false)
  assert.equal(receipt.actualUserMessages.length, previousEvents)
  receipt.recreatedControllerDuplicateChecked = true
  await Promise.all([prompt(ownerContext, 'after-unload', 'plain / version = UNLOADED49', 'queue', false),
    prompt(ownerContext, 'after-unload', 'plain / version = UNLOADED49', 'queue', false)])
  assert.equal(receipt.parentRetainRequests, 2)
  assert.equal(receipt.actualUserMessages.length, previousEvents + 1)
  receipt.unboundConcurrentDuplicateChecked = true
  assert.equal(intake.status().controllerBound, false)
  receipt.unloadChecked = true
  receipt.phase = 'persistence-readback'
  await ctx.sessionPersistence.flush()
  const stored = await ctx.sessionPersistence.open(agent.id, 'read')
  try {
    const log = await stored.read()
    const events = log.events.filter(event => event.type === 'user/message')
    assert.deepEqual(events.map(event => event.data.source.rpcId), ['first', 'excluded', 'following', 'nonowner', 'after-unload'])
    assert.deepEqual(events.map(event => event.data.id), receipt.actualUserMessages.map(row => row.messageId))
    receipt.persistedUserRequests = events.map(event => event.data.source.rpcId)
  } finally { await stored.close() }
  receipt.persistenceChecked = true
  assert.equal(receipt.scriptedCalls, 5)
  assert.deepEqual(receipt.turnOutcomes, Array(5).fill('completed'))
  assert.equal(receipt.networkAttempts, 0)
  receipt.phase = 'complete'
  receipt.status = 'passed'
} catch (error) {
  receipt.status = 'failed'
  receipt.error = 'Actual controller composition failed'
  receipt.failureIntakeStatus = intake?.status()
  process.stderr.write(receipt.error + ' at ' + receipt.phase + '\n' + (error?.stack ?? 'Unknown error') + '\n')
  process.stderr.write(JSON.stringify({ memoryFailures: receipt.memoryFailures, intake: receipt.failureIntakeStatus,
    originals: receipt.acceptedOriginals, actualUserMessages: receipt.actualUserMessages }) + '\n')
  process.exitCode = 1
} finally {
  if (intake) intake.dispose()
  if (controllerPlugin) await controllerPlugin.dispose()
  if (handle) await handle.dispose()
  if (ctx) await ctx.fiber.dispose()
  process.chdir(originalCwd)
  process.env = originalEnvironment
  globalThis.fetch = originalFetch
  Socket.prototype.connect = originalConnect
  rmSync(root, { recursive: true, maxRetries: 4 })
  receipt.temporaryDirectoryRemoved = !existsSync(root)
  finished = true
  rejectPending()
  input.close()
  process.stdin.pause()
  emit({ type: 'done', receipt })
}
