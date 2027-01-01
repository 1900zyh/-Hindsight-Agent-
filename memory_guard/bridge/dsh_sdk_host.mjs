// Explicit isolated SDK composition. No installed configuration or model is selected.
// Third-party bundles stay at their reviewed paths. stageDshController preserves
// the MIT notice alongside its external copy. This file contains no SDK source.
import { createHash } from 'node:crypto'
import { readFileSync, realpathSync, statSync } from 'node:fs'
import { isAbsolute, join, relative, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { stageHostCopy } from './stage.mjs'
import { stageDshController } from './dsh_controller_stage.mjs'
import { identity } from './identity.mjs'

const versions = Object.freeze({
  cordis: '4.3.0',
  'dsh-session-persistence-jsonl': '0.4.0-rc.2',
  'dsh-session-data-persisted': '0.4.0-rc.2',
  'dsh-session-store': '0.4.0-rc.2',
  'dsh-session-projection': '0.4.0-rc.2',
  'dsh-session-query': '0.4.0-rc.2',
  'dsh-agent': '0.4.0-rc.2',
  'dsh-system-prompt': '0.4.0-rc.2',
  'dsh-tools': '0.4.0-rc.2',
  'dsh-tool-registry-native': '0.4.0-rc.2',
  'dsh-agent-loop': '0.4.0-rc.2',
})
const providers = Object.freeze(['llm', 'attachments', 'fileUploads', 'agentDefaultModel',
  'remoteAccess', 'typert', 'typertGateway', 'workspaceRegistry'])
const sha = value => createHash('sha256').update(value).digest('hex')
const real = value => {
  if (typeof value !== 'string' || !isAbsolute(value)) throw new TypeError('Expected an explicit absolute local path')
  return realpathSync(value)
}
const inside = (root, target) => {
  const part = relative(root, target)
  return !isAbsolute(part) && part !== '..' && !part.startsWith('..' + sep)
}
const synchronous = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') {
    Promise.resolve(value).catch(() => {})
    throw new TypeError('Expected a synchronous host attestation')
  }
  return value
}

// startup paths and callbacks come only from the Python-selected bootstrap.
// provideServices(ctx) returns actual host services, including llm.prepareCall.
// No provider stub, model name, credential lookup or owner principal is created.
export async function createDshSdkHost({ sdkRoot, codingAgents, stagingDirectory, sessionsDirectory,
  project, cwd, scopeStamp, provideServices, nativeTools, openPrimary, ownerContextFor,
  isAuthorized, reviewOriginal, bindMemoryReader, onMemoryFailure = () => {}, signal }) {
  for (const callback of [provideServices, openPrimary, ownerContextFor, isAuthorized, reviewOriginal, bindMemoryReader, onMemoryFailure]) {
    if (typeof callback !== 'function') throw new TypeError('Expected explicit trusted host callbacks')
  }
  if (!Array.isArray(nativeTools) || nativeTools.some(name => typeof name !== 'string' || !name)) {
    throw new TypeError('Expected explicit SDK services and native tool allow-list')
  }
  const sdk = real(sdkRoot), upstream = real(codingAgents), stage = real(stagingDirectory)
  const sessions = real(sessionsDirectory), work = real(cwd)
  const repository = real(fileURLToPath(new URL('../..', import.meta.url)))
  if (![sdk, upstream, stage, sessions, work].every(path => statSync(path).isDirectory()) ||
      [sdk, upstream, repository].some(root => inside(root, stage) || inside(root, sessions)) ||
      identity('dsh', project, work) !== scopeStamp) throw new Error('Unverified isolated SDK binding')
  const check = () => {
    signal?.throwIfAborted()
    if (identity('dsh', project, work) !== scopeStamp) throw new Error('SDK project identity changed')
  }
  // Complete the reviewed entry inventory before importing or starting SDK services.
  const entries = Object.entries(versions).map(([name, version]) => {
    const root = join(sdk, name), entry = realpathSync(join(root, 'lib/index.js'))
    const pkg = JSON.parse(readFileSync(join(root, 'package.json'), 'utf8'))
    if (pkg.name !== '@deepseek-ai/' + name || pkg.version !== version || pkg.license !== 'MIT') throw new Error('Unreviewed SDK service ' + name)
    return [name, entry, sha(readFileSync(entry))]
  })
  check()
  const pluginPath = join(stage, 'hindsight')
  stageHostCopy(upstream, pluginPath)
  const staged = stageDshController(join(sdk, 'dsh-api-session-controller'), join(stage, 'controller.mjs'))
  const [, cordisEntry] = entries.find(([name]) => name === 'cordis')
  const cordis = await import(pathToFileURL(cordisEntry).href)
  check()
  const ctx = new cordis.Context()
  let primary, controllerPlugin, closing
  const close = () => {
    if (closing) return closing
    closing = (async () => {
      const outcomes = []
      if (controllerPlugin) outcomes.push(await Promise.allSettled([Promise.resolve().then(() => controllerPlugin.dispose())]))
      if (primary?.handle) outcomes.push(await Promise.allSettled([Promise.resolve().then(() => primary.handle.dispose())]))
      outcomes.push(await Promise.allSettled([Promise.resolve().then(() => ctx.fiber.dispose())]))
      if (outcomes.flat().some(row => row.status === 'rejected')) throw new Error('SDK cleanup unconfirmed')
    })()
    return closing
  }
  try {
    const providerServices = synchronous(() => provideServices(ctx))
    if (!providerServices || Object.keys(providerServices).sort().join(',') !== [...providers].sort().join(',') ||
        providers.some(name => !providerServices[name] || typeof providerServices[name] !== 'object')) {
      throw new TypeError('Expected explicit actual SDK service implementations')
    }
    for (const name of providers) ctx.provide(name, providerServices[name])
    for (const [name, entry] of entries) {
      if (name === 'cordis') continue
      const module = await import(pathToFileURL(entry).href)
      check()
      const options = name === 'dsh-session-persistence-jsonl' ? { root: sessions, compression: 'none' }
        : name === 'dsh-tool-registry-native' ? { allow: [...nativeTools] } : {}
      const handle = ctx.plugin(module.default ?? module, options)
      await handle.await()
      check()
    }
    // The runtime owns the storage transport. The bootstrap can request only
    // this single reader binding before the host-bound plugin is installed.
    await bindMemoryReader()
    check()
    const { apply } = await import(pathToFileURL(join(pluginPath, 'dist/dsh.js')).href)
    const plugin = ctx.plugin({ name: 'hindsight', apply })
    await plugin.await()
    check()
    const { SessionController } = await import(pathToFileURL(staged.output).href)
    controllerPlugin = ctx.plugin(SessionController, {})
    await controllerPlugin.await()
    check()
    primary = await openPrimary(ctx)
    check()
    const agent = primary?.handle?.agent
    if (primary.ownerPrimarySession !== true || !agent?.session ||
        agent.id !== agent.session.header.id || identity('dsh', project, agent.session.header.cwd) !== scopeStamp) {
      throw new Error('Unverified primary SDK session')
    }
    const ownerContext = synchronous(() => ownerContextFor(ctx, agent))
    if (ownerContext?.invocation?.peer?.principal?.kind !== 'owner' || !ownerContext.sessionController) {
      throw new Error('Expected a currently authenticated owner context')
    }
    return Object.freeze({ ctx, controller: ctx.sessionController, agent, ownerContext, ownerPrimarySession: true,
      project, cwd: work, scopeStamp, identity, isAuthorized, reviewOriginal, onMemoryFailure, close,
      sdk: Object.freeze({ versions: { ...versions },
        serviceSha256: Object.fromEntries(entries.map(([name, entry, digest]) => [name, digest])),
        controllerSourceSha256: staged.sourceSha256, controllerLicense: staged.license }) })
  } catch (error) {
    await close().catch(() => {})
    throw error
  }
}
