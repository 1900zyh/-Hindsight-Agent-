// Synthetic dependencies for the real, non-test SDK composition and runtime.
// This file supplies no network client or installed client configuration.
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { Socket } from 'node:net'
import { pathToFileURL } from 'node:url'

export async function createHost(options, { bindMemoryReader }) {
  const { root, sdk, package: upstream, repo, project, phase, resumeSessionId } = options
  const home = join(root, 'home'), cwd = join(root, 'checkout')
  const stage = join(root, 'stage-' + phase), sessions = join(root, 'sessions')
  for (const directory of [home, cwd, stage, sessions]) mkdirSync(directory, { recursive: true })
  const originalCwd = process.cwd(), originalEnv = process.env
  const originalFetch = globalThis.fetch, originalConnect = Socket.prototype.connect
  const config = join(home, 'config-' + phase + '.json')
  const admissionsFile = join(root, 'admissions.json')
  const admissions = existsSync(admissionsFile) ? JSON.parse(readFileSync(admissionsFile, 'utf8')) : []
  const grants = new Map(admissions.map(value => [value.request_id, value.message_id]))
  const receipt = { phase, pid: process.pid, realModelCalls: 0, networkAttempts: 0, calls: [],
    actualUserMessages: [], streamErrors: [], memoryFailures: [], primarySessionId: null }
  process.chdir(cwd)
  process.env = { SYSTEMROOT: originalEnv.SYSTEMROOT, WINDIR: originalEnv.WINDIR, PATH: originalEnv.PATH,
    HOME: home, USERPROFILE: home, APPDATA: home, LOCALAPPDATA: home, TEMP: root, TMP: root, TMPDIR: root,
    HINDSIGHT_CONFIG: config, MEMORY_GUARD_HOME: home, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => { receipt.networkAttempts++; throw new Error('Synthetic SDK network disabled') }
  const load = name => import(pathToFileURL(join(repo, 'memory_guard/bridge', name + '.mjs')).href)
  const { createDshSdkHost } = await load('dsh_sdk_host')
  const { identity } = await load('identity')
  const stamp = identity('dsh', project, cwd)
  writeFileSync(config, JSON.stringify({ autoInject: 'recall', sessionContext: [], mapPathToBank: { [cwd]: project },
    harnesses: { dsh: { memoryGuardIdentities: { [project]: stamp } } } }))
  const text = value => [{ type: 'text', text: value }]
  let host
  try {
    host = await createDshSdkHost({ sdkRoot: sdk, codingAgents: upstream, stagingDirectory: stage,
      sessionsDirectory: sessions, cwd, project, scopeStamp: stamp, nativeTools: [], bindMemoryReader,
      provideServices(ctx) {
        ctx.on('agent/error', ({ error }) => { receipt.streamErrors.push(error?.name ?? 'Agent error') })
        ctx.on('session/event', (session, event) => {
          if (event.type === 'user/message' && event.data.source.kind === 'user') receipt.actualUserMessages.push({
            session_id: session.id, message_id: event.data.id, request_id: event.data.source.rpcId })
        })
        return { llm: { async prepareCall(configValue) { return { config: configValue, adapterDefaults: {},
          async *stream({ messages }) {
            receipt.calls.push(structuredClone(messages))
            yield { type: 'block-start', index: 0, blockType: 'text' }
            yield { type: 'text-delta', index: 0, text: 'scripted-ok' }
            yield { type: 'block-end', index: 0, block: text('scripted-ok')[0] }
            yield { type: 'finish', reason: { kind: 'stop' } }
          } } } },
          attachments: { imageLimits: { maxImageBytes: 1048576, maxImagesPerMessage: 1,
            maxMessageImageBytes: 1048576, maxImagePixels: 1048576, maxImageDimension: 1024, mediaTypes: ['image/png'] },
            admitPromptContent: async content => content },
          fileUploads: { registerAgentResolver() { return () => {} }, retirePrompt() {},
            bindPrompt() { return { commit() {}, [Symbol.dispose]() {} } } },
          agentDefaultModel: { currentSelection: () => ({ provider: 'fixture', model: 'scripted' }) },
          remoteAccess: { allows: () => true },
          typert: { resources: { register() {} }, lookups: { configure() {} }, contexts: { configureHost() {} } },
          typertGateway: {}, workspaceRegistry: { archivedSessionIds: [] },
        }
      },
      async openPrimary(ctx) {
        const handle = resumeSessionId ? await ctx.agents.resume({ resumeSessionId,
          agentOptions: { provider: 'fixture', model: 'scripted' } }) : await ctx.agents.create({
            meta: { cwd }, agentOptions: { provider: 'fixture', model: 'scripted' } })
        receipt.primarySessionId = handle.agent.id
        return { handle, ownerPrimarySession: true }
      },
      ownerContextFor(ctx) { return ctx.extend({ invocation: { peer: { principal: { kind: 'owner' } } } }) },
      isAuthorized(admission) { return grants.get(admission.request_id) === admission.message_id },
      reviewOriginal(request, message) {
        grants.set(request.requestId, message.id)
        const content = message.content.map(part => part.text).join('\n')
        const record = ['driver 当前版本是6。', '之前driver版本记错了，正确是7。'].includes(content)
        if (record) {
          const admission = { session_id: request.sessionId, message_id: message.id, request_id: request.requestId }
          if (!admissions.some(value => value.request_id === admission.request_id)) {
            admissions.push(admission); writeFileSync(admissionsFile, JSON.stringify(admissions))
          }
        }
        return { policy: { record, withdrawn: false, subagent: false, temporary: false, project_only: false,
          quoted: false, chunked: false, sensitive: [] }, provenance: { version: 'v1', context: '', sources: [] }, topic: null }
      },
      onMemoryFailure(code) { receipt.memoryFailures.push(code) },
    })
    return { ...host,
      async command(payload) {
        if (payload.action === 'wait') {
          // No intake flush or recovery is used as a correction barrier here.
          await host.agent.whenIdle()
          assert.equal(await host.ctx.sessions.flush(host.agent.session), true)
          return { idle: true }
        }
        if (payload.action === 'receipt') return { ...receipt, sdk: host.sdk }
        if (payload.action === 'public-log') {
          const handle = await host.ctx.sessionPersistence.open(host.agent.id, 'read')
          try {
            const { events } = await handle.read()
            assert.deepEqual(events.map(event => event.seq), events.map((_, index) => index))
            return { sessionId: handle.header.id, inheritedEventCount: handle.inheritedEventCount,
              eventCount: events.length, eventTypes: events.map(event => event.type),
              ownerRequestIds: events.filter(event => event.type === 'user/message' &&
                event.data.source?.kind === 'user').map(event => event.data.source.rpcId),
              publicPersistenceRead: true }
          } finally { await handle.close() }
        }
        throw new Error('Unknown synthetic read command')
      },
      async close() {
        try { await host.close() }
        finally {
          process.chdir(originalCwd); process.env = originalEnv
          globalThis.fetch = originalFetch; Socket.prototype.connect = originalConnect
        }
      },
    }
  } catch (error) {
    await host?.close?.().catch(() => {})
    process.chdir(originalCwd); process.env = originalEnv
    globalThis.fetch = originalFetch; Socket.prototype.connect = originalConnect
    process.stderr.write((error?.stack ?? 'Synthetic SDK host failure') + '\n')
    throw error
  }
}
