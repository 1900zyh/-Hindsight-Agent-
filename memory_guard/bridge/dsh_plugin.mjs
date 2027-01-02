// Attach to services owned by the existing Desktop Cordis host.
// The startup-owned service supplies policy and storage. This plugin never
// creates a Context, an Agent, provider credentials or an owner principal.
import { createDshLifecycle } from './dsh_lifecycle.mjs'
import { bindDshSessionFactory } from './dsh_controller.mjs'
import { bindDshSession } from './host.mjs'
import { registerDshRecallRetirementGuard } from './dsh_recall_retirement.mjs'

export const name = 'hindsight-memory-guard'
export const inject = ['memoryGuardHost', 'agents', 'sessionController', 'sessions', 'sessionPersistence']
const original = value => value?.[Symbol.for('cordis.original')] ?? value
const sync = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') { Promise.resolve(value).catch(() => {}); throw new TypeError('Expected synchronous host policy') }
  return value
}

export async function apply(ctx) {
  const host = ctx.memoryGuardHost, controller = ctx.sessionController
  // A traced service's ctx is the caller context. Residual cleanup must be
  // owned by the controller's construction context so plugin unload keeps it.
  const controllerContext = original(controller)?.ctx
  if (!host || typeof host.isPrimary !== 'function' || typeof host.openSession !== 'function' ||
      !host.readPlugin || typeof ctx.agents?.list !== 'function') throw new TypeError('Expected startup-owned guard host')
  const registry = new Map(), flights = new Map(), pending = new Set()
  const abort = new AbortController()
  let closed = false, generation = 0, readerPlugin
  const current = () => {
    if (closed || abort.signal.aborted || original(ctx.memoryGuardHost) !== original(host) ||
        original(ctx.sessionController) !== original(controller)) throw new Error('Guard plugin binding changed')
  }
  const report = code => { try { host.onFailure?.(code) } catch {} }
  function closeCapability(entry) {
    if (!entry.closingCapability) {
      // Invoke synchronously so a maintenance wait cannot retain authority.
      try { entry.closingCapability = Promise.resolve(entry.capability.close()) }
      catch (error) { entry.closingCapability = Promise.reject(error) }
      void entry.closingCapability.catch(() => report('plugin_session_cleanup_failed'))
    }
    return entry.closingCapability
  }
  async function detach(agent) {
    const key = original(agent), entry = registry.get(key)
    if (!entry) return
    registry.delete(key)
    entry.channel?.close()
    entry.lifecycle.revoke()
    const closingCapability = closeCapability(entry)
    await entry.lifecycle.shutdown()
    await closingCapability
  }
  async function enroll(agent, { source, signal } = {}) {
    current()
    signal?.throwIfAborted()
    const key = original(agent), epoch = generation
    if (flights.has(key)) return flights.get(key)
    const session = agent.session
    const work = (async () => {
      let capability, lifecycle, channel
      try {
        const prior = registry.get(key)
        if (prior) {
          const primary = sync(() => host.isPrimary(agent, { source })) === true
          if (primary && prior.channel.status?.().closed === false) return
          await detach(agent)
          current(); signal?.throwIfAborted()
          if (!primary) return
        }
        if (original(ctx.agents.get(agent.id)) !== key || sync(() => host.isPrimary(agent, { source })) !== true) return
        capability = await host.openSession({ agent, controller, source, signal: abort.signal })
        current(); signal?.throwIfAborted()
        if (epoch !== generation || agent.session !== session || original(ctx.agents.get(agent.id)) !== key ||
            sync(() => host.isPrimary(agent, { source })) !== true) throw new Error('Primary enrollment changed')
        for (const method of ['identity','request','isAuthorized','reviewOriginal','read','isReadAuthorized','close']) {
          if (typeof capability?.[method] !== 'function') throw new TypeError('Expected fixed session capability')
        }
        lifecycle = createDshLifecycle({ ctx, controller, agent, ownerPrimarySession: true,
          project: capability.project, cwd: capability.cwd, scopeStamp: capability.scopeStamp, identity: capability.identity,
          request: capability.request, isAuthorized: capability.isAuthorized, reviewOriginal: capability.reviewOriginal,
          qualifyOriginals: true, onMemoryFailure: report })
        await lifecycle.start()
        current(); signal?.throwIfAborted()
        if (agent.session !== session || original(ctx.agents.get(agent.id)) !== key) throw new Error('Enrolled session disappeared')
        channel = bindDshSession(agent, async (scope, operation, query, options) => {
          current()
          await lifecycle.beforeRead({ signal: options.signal })
          current()
          return capability.read(scope, operation, query ?? '', options)
        }, { isAuthorized: execution => {
          try { current(); return sync(() => capability.isReadAuthorized(execution)) === true } catch { return false }
        }, ...(typeof capability.taskProjection === 'function' ? { taskProjection: async (step, message) => {
          current()
          await lifecycle.beforeRead({ signal: step.signal })
          current()
          return capability.taskProjection(step, message)
        } } : {}), onPairClosed: execution => {
          if (typeof capability.onPairClosed === 'function') sync(() => capability.onPairClosed(execution))
        } })
        registry.set(key, { agent, capability, lifecycle, channel })
      } catch (error) {
        channel?.close()
        lifecycle?.revoke()
        await lifecycle?.shutdown().catch(() => {})
        await Promise.resolve().then(() => capability?.close?.()).catch(() => {})
        throw error
      }
    })()
    flights.set(key, work); pending.add(work)
    try { await work }
    finally { flights.delete(key); pending.delete(work) }
  }
  const offFactory = bindDshSessionFactory(controller, enroll)
  ctx.on('agent/created', event => enroll(event.agent, event))
  ctx.on('agent/disposed', event => {
    const task = detach(event.agent ?? event)
    pending.add(task); void task.finally(() => pending.delete(task)).catch(() => report('plugin_session_cleanup_failed'))
  })
  ctx.effect(() => async () => {
    if (closed) return
    closed = true; generation++; abort.abort(); offFactory()
    const retirements = []
    for (const entry of registry.values()) {
      entry.channel.close(); entry.lifecycle.revoke(); closeCapability(entry)
      if (original(ctx.agents.get(entry.agent.id)) !== original(entry.agent)) continue
      try {
        // This small guard belongs to the still-live controller. If the agent
        // is busy, it retires old recall before a future downstream step.
        retirements.push(registerDshRecallRetirementGuard({ ctx: controllerContext, agent: entry.agent,
          flushSession: session => controllerContext.sessions.flush(session), onFailure: report }))
      } catch { report('plugin_recall_retirement_unconfirmed') }
    }
    await Promise.allSettled([...pending])
    await readerPlugin?.dispose()
    await Promise.allSettled(retirements.map(guard => guard.attemptMaintenance()))
    await Promise.allSettled([...registry.values()].map(entry => detach(entry.agent)))
  }, 'memory-guard-existing-host-lifetime')
  // A loader dependency can become available before every created event has
  // fired. Subscribe first, then enroll the exact current registry objects.
  for (const agent of ctx.agents.list()) await enroll(agent, { source: 'existing' })
  current()
  readerPlugin = ctx.plugin(host.readPlugin)
  await readerPlugin.await()
  current()
  host.onLoaded?.({ plugin: name, controller, agents: [...registry.values()].map(row => row.agent), context: ctx })
}

export default { name, inject, apply }
