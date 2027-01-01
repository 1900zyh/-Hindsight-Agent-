// Real SDK owner messages retained by a parent-owned isolated Hindsight engine.
// Usage: node dsh_owner_retain_sdk.mjs rootTmp package sdk repo project
// stdout is exclusively the JSON-lines parent protocol. No model or network.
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
let serial = 0, ctx, handle, intake, lastUserEvent, commandWork, finished = false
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
      if (event.data.source?.kind === 'user') lastUserEvent = { session, event }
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
      const excluded = requestValue.requestId === 'excluded'
      grants.set(requestValue.requestId, { sessionId: agent.id, messageId: message.id, active: true })
      const policy = { record: !excluded, withdrawn: false, subagent: false, temporary: false,
        project_only: false, quoted: false, chunked: false, sensitive: [] }
      const provenance = { version: 'v1', context: '', sources: [] }
      commandWork = (async () => {
        if (excluded) {
          const sourceTurn = { source_client: 'dsh', session_client: 'dsh', project,
            turn_id: JSON.stringify([agent.id, message.id]), role: 'user', text: requestValue.content.map(p => p.text).join('\n'),
            key: '', context: provenance.context, version: provenance.version, origin: 'user_turn',
            sources: provenance.sources, sensitive: policy.sensitive, ...policy }
          const admission = { session_id: agent.id, message_id: message.id, request_id: requestValue.requestId,
            owner: true, primary_session: true, scope_identity: scopeStamp }
          assert.equal(isAuthorized(admission), true)
          const result = await request('exclude', { source: sourceTurn, candidate: null, admission })
          assert.equal(result.status, 'excluded')
          intake.skip(requestValue, message)
          receipt.excludedCount++
        } else {
          intake.admit(requestValue, message, { policy, provenance, topic: null })
          receipt.admissionCount++
        }
        try { agent.followup(message) }
        catch (error) { if (!excluded) intake.cancel(message.id); throw error }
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
      const result = await request('retain', payload)
      signal.throwIfAborted()
      assert.equal(isAuthorized(payload.admission), true)
      assert.equal(identity('dsh', project, agent.session.header.cwd), scopeStamp)
      if (!['retained', 'duplicate'].includes(result.status) || typeof result.document_id !== 'string' ||
          !result.document_id || !['metadata', 'disabled'].includes(result.trace_mode)) {
        throw new Error('Guarded original retain failed')
      }
      receipt.documents.push({ status: result.status, document_id: result.document_id, trace_mode: result.trace_mode })
      receipt.turnIds.push(payload.source.turn_id)
      return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
    },
  })
  async function prompt(requestId, content) {
    commandWork = undefined
    await SessionController.prototype.prompt.call(endpoint, { sessionId: agent.id, requestId, mode: 'queue',
      clientTimeZone: 'UTC', content: text(content) }, new AbortController().signal)
    assert.ok(commandWork)
    await commandWork
    await agent.whenIdle()
    await setImmediate()
    const status = await intake.flush()
    assert.deepEqual(status.errors, [])
    assert.deepEqual(receipt.streamErrors, [])
    assert.deepEqual(receipt.turnOutcomes.splice(0), ['completed'])
    return status
  }
  receipt.phase = 'first-owner-input'
  await prompt('first', 'driver / version = SDK46')
  assert.equal(receipt.parentRetainRequests, 1)
  const originalEvent = lastUserEvent
  receipt.phase = 'duplicate-owner-event'
  ctx.emit('session/event', originalEvent.session, originalEvent.event)
  await setImmediate()
  const duplicateStatus = await intake.flush()
  assert.equal(duplicateStatus.duplicate, 1)
  assert.equal(receipt.parentRetainRequests, 1)
  receipt.duplicateEventChecked = true
  receipt.phase = 'excluded-owner-input'
  await prompt('excluded', 'hidden / version = EXCLUDED46')
  assert.equal(receipt.parentRetainRequests, 1)
  assert.equal(receipt.parentExcludeRequests, 1)
  receipt.phase = 'following-owner-input'
  const status = await prompt('following', 'panel / version = NEXT46')
  assert.equal(receipt.parentRetainRequests, 2)
  assert.equal(receipt.admissionCount, 2)
  assert.equal(receipt.excludedCount, 1)
  assert.equal(status.stored, 2)
  assert.equal(status.admitted, 2)
  assert.equal(receipt.scriptedCalls, 3)
  assert.equal(receipt.networkAttempts, 0)
  receipt.intakeStatus = status
  receipt.phase = 'complete'
  receipt.status = 'passed'
} catch {
  receipt.status = 'failed'
  receipt.error = 'SDK owner retain composition failed'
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
