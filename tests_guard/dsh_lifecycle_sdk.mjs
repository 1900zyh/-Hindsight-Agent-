// A trusted synthetic bootstrap for the actual DSH host runtime.
// SDK controllers, persistence, queue commands and event folding remain real.
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
const bootNonce = randomUUID()
import { mkdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs'
import { join } from 'node:path'
import { Socket } from 'node:net'
import { pathToFileURL } from 'node:url'

export async function createHost(options) {
  try { return await createFixtureHost(options) }
  catch (error) { process.stderr.write((error?.stack ?? 'Synthetic bootstrap failed') + '\n'); throw error }
}

async function createFixtureHost(options) {
  const { root, sdk, upstream, repo, project, phase, kind, launchNonce } = options
  const receipt = { phase, kind: kind ?? null, nodePid: process.pid, execution: { launchNonce, bootNonce, pid: process.pid, parentPid: process.ppid }, networkAttempts: 0,
    scriptedCalls: 0, realModelCalls: 0, actualCommands: false, streamErrors: [],
    actualUserMessages: [], queueFlushes: 0, versions: {}, cleanupBypassed: false }
  const cwd = join(root, 'checkout'), home = join(root, 'home')
  mkdirSync(cwd, { recursive: true }); mkdirSync(home, { recursive: true })
  const oldCwd = process.cwd(), oldEnv = process.env
  const oldFetch = globalThis.fetch, oldConnect = Socket.prototype.connect
  const manifestPath = join(root, 'synthetic-sessions.json')
  const manifest = existsSync(manifestPath) ? JSON.parse(readFileSync(manifestPath, 'utf8')) : []
  const key = phase + '-' + (kind ?? 'all')
  const config = join(home, 'config-' + key + '.json')
  process.chdir(cwd)
  process.env = { SYSTEMROOT: oldEnv.SYSTEMROOT, WINDIR: oldEnv.WINDIR, PATH: oldEnv.PATH,
    HOME: home, USERPROFILE: home, APPDATA: home, LOCALAPPDATA: home, TEMP: root, TMP: root, TMPDIR: root,
    HINDSIGHT_CONFIG: config, MEMORY_GUARD_HOME: home, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => {
    receipt.networkAttempts++; throw new Error('Network prohibited in synthetic lifecycle fixture')
  }
  const load = async name => import(pathToFileURL(join(repo, 'memory_guard/bridge/' + name + '.mjs')).href)
  const { identity } = await load('identity')
  const { stage } = await load('stage')
  const { stageDshController } = await load('dsh_controller_stage')
  const { preparedMessageDigest } = await load('dsh_recovery')
  const stamp = identity('dsh', project, cwd), copy = join(root, 'plugin-' + key)
  stage(upstream, copy)
  writeFileSync(config, JSON.stringify({ autoInject: 'none', sessionContext: [], mapPathToBank: { [cwd]: project },
    harnesses: { dsh: { memoryGuardIdentities: { [project]: stamp } } } }))
  const staged = stageDshController(join(sdk, 'dsh-api-session-controller'), join(root, 'controller-' + key + '.mjs'))
  receipt.controllerSourceSha256 = staged.sourceSha256
  const services = ['dsh-session-persistence-jsonl', 'dsh-session-data-persisted', 'dsh-session-store',
    'dsh-session-projection', 'dsh-session-query', 'dsh-agent', 'dsh-system-prompt', 'dsh-tools',
    'dsh-tool-registry-native', 'dsh-agent-loop']
  const modules = {}
  for (const name of ['cordis', ...services]) {
    receipt.versions[name] = JSON.parse(readFileSync(join(sdk, name, 'package.json'), 'utf8')).version
    modules[name] = await import(pathToFileURL(join(sdk, name, 'lib/index.js')).href)
  }
  const ctx = new modules.cordis.Context(), text = value => [{ type: 'text', text: value }]
  ctx.provide('llm', { async prepareCall(configValue) {
    return { config: configValue, adapterDefaults: {}, async *stream() {
      receipt.scriptedCalls++
      yield { type: 'block-start', index: 0, blockType: 'text' }
      yield { type: 'text-delta', index: 0, text: 'scripted-ok' }
      yield { type: 'block-end', index: 0, block: text('scripted-ok')[0] }
      yield { type: 'finish', reason: { kind: 'stop' } }
    } }
  } })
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
    process.stderr.write((error?.stack ?? 'Synthetic agent failure') + '\n')
  })
  ctx.on('session/event', (session, event) => {
    if (event.type === 'user/message' && event.data.source.kind === 'user') receipt.actualUserMessages.push({
      session_id: session.id, message_id: event.data.id, request_id: event.data.source.rpcId,
      message_digest: preparedMessageDigest(event.data) })
  })
  const { apply } = await import(pathToFileURL(join(copy, 'dist/dsh.js')).href)
  await ctx.plugin({ name: 'hindsight', apply }).await()
  const { SessionController } = await import(pathToFileURL(staged.output).href)
  const controllerPlugin = ctx.plugin(SessionController, {})
  await controllerPlugin.await()
  const controller = ctx.sessionController
  assert.equal(controller.commands.constructor.name, 'SessionCommandController')
  receipt.actualCommands = true
  const ownerContext = ctx.extend({ invocation: { peer: { principal: { kind: 'owner' } } } })
  const handles = [], held = [], grants = new Map()
  async function hold(agent) {
    const gate = Promise.withResolvers(), entered = Promise.withResolvers()
    const work = agent.runMaintenance(async () => { entered.resolve(); await gate.promise })
    held.push({ gate, work }); await entered.promise
  }
  const primary = await ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'scripted' } })
  receipt.primarySessionId = primary.agent.id
  handles.push(primary)
  if (phase === 'prepare') await hold(primary.agent)
  if (phase === 'recover' || phase === 'replay') {
    for (const row of manifest) grants.set(row.request_id, row.message_id)
  }
  return { ctx, controller, agent: primary.agent, ownerPrimarySession: true, project, cwd, scopeStamp: stamp,
    identity, ownerContext,
    isAuthorized(admission) { return grants.get(admission.request_id) === admission.message_id },
    reviewOriginal(request, message) {
      assert.ok(['prepare', 'live'].includes(phase))
      grants.set(request.requestId, message.id)
      const row = { kind: kind ?? phase, session_id: primary.agent.id, message_id: message.id, request_id: request.requestId }
      assert.equal(manifest.some(value => value.kind === (kind ?? phase)), false)
      manifest.push(row); writeFileSync(manifestPath, JSON.stringify(manifest))
      return { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
        project_only: false, quoted: false, chunked: false, sensitive: [] },
        provenance: { version: 'v1', context: '', sources: [] }, topic: null }
    },
    onMemoryFailure(code) { receipt.memoryFailures ??= []; receipt.memoryFailures.push(code) },
    async command(payload) {
      if (payload.action === 'wait') {
        assert.equal(phase, 'live')
        await primary.agent.whenIdle()
        assert.equal(await ctx.sessions.flush(primary.agent.session), true)
        receipt.queueFlushes++
        return receipt
      }
      if (payload.action === 'consume') {
        assert.equal(phase, 'consume'); assert.equal(manifest.length, 4)
        for (const mode of ['changed', 'removed']) {
          const row = manifest.find(value => value.kind === mode)
          const handle = await ctx.agents.resume({ resumeSessionId: row.session_id,
            agentOptions: { provider: 'fixture', model: 'scripted' } })
          handles.push(handle); await hold(handle.agent)
          assert.deepEqual(await ownerContext.sessionController.updateQueue({ sessionId: row.session_id,
            itemId: row.message_id, action: mode === 'changed' ?
              { kind: 'edit', content: text('driver / version = EDITED52') } : { kind: 'remove' } }), { accepted: true })
          assert.equal(await ctx.sessions.flush(handle.agent.session), true); receipt.queueFlushes++
        }
        const target = manifest.find(value => value.kind === 'consumed')
        assert.deepEqual(await ownerContext.sessionController.resumeQueue({ sessionId: target.session_id }), { accepted: true })
        const agent = ctx.agents.get(target.session_id)
        await agent.whenIdle(); assert.equal(await ctx.sessions.flush(agent.session), true); receipt.queueFlushes++
        assert.equal(receipt.scriptedCalls, 1)
        assert.equal(receipt.actualUserMessages.length, 1)
        return receipt
      }
      if (payload.action === 'receipt') return { ...receipt, manifest: manifest.map(({ kind: name, ...row }) => ({ kind: name, ...row })) }
      if (payload.action === 'checkpoint') {
        receipt.cleanupBypassed = true
        const result = { ...receipt, expectedExit: payload.exitCode }
        setTimeout(() => process.exit(payload.exitCode), 60)
        return result
      }
      throw new Error('Unknown synthetic host action')
    },
    async close() {
      for (const row of held) row.gate.resolve()
      await Promise.allSettled(held.map(row => row.work))
      await controllerPlugin.dispose()
      for (const handle of handles) await handle.dispose()
      await ctx.fiber.dispose()
      process.chdir(oldCwd); process.env = oldEnv
      globalThis.fetch = oldFetch; Socket.prototype.connect = oldConnect
    },
  }
}
