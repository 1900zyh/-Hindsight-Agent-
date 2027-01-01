// Real DSH SDK events through the owner-intake module.
// The provider stream and preference verdict are deterministic local fixtures.
// Usage: node dsh_owner_intake_sdk.mjs repo sdk upstream python output [module]
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtempSync, mkdirSync, realpathSync, rmSync, writeFileSync, existsSync, readFileSync } from 'node:fs'
import { Socket } from 'node:net'
import { dirname, join } from 'node:path'
import { pathToFileURL, fileURLToPath } from 'node:url'
import { tmpdir } from 'node:os'
import { setImmediate } from 'node:timers/promises'
import { checkMemoryMessages } from './pg_dsh_sdk.mjs'

const [repo, sdk, upstream, python, output, moduleOverride] = process.argv.slice(2)
assert.ok(repo && sdk && upstream && python && output)
assert.ok(process.argv.length === 7 || process.argv.length === 8)
const intakeModule = moduleOverride ?? join(repo, 'memory_guard/bridge/dsh_owner_intake.mjs')
const root = realpathSync(mkdtempSync(join(tmpdir(), 'guard-sdk-intake-')))
const original = process.cwd(), environment = process.env
const helper = join(dirname(fileURLToPath(import.meta.url)), 'dsh_owner_intake_sdk_host.py')
const services = ['dsh-session-data-persisted', 'dsh-session-store', 'dsh-session-projection', 'dsh-agent',
  'dsh-system-prompt', 'dsh-tools', 'dsh-tool-registry-native', 'dsh-agent-loop']
const result = { status: 'running', standalone: true, suiteCounted: false, production: false, realModelCalls: 0,
  scriptedCalls: 0, networkAttempts: 0, versions: {}, admissionCount: 0, helperReceipts: [], modelInputChecks: [],
  streamErrors: [], turnOutcomes: [], sourceKinds: [], duplicateEventChecked: false, authorizationChecks: 0,
  hostIndex: 'temporary-json-fixture', productionQueue: false, persistentRecoveryTested: false }
const text = value => [{ type: 'text', text: value }]
let ctx, handle, intake
let savedUserEvent
try {
  const cwd = join(root, 'checkout'), home = join(root, 'home'), copy = join(root, 'plugin')
  const config = join(home, 'synthetic-config.json')
  mkdirSync(cwd)
  mkdirSync(home)
  process.chdir(cwd)
  process.env = { SYSTEMROOT: environment.SYSTEMROOT, WINDIR: environment.WINDIR, PATH: environment.PATH,
    HOME: root, USERPROFILE: root, TEMP: root, TMP: root, TMPDIR: root, MEMORY_GUARD_HOME: home,
    MEMORY_GUARD_PYTHON: python, HINDSIGHT_CONFIG: config, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => { result.networkAttempts++; throw Error('Network prohibited') }
  const { stage } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/stage.mjs')).href)
  const { identity } = await import(pathToFileURL(join(repo, 'memory_guard/bridge/identity.mjs')).href)
  const { bindDshOwnerIntake } = await import(pathToFileURL(realpathSync(intakeModule)).href)
  stage(upstream, copy)
  const scopeStamp = identity('dsh', 'synthetic-project', cwd)
  writeFileSync(config, JSON.stringify({ autoInject: 'recall', mapPathToBank: { [cwd]: 'synthetic-project' },
    harnesses: { dsh: { memoryGuardIdentities: { 'synthetic-project': scopeStamp } } } }))
  function host(action, payload) {
    const run = spawnSync(python, ['-B', '-X', 'utf8', helper, repo, home, action], { cwd: repo,
      env: process.env, input: payload === undefined ? '' : JSON.stringify(payload), encoding: 'utf8',
      timeout: 15000, windowsHide: true })
    assert.equal(run.status, 0, run.stderr)
    const receipt = JSON.parse(run.stdout)
    result.helperReceipts.push(receipt)
    return receipt
  }
  host('init')
  const modules = {}
  for (const key of ['cordis', 'dsh-llm', 'dsh-api-session-controller', ...services]) {
    const pkg = JSON.parse(readFileSync(join(sdk, key, 'package.json'), 'utf8'))
    result.versions[key] = pkg.version
    modules[key] = await import(pathToFileURL(join(sdk, key, 'lib/index.js')).href)
  }
  const { createUserMessage } = modules['dsh-llm']
  const { SessionController } = modules['dsh-api-session-controller']
  ctx = new modules.cordis.Context()
  ctx.provide('llm', { async prepareCall(config) { return { config, adapterDefaults: {}, async *stream({ messages }) {
    try {
    result.scriptedCalls++
    const recalls = checkMemoryMessages(messages)
    assert.equal(recalls.length, 1)
    const context = recalls[0].content.map(part => part.text ?? '').join('\n')
    result.modelInputChecks.push({ phase: result.scriptedCalls, manual: context.includes('MANUAL_KEEP'), automatic: context.includes('SDK_AUTO') })
    assert.match(context, /MANUAL_KEEP/)
    if (result.scriptedCalls === 2) assert.match(context, /SDK_AUTO/)
    if (result.scriptedCalls === 3) assert.doesNotMatch(context, /SDK_AUTO/)
    yield { type: 'block-start', index: 0, blockType: 'text' }
    yield { type: 'text-delta', index: 0, text: 'scripted-ok' }
    yield { type: 'block-end', index: 0, block: text('scripted-ok')[0] }
    yield { type: 'finish', reason: { kind: 'stop' } }
    } catch (error) { result.streamErrors.push(error.name + ': ' + error.message); throw error }
  } } } })
  for (const key of services) {
    const service = modules[key]
    await ctx.plugin(service.default ?? service, key === 'dsh-tool-registry-native' ? { allow: [] } : {}).await()
  }
  assert.equal(ctx.get('sessionPersistence'), undefined)
  let injectGoal = true
  ctx.on('agent/pre-step', async (step, next) => {
    const decision = await next()
    if (injectGoal && decision.kind === 'enter') {
      injectGoal = false
      decision.messages.push(createUserMessage({ source: { kind: 'goal' }, content: text('Objective: "synthetic goal"') }))
    }
    return decision
  })
  ctx.on('session/event', (session, event) => {
    if (event.type === 'turn/end') result.turnOutcomes.push(event.data.reason.kind)
    if (event.type === 'user/message') {
      result.sourceKinds.push(event.data.source?.kind ?? 'missing')
      if (event.data.source?.kind === 'user') savedUserEvent = { session, event }
    }
  })
  const { apply } = await import(pathToFileURL(join(copy, 'dist/dsh.js')).href)
  await ctx.plugin({ name: 'hindsight', apply }).await()
  handle = await ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'scripted' } })
  const { agent } = handle
  // This host fixture independently owns the grants. Events and candidates
  // cannot create or renew permission. Each grant is linked to one input.
  const hostGrants = new Map()
  const liveHost = { owner: true, primarySession: true, project: 'synthetic-project', cwd, scopeStamp }
  const endpoint = { ctx: { invocation: { peer: { principal: { kind: 'owner' } } } }, commands: { prompt(request, source) {
    const message = createUserMessage({ content: request.content, source })
    hostGrants.set(request.requestId, { sessionId: agent.id, messageId: message.id, active: true })
    intake.admit(request, message, {
      policy: { record: true, withdrawn: false, subagent: false, temporary: false, project_only: false, quoted: false, chunked: false, sensitive: [] },
      provenance: { version: 'v1', context: '', sources: [] },
      topic: request.requestId === 'learn' ? { key: 'theme', value: 'SDK_AUTO' } : null,
    })
    result.admissionCount++
    try { agent.followup(message) }
    catch (error) { intake.cancel(message.id); throw error }
    return { accepted: true }
  } } }
  function isAuthorized(admission) {
    result.authorizationChecks++
    const grant = hostGrants.get(admission.request_id)
    return liveHost.owner && liveHost.primarySession && liveHost.project === 'synthetic-project' &&
      liveHost.cwd === cwd && liveHost.scopeStamp === scopeStamp && grant?.active === true &&
      grant.sessionId === admission.session_id && grant.messageId === admission.message_id &&
      admission.owner === true && admission.primary_session === true && admission.scope_identity === scopeStamp &&
      endpoint.ctx.invocation?.peer?.principal?.kind === 'owner'
  }
  intake = bindDshOwnerIntake({ ctx, ownerContext: endpoint.ctx, agent, ownerPrimarySession: true,
    project: 'synthetic-project', cwd, scopeStamp, identity, isAuthorized,
    async storeOriginal(payload, { signal }) {
      signal.throwIfAborted()
      assert.equal(isAuthorized(payload.admission), true)
      assert.equal(endpoint.ctx.invocation.peer.principal.kind, 'owner')
      assert.equal(identity('dsh', 'synthetic-project', agent.session.header.cwd), scopeStamp)
      return host('register', payload)
    },
  })
  async function prompt(requestId, content) {
    await SessionController.prototype.prompt.call(endpoint, { sessionId: agent.id, requestId, mode: 'queue', clientTimeZone: 'UTC', content: text(content) }, new AbortController().signal)
    await agent.whenIdle()
    await setImmediate()
    const status = await intake.flush()
    assert.deepEqual(status.errors, [])
    assert.deepEqual(result.streamErrors, [])
    assert.deepEqual(result.turnOutcomes.splice(0), ['completed'])
    return status
  }
  await prompt('learn', 'Always use SDK_AUTO theme.')
  assert.equal(host('inspect').indexRows, 1)
  const originalEvent = savedUserEvent
  ctx.emit('session/event', originalEvent.session, originalEvent.event)
  await setImmediate()
  const duplicateStatus = await intake.flush()
  assert.equal(duplicateStatus.duplicate, 1)
  assert.equal(host('inspect').indexRows, 1)
  result.duplicateEventChecked = true
  assert.deepEqual(host('learn').outcomes, ['active'])
  await prompt('observe-learned', '按当前偏好设置界面。')
  assert.deepEqual(host('withdraw-during-infer').outcomes, ['stale'])
  const finalStatus = await prompt('observe-withdrawn', '再次按当前偏好设置界面。')
  const final = host('inspect')
  assert.deepEqual(final.preferences, { format: 'MANUAL_KEEP' })
  assert.equal(final.indexRows, 3)
  assert.equal(result.admissionCount, 3)
  assert.equal(finalStatus.stored, 3)
  assert.equal(finalStatus.admitted, 3)
  assert.ok(finalStatus.filtered >= 4)
  assert.ok(result.sourceKinds.includes('goal'))
  assert.ok(result.sourceKinds.filter(kind => kind === 'plugin:hindsight').length >= 3)
  assert.equal(result.scriptedCalls, 3)
  assert.ok(result.authorizationChecks >= 3)
  assert.equal(result.networkAttempts, 0)
  assert.equal(result.helperReceipts.reduce((count, row) => count + (row.syntheticInferCalls ?? 0), 0), 2)
  result.intakeStatus = finalStatus
  result.status = 'passed'
} catch (error) {
  result.status = 'failed'
  result.error = { name: error.name, message: error.message, stack: error.stack }
  throw error
} finally {
  if (intake) intake.dispose()
  if (handle) await handle.dispose()
  if (ctx) await ctx.fiber.dispose()
  process.chdir(original)
  process.env = environment
  rmSync(root, { recursive: true, maxRetries: 4 })
  result.temporaryDirectoryRemoved = !existsSync(root)
  writeFileSync(output, JSON.stringify(result, null, 2), { flag: 'wx' })
}
assert.equal(result.temporaryDirectoryRemoved, true)
console.log(JSON.stringify({ status: result.status, admitted: result.admissionCount, stored: result.intakeStatus.stored,
  duplicateEventChecked: result.duplicateEventChecked, filtered: result.intakeStatus.filtered, stages: result.modelInputChecks,
  syntheticInferCalls: 2, realModelCalls: 0, networkAttempts: result.networkAttempts, temporaryDirectoryRemoved: true }))
