// Test-only checkpoint composition for a real SDK owner event and isolated engine.
// Controlled observations provide no production RPC or cross-process atomic commit.
// Usage: node dsh_retain_control_sdk.mjs rootTmp package sdk repo project scenario
// stdout is exclusively the JSON-lines parent protocol. No model or network.
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, realpathSync, rmSync, writeFileSync, existsSync, readFileSync } from 'node:fs'
import { Socket } from 'node:net'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'
import { setImmediate } from 'node:timers/promises'

const [rootTmp, upstream, sdk, repo, project, scenario] = process.argv.slice(2)
assert.equal(process.argv.length, 8)
assert.ok(['lookup_revoke', 'lookup_cancel', 'commit_revoke'].includes(scenario))
assert.ok(rootTmp && upstream && sdk && repo && project)
const root = realpathSync(mkdtempSync(join(realpathSync(rootTmp), 'sdk-owner-retain-')))
const originalCwd = process.cwd(), originalEnvironment = process.env
const services = ['dsh-session-data-persisted', 'dsh-session-store', 'dsh-session-projection', 'dsh-agent',
  'dsh-system-prompt', 'dsh-tools', 'dsh-tool-registry-native', 'dsh-agent-loop']
const receipt = { status: 'running', production: false, providers: 'scripted', realModelCalls: 0,
  phase: 'staging',
  networkAttempts: 0, admissionCount: 0, excludedCount: 0, scriptedCalls: 0, authorizationChecks: 0,
  parentRetainRequests: 0, parentExcludeRequests: 0, duplicateEventChecked: false, versions: {},
  turnOutcomes: [], streamErrors: [], sourceKinds: [], documents: [], turnIds: [],
  productionQueue: false, persistentRecoveryTested: false, sourceIsFact: false }
const text = value => [{ type: 'text', text: value }]
const emit = value => process.stdout.write(JSON.stringify(value) + '\n')
const pending = new Map()
let serial = 0, ctx, handle, intake, commandWork, finished = false
let controlCheckpoint, activePayload, activeSignal
Object.assign(receipt, { scenario, checkpoints: [], callbackRejected: false, parentResult: null })
const input = createInterface({ input: process.stdin, crlfDelay: Infinity })
function rejectPending() {
  for (const row of pending.values()) { clearTimeout(row.timer); row.reject(new Error('Parent protocol failed')) }
  pending.clear()
}
input.on('line', line => {
  try {
    const value = JSON.parse(line)
    if (value.type === 'checkpoint') {
      assert.equal(pending.size, 1)
      assert.ok(pending.has(value.id))
      assert.equal(value.scenario, scenario)
      assert.equal(typeof controlCheckpoint, 'function')
      controlCheckpoint(value)
      return
    }
    const row = pending.get(value.id)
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
    MEMORY_GUARD_HOME: home, MEMORY_GUARD_PYTHON: originalEnvironment.MEMORY_GUARD_PYTHON,
    HINDSIGHT_CONFIG: config, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => {
    receipt.networkAttempts++
    throw new Error('Network prohibited')
  }
  const { stage } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/stage.mjs')).href)
  const { identity } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/identity.mjs')).href)
  const { bindDshOwnerIntake } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/dsh_owner_intake.mjs')).href)
  stage(upstream, copy)
  const scopeStamp = identity('dsh', project, cwd)
  // An empty staged context keeps this test focused on original admission.
  // No captured or extracted source is projected into a verified project fact.
  writeFileSync(config, JSON.stringify({ autoInject: 'none', sessionContext: [],
    mapPathToBank: { [cwd]: project }, harnesses: { dsh: { memoryGuardIdentities: { [project]: scopeStamp } } } }))
  receipt.phase = 'sdk-loading'
  const modules = {}
  for (const key of ['cordis', 'dsh-llm', 'dsh-api-session-controller', ...services]) {
    receipt.versions[key] = JSON.parse(readFileSync(join(sdk, key, 'package.json'), 'utf8')).version
    modules[key] = await import(pathToFileURL(join(sdk, key, 'lib/index.js')).href)
  }
  const { createUserMessage } = modules['dsh-llm']
  const { SessionController } = modules['dsh-api-session-controller']
  ctx = new modules.cordis.Context()
  ctx.provide('llm', { async prepareCall(config) { return { config, adapterDefaults: {}, async *stream({ messages }) {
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
    await ctx.plugin(service.default ?? service, key === 'dsh-tool-registry-native' ? { allow: [] } : {}).await()
  }
  assert.equal(ctx.get('sessionPersistence'), undefined)
  ctx.on('session/event', (session, event) => {
    if (event.type === 'turn/end') receipt.turnOutcomes.push(event.data.reason.kind)
    if (event.type === 'user/message') {
      receipt.sourceKinds.push(event.data.source?.kind ?? 'missing')
    }
  })
  const { apply } = await import(pathToFileURL(join(copy, 'dist/dsh.js')).href)
  await ctx.plugin({ name: 'hindsight', apply }).await()
  handle = await ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'scripted' } })
  const { agent } = handle
  const grants = new Map()
  const liveHost = { owner: true, primarySession: true, project, cwd, scopeStamp }
  const endpoint = { ctx: { invocation: { peer: { principal: { kind: 'owner' } } } }, commands: {
    prompt(requestValue, source) {
      const message = createUserMessage({ content: requestValue.content, source })
      grants.set(requestValue.requestId, { sessionId: agent.id, messageId: message.id, active: true })
      const policy = { record: true, withdrawn: false, subagent: false, temporary: false,
        project_only: false, quoted: false, chunked: false, sensitive: [] }
      const provenance = { version: 'v1', context: '', sources: [] }
      commandWork = (async () => {
        intake.admit(requestValue, message, { policy, provenance, topic: null })
        receipt.admissionCount++
        try { agent.followup(message) }
        catch (error) { intake.cancel(message.id); throw error }
      })()
      return { accepted: true }
    },
  } }
  function isAuthorized(admission) {
    receipt.authorizationChecks++
    const grant = grants.get(admission.request_id)
    return liveHost.owner && liveHost.primarySession && liveHost.project === project && liveHost.cwd === cwd &&
      liveHost.scopeStamp === scopeStamp && grant?.active === true && grant.sessionId === admission.session_id &&
      grant.messageId === admission.message_id && admission.owner === true && admission.primary_session === true &&
      admission.scope_identity === scopeStamp && endpoint.ctx.invocation?.peer?.principal?.kind === 'owner'
  }
  intake = bindDshOwnerIntake({ ctx, ownerContext: endpoint.ctx, agent, ownerPrimarySession: true,
    project, cwd, scopeStamp, identity, isAuthorized,
    async storeOriginal(payload, { signal }) {
      signal.throwIfAborted()
      assert.equal(isAuthorized(payload.admission), true)
      assert.equal(identity('dsh', project, agent.session.header.cwd), scopeStamp)
      assert.equal(payload.source.source_client, 'dsh')
      assert.equal(payload.source.session_client, 'dsh')
      assert.equal(payload.source.project, project)
      activePayload = payload
      activeSignal = signal
      const result = await request('retain', payload)
      receipt.parentResult = result
      assert.equal(result.reason, 'host_changed')
      assert.equal(result.status, scenario === 'commit_revoke' ? 'review' : 'blocked')
      try {
        signal.throwIfAborted()
        assert.equal(isAuthorized(payload.admission), true)
      } catch {
        receipt.callbackRejected = true
        throw new Error('Controlled host rejection')
      }
      throw new Error('Expected live host rejection')
    },
  })
  controlCheckpoint = value => {
    assert.ok(activePayload && activeSignal)
    assert.equal(receipt.checkpoints.length, 0)
    assert.deepEqual(value.admission, activePayload.admission)
    const admission = activePayload.admission
    if (scenario === 'lookup_cancel') intake.cancel(admission.message_id)
    else grants.get(admission.request_id).active = false
    const grantAuthorized = isAuthorized(admission)
    const state = { type: 'control-state', id: value.id, scenario, admission,
      grant_authorized: grantAuthorized, signal_aborted: activeSignal.aborted,
      authorized: grantAuthorized === true && activeSignal.aborted === false }
    assert.equal(state.authorized, false)
    assert.equal(state.signal_aborted, scenario === 'lookup_cancel')
    receipt.checkpoints.push(state)
    emit(state)
  }
  receipt.phase = 'controlled-owner-input'
  await SessionController.prototype.prompt.call(endpoint, { sessionId: agent.id, requestId: 'controlled', mode: 'queue',
    clientTimeZone: 'UTC', content: text('driver / version = CONTROL47') }, new AbortController().signal)
  assert.ok(commandWork)
  await commandWork
  await agent.whenIdle()
  await setImmediate()
  await assert.rejects(intake.flush(), error => error instanceof AggregateError &&
    error.errors.length === 1 && error.errors[0].message === 'Host intake failed')
  const status = intake.status()
  assert.deepEqual(status.errors, ['Host intake failed'])
  assert.equal(status.stored, 0)
  assert.equal(status.pending, 0)
  assert.equal(status.retainedPayloads, 0)
  assert.equal(status.cancelled, scenario === 'lookup_cancel' ? 1 : 0)
  assert.equal(receipt.parentRetainRequests, 1)
  assert.equal(receipt.admissionCount, 1)
  assert.equal(receipt.scriptedCalls, 1)
  assert.equal(receipt.callbackRejected, true)
  assert.deepEqual(receipt.turnOutcomes, ['completed'])
  assert.deepEqual(receipt.streamErrors, [])
  assert.equal(receipt.checkpoints.length, 1)
  assert.equal(receipt.networkAttempts, 0)
  receipt.intakeStatus = status
  receipt.phase = 'complete'
  receipt.status = 'passed'
} catch {
  receipt.status = 'failed'
  receipt.error = 'SDK controlled retain composition failed'
  process.stderr.write(receipt.error + ' at ' + receipt.phase + '\n')
  process.exitCode = 1
} finally {
  if (intake) intake.dispose()
  if (handle) await handle.dispose()
  if (ctx) await ctx.fiber.dispose()
  process.chdir(originalCwd)
  process.env = originalEnvironment
  rmSync(root, { recursive: true, maxRetries: 4 })
  receipt.temporaryDirectoryRemoved = !existsSync(root)
  finished = true
  rejectPending()
  input.close()
  process.stdin.pause()
  emit({ type: 'done', receipt })
}
