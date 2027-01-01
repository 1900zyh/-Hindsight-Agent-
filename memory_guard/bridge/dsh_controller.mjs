// Explicit host binding for the version-pinned staged public DSH controller.
// No prototype or agent methods are replaced, and imports alone install nothing.
import { AsyncLocalStorage } from 'node:async_hooks'
import { isDeepStrictEqual } from 'node:util'
import { bindDshOwnerIntake } from './dsh_owner_intake.mjs'
import { preparedMessageDigest } from './dsh_recovery.mjs'

const staged = new WeakSet(), bindings = new WeakMap(), invocation = new AsyncLocalStorage()
const sessionFactories = new WeakMap()
const coldFlights = new WeakMap()

// A startup-owned registrar can enroll a cold session once its real Agent
// has been resolved. It grants no recording rights and cannot create owner
// attribution. The actual controller invocation supplies that attribution.
export function bindDshSessionFactory(controller, enroll) {
  const key = original(controller)
  if (!staged.has(key) || sessionFactories.has(key) || typeof enroll !== 'function') throw new TypeError('Expected staged controller factory')
  sessionFactories.set(key, enroll)
  return () => { if (sessionFactories.get(key) === enroll) sessionFactories.delete(key) }
}

export async function ensurePromptBinding(commands, request, source, agent) {
  const call = invocation.getStore()
  if (!call?.lazy) return
  if (source?.kind !== 'user') return
  const current = () => !call.signal.aborted && owner(call.ownerInvocation) && owner(call.controller.ctx.invocation) &&
    original(call.controller.commands) === call.commands && original(commands) === call.commands &&
    request === call.request && isDeepStrictEqual(request, call.snapshot) && source.kind === 'user' &&
    source.principal === undefined && source.rpcId === request.requestId && request.sessionId === agent.id &&
    sessionFactories.get(original(call.controller)) === call.factory
  if (!current()) throw new Error('Cold prompt owner binding unavailable')
  await call.factory(agent, { signal: call.signal, source: 'owner-prompt' })
  if (!current()) throw new Error('Cold prompt binding changed')
  const binding = bindings.get(original(call.controller))?.get(agent.id)
  // A project the trusted factory did not enroll keeps ordinary SDK behavior.
  // It receives no guard admission and has no registered read channel.
  if (!binding) return
  if (binding.disposed || original(binding.agent) !== original(agent)) throw new Error('Cold primary session is not enrolled')
  call.binding = binding
  call.lazy = false
  call.cancel = () => {
    call.cancelled = true
    if (call.ticket && !call.ticket.settled && !call.ticket.cancelled) {
      call.ticket.cancelled = true
      call.ticket.abort.abort()
      if (call.ticket.tracked) { try { binding.intake.cancel(call.ticket.messageId) } catch {} }
    }
    call.release()
  }
  call.signal.addEventListener('abort', call.cancel, { once: true })
  call.release = () => call.signal.removeEventListener('abort', call.cancel)
  binding.calls.add(call)
}
// Cordis public services trace calls through per-invocation proxies. Preserve
// that proxy for ctx.invocation, and use its public original identity for maps.
const original = value => value?.[Symbol.for('cordis.original')] ?? value
const owner = value => value?.peer?.principal?.kind === 'owner'
const syncResult = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') {
    Promise.resolve(value).catch(() => {})
    throw new TypeError('Expected a synchronous host callback')
  }
  return value
}

// Called only by the reviewed staged constructor. This is a local integration
// handshake, not a remote grant or a protection against arbitrary host code.
export function registerStagedController(controller) {
  const key = original(controller)
  if (staged.has(key)) return
  staged.add(key)
  if (typeof controller.ctx?.effect === 'function') {
    controller.ctx.effect(() => () => {
      for (const binding of [...(bindings.get(key)?.values() ?? [])]) binding.dispose()
      sessionFactories.delete(key)
      coldFlights.delete(key)
      staged.delete(key)
    }, 'memory-controller-lifetime')
  }
}

export function bindDshControllerIntake({ controller, ctx, agent, ownerPrimarySession, project, cwd, scopeStamp,
  identity, isAuthorized, storeOriginal, reviewOriginal, applyExcludedOriginal, prepareOriginal = null,
  onMemoryFailure = () => {}, onDisposed = () => {} }) {
  const key = original(controller), sessionId = agent?.session?.header?.id
  if (!staged.has(key) || !controller?.commands || !controller.ctx || bindings.get(key)?.has(sessionId) ||
      typeof reviewOriginal !== 'function' || typeof applyExcludedOriginal !== 'function' ||
      typeof onMemoryFailure !== 'function' || typeof onDisposed !== 'function' ||
      typeof isAuthorized !== 'function' || typeof storeOriginal !== 'function' ||
      (prepareOriginal !== null && (typeof prepareOriginal !== 'function' || typeof ctx.sessions?.flush !== 'function'))) {
    throw new TypeError('Expected an unbound staged public controller session and trusted host callbacks')
  }
  const binding = { controller, key, sessionId, commands: original(controller.commands), agent, session: agent?.session, disposed: false,
    calls: new Set(), tickets: new Map(), flights: new Map(), acceptances: new Map(), nonOwnerFiltered: 0,
    prepared: 0, durableAccepted: 0, acceptanceReview: 0, consumptionDurable: 0 }
  binding.prepareOriginal = prepareOriginal
  binding.identity = identity
  binding.project = project
  binding.cwd = cwd
  binding.scopeStamp = scopeStamp
  binding.authorized = isAuthorized
  binding.scopeMatches = () => agent.session === binding.session && agent.id === sessionId &&
    binding.session.header?.id === sessionId &&
    identity('dsh', project, cwd) === scopeStamp &&
    identity('dsh', project, binding.session.header.cwd) === scopeStamp
  binding.flushSession = async () => {
    if (!binding.scopeMatches()) throw new Error('Session persistence unconfirmed')
    const flushed = await ctx.sessions.flush(binding.session)
    if (!binding.scopeMatches() || flushed !== true) {
      throw new Error('Session persistence unconfirmed')
    }
  }
  binding.report = code => {
    try { syncResult(() => onMemoryFailure(code)) } catch {}
  }
  const currentTicket = admission => {
    if (admission?.session_id !== sessionId || admission.scope_identity !== scopeStamp ||
        admission.owner !== true || admission.primary_session !== true) return null
    const ticket = binding.tickets.get(admission.message_id)
    return ticket && ticket.requestId === admission.request_id && !ticket.cancelled ? ticket : null
  }
  // An explicit non-owner principal can only exclude a message. Its absence
  // never establishes a grant. Unregistered owner-shaped events still fail.
  const intakeContext = { on(event, callback) {
    if (event !== 'session/event') return ctx.on(event, callback)
    return ctx.on(event, (session, entry) => {
      if (session === agent.session && entry?.type === 'user/message' && entry.data?.source?.principal !== undefined) {
        binding.nonOwnerFiltered++
        return
      }
      callback(session, entry)
    })
  } }
  const intake = bindDshOwnerIntake({ ctx: intakeContext, agent, ownerPrimarySession, project, cwd, scopeStamp, identity,
    ownerContext: { get invocation() { return invocation.getStore()?.ownerInvocation } },
    isAuthorized(admission) {
      return !binding.disposed && binding.scopeMatches() && original(controller.commands) === binding.commands &&
        currentTicket(admission) !== null && syncResult(() => isAuthorized(admission)) === true
    },
    async storeOriginal(payload, options) {
      const ticket = currentTicket(payload.admission)
      if (!ticket || binding.disposed) throw new Error('Controller memory permission unavailable')
      if (prepareOriginal !== null) {
        await binding.flushSession()
        options.signal.throwIfAborted()
        if (!currentTicket(payload.admission) || binding.disposed ||
            original(controller.commands) !== binding.commands ||
            identity('dsh', project, cwd) !== scopeStamp ||
            identity('dsh', project, agent.session.header.cwd) !== scopeStamp ||
            syncResult(() => isAuthorized(payload.admission)) !== true) {
          throw new Error('Controller memory permission unavailable')
        }
        binding.consumptionDurable++
      }
      return storeOriginal(payload, options)
    },
  })
  binding.intake = intake
  binding.reviewOriginal = reviewOriginal
  binding.applyExcludedOriginal = applyExcludedOriginal
  let offDispose
  function dispose() {
    if (binding.disposed) return
    binding.disposed = true
    const sessions = bindings.get(key)
    if (sessions?.get(sessionId) === binding) {
      sessions.delete(sessionId)
      if (sessions.size === 0) bindings.delete(key)
    }
    for (const call of binding.calls) call.cancel()
    for (const ticket of binding.tickets.values()) { ticket.cancelled = true; ticket.abort.abort(); ticket.release() }
    binding.calls.clear()
    binding.tickets.clear()
    intake.dispose()
    try { offDispose?.() } catch { binding.report('controller_listener_cleanup_failed') }
    try { syncResult(onDisposed) } catch { binding.report('controller_disposal_callback_failed') }
  }
  binding.dispose = dispose
  try {
    offDispose = ctx.on('agent/disposed', event => {
      if (original(event?.agent ?? event) === original(agent)) dispose()
    })
    if (typeof offDispose !== 'function') throw new TypeError('Expected a removable lifecycle listener')
    let sessions = bindings.get(key)
    if (!sessions) bindings.set(key, sessions = new Map())
    sessions.set(sessionId, binding)
  } catch (error) { dispose(); throw error }
  return Object.freeze({
    async flush() {
      try { return await intake.flush() }
      finally {
        // The intake rechecks the receipt after storeOriginal resolves. Keep
        // cancellation attached through that final validation boundary.
        if (intake.status().pending === 0) {
          for (const ticket of binding.tickets.values()) { ticket.settled = true; ticket.release() }
        }
      }
    },
    status: () => Object.freeze({ ...intake.status(), controllerBound: !binding.disposed,
      activePrompts: binding.calls.size, nonOwnerFiltered: binding.nonOwnerFiltered, prepared: binding.prepared,
      durableAccepted: binding.durableAccepted, acceptanceReview: binding.acceptanceReview,
      consumptionDurable: binding.consumptionDurable }),
    acceptance(requestId) { return Object.freeze({ state: binding.acceptances.get(requestId)?.acceptance ?? 'unknown' }) },
    consumptionSignal(admission) {
      const ticket = currentTicket(admission)
      if (binding.disposed || !ticket || !ticket.tracked ||
          !binding.scopeMatches() || syncResult(() => isAuthorized(admission)) !== true) {
        throw new Error('Consumption permission unavailable')
      }
      return ticket.abort.signal
    },
    dispose,
  })
}

export function enterPrompt(controller, request, signal, operation, factoryChecked = false) {
  const controllerKey = original(controller)
  const binding = bindings.get(controllerKey)?.get(request?.sessionId)
  const currentFactory = sessionFactories.get(controllerKey)
  const flightKey = JSON.stringify([request?.sessionId, request?.requestId])
  if (currentFactory && owner(controller.ctx.invocation) && signal?.aborted === false) {
    const pendingCold = coldFlights.get(controllerKey)?.get(flightKey)
    if (pendingCold) return pendingCold
  }
  if (binding && currentFactory && !factoryChecked && owner(controller.ctx.invocation) && signal?.aborted === false) {
    // Only a fresh actual owner prompt can request a trusted new capability.
    return Promise.resolve(currentFactory(binding.agent, { signal, source: 'owner-prompt' })).then(() => {
      signal.throwIfAborted()
      return enterPrompt(controller, request, signal, operation, true)
    })
  }
  if (!binding) {
    const factory = sessionFactories.get(original(controller)), ownerInvocation = controller.ctx.invocation
    if (!factory || !owner(ownerInvocation) || signal?.aborted !== false) return operation()
    let snapshot
    try { snapshot = structuredClone(request) }
    catch { return operation() }
    const call = { lazy: true, factory, controller, commands: original(controller.commands), request,
      snapshot, ownerInvocation, signal, cancelled: false, ticket: null, release() {} }
    let flights = coldFlights.get(controllerKey)
    if (!flights) { flights = new Map(); coldFlights.set(controllerKey, flights) }
    const work = invocation.run(call, async () => {
      try { return await operation() }
      finally {
        call.binding?.calls.delete(call)
        call.request = call.snapshot = call.ownerInvocation = null
        if (!call.ticket || call.ticket.settled || call.ticket.cancelled || !call.ticket.tracked) call.release()
      }
    })
    const settled = work.finally(() => {
      if (flights.get(flightKey) === settled) flights.delete(flightKey)
      if (!flights.size && coldFlights.get(controllerKey) === flights) coldFlights.delete(controllerKey)
    })
    flights.set(flightKey, settled)
    return settled
  }
  if (binding.disposed || request?.sessionId !== binding.agent.id) return operation()
  const ownerInvocation = controller.ctx.invocation
  if (!owner(ownerInvocation) || original(controller.commands) !== binding.commands) {
    binding.report('controller_owner_unverified')
    return operation()
  }
  // Keep one owner command admission in flight for one request identity. The
  // SDK's durable receipt index remains authoritative after the call ends.
  const flight = binding.flights.get(request.requestId)
  if (flight) return flight
  let snapshot
  try { snapshot = structuredClone(request) }
  catch { binding.report('controller_request_unverified'); return operation() }
  const call = { binding, controller, commands: binding.commands, request, snapshot, ownerInvocation, signal,
    cancelled: signal?.aborted !== false, ticket: null }
  let listening = false
  call.release = () => {
    if (listening) { signal.removeEventListener('abort', call.cancel); listening = false }
  }
  call.cancel = () => {
    call.cancelled = true
    const ticket = call.ticket
    if (ticket && !ticket.cancelled && !ticket.settled && ticket.tracked) {
      ticket.cancelled = true
      ticket.abort.abort()
      try { binding.intake.cancel(ticket.messageId) } catch {}
    }
    call.release()
  }
  if (typeof signal?.addEventListener === 'function') {
    signal.addEventListener('abort', call.cancel, { once: true })
    listening = true
  }
  binding.calls.add(call)
  const requestId = request.requestId
  const work = invocation.run(call, async () => {
    try {
      const result = await operation()
      const previous = binding.acceptances.get(requestId)
      if (!call.ticket && previous?.prepared && previous.acceptance !== 'durable' && result?.accepted === true) {
        await completePrompt(previous, binding.agent)
      }
      return result
    }
    finally {
      binding.calls.delete(call)
      call.request = call.snapshot = call.ownerInvocation = null
      if (!call.ticket || call.ticket.settled || call.ticket.cancelled || !call.ticket.tracked) call.release()
    }
  })
  const settled = work.finally(() => {
    if (binding.flights.get(requestId) === settled) binding.flights.delete(requestId)
  })
  binding.flights.set(requestId, settled)
  return settled
}

export function admitPrompt(commands, request, source, agent, message) {
  const call = invocation.getStore(), binding = call?.binding
  if (!binding || binding.disposed || bindings.get(original(call.controller))?.get(binding.sessionId) !== binding || call.commands !== original(commands) ||
      original(call.controller.commands) !== original(commands) || original(agent) !== original(binding.agent)) return null
  const failed = () => {
    if (call.ticket) {
      if (binding.prepareOriginal !== null) {
        if (call.ticket.acceptance !== 'review') binding.acceptanceReview++
        call.ticket.acceptance = 'review'
        binding.acceptances.set(call.ticket.requestId, call.ticket)
      }
      binding.tickets.delete(call.ticket.messageId)
      call.ticket.cancelled = true
      call.ticket.abort.abort()
      call.ticket.release()
    }
    binding.report('controller_memory_admission_failed')
    return null
  }
  const valid = () => !binding.disposed && bindings.get(original(call.controller))?.get(binding.sessionId) === binding &&
    binding.scopeMatches() &&
    !call.cancelled && !call.signal.aborted && owner(call.ownerInvocation) && owner(call.controller.ctx.invocation) &&
    request === call.request && isDeepStrictEqual(request, call.snapshot) &&
    original(call.controller.commands) === original(commands) && original(agent) === original(binding.agent) &&
    request.sessionId === agent.id && binding.identity('dsh', binding.project, binding.cwd) === binding.scopeStamp &&
    binding.identity('dsh', binding.project, agent.session.header.cwd) === binding.scopeStamp
  try {
    if (!valid() || source?.kind !== 'user' || source.principal !== undefined ||
        source.rpcId !== request.requestId || !isDeepStrictEqual(message?.source, source) || request.sessionId !== agent.id) {
      throw new Error('Unverified actual controller admission')
    }
    const approval = syncResult(() => binding.reviewOriginal(request, message))
    const approvalSnapshot = structuredClone(approval), messageDigest = preparedMessageDigest(message)
    const ticket = { binding, requestId: request.requestId, messageId: message.id, tracked: false,
      cancelled: false, settled: false, abort: new AbortController(), release: call.release, prepared: false, acceptance: 'unprepared',
      admission: { session_id: agent.id, message_id: message.id, request_id: request.requestId,
        owner: true, primary_session: true, scope_identity: binding.scopeStamp } }
    call.ticket = ticket
    binding.tickets.set(message.id, ticket)
    if (approval?.policy?.record === true && approval.policy.withdrawn === false && approval.policy.subagent === false) {
      const admit = () => {
        if (!valid() || !isDeepStrictEqual(approval, approvalSnapshot) || preparedMessageDigest(message) !== messageDigest ||
            syncResult(() => binding.authorized(ticket.admission)) !== true) throw new Error('Prepared input changed')
        // Another accepted command can race only across a real async callback.
        if (commands.hasPromptRequest?.(agent.session, request.requestId) === true) {
          ticket.acceptance = 'review'
          ticket.settled = true
          ticket.release()
          return ticket
        }
        binding.intake.admit(request, message, approval)
        ticket.tracked = true
        return ticket
      }
      if (binding.prepareOriginal !== null) {
        if (syncResult(() => binding.authorized(ticket.admission)) !== true) throw new Error('Preparation permission unavailable')
        return Promise.resolve(binding.prepareOriginal(request, message, approval)).then(receipt => {
          if (receipt?.prepared !== true || receipt.session_id !== agent.id || receipt.message_id !== message.id ||
              receipt.request_id !== request.requestId || receipt.source_version !== approvalSnapshot.provenance.version) {
            throw new Error('Original preparation unconfirmed')
          }
          ticket.prepared = true
          ticket.acceptance = 'prepared'
          binding.prepared++
          binding.acceptances.set(request.requestId, ticket)
          return admit()
        }).catch(failed)
      }
      return admit()
    } else {
      return Promise.resolve(binding.applyExcludedOriginal(request, message, approval)).then(() => {
        if (call.cancelled || binding.disposed || call.signal.aborted) throw new Error('Memory admission cancelled')
        binding.intake.skip(request, message)
        ticket.settled = true
        ticket.release()
        return ticket
      }).catch(failed)
    }
    return ticket
  } catch { return failed() }
}

export function rejectPrompt(ticket) {
  if (!ticket || ticket.cancelled || ticket.settled) return
  ticket.cancelled = true
  ticket.abort.abort()
  if (ticket.tracked) { try { ticket.binding.intake.cancel(ticket.messageId) } catch {} }
  ticket.release()
  ticket.binding.report('controller_dispatch_rejected')
}

// Called by the staged command only after actual dispatch and receipt commit.
// An unsuccessful durable barrier cannot undo the SDK's accepted input.
export function completePrompt(ticket, agent) {
  if (!ticket?.prepared) return undefined
  const binding = ticket.binding
  return (async () => {
    try {
      const current = () => !binding.disposed && original(agent) === original(binding.agent) && !ticket.cancelled &&
        bindings.get(binding.key)?.get(binding.sessionId) === binding && binding.scopeMatches() &&
        original(binding.controller.commands) === binding.commands &&
        binding.identity('dsh', binding.project, binding.cwd) === binding.scopeStamp &&
        binding.identity('dsh', binding.project, agent.session.header.cwd) === binding.scopeStamp &&
        syncResult(() => binding.authorized(ticket.admission)) === true
      if (!current()) throw new Error()
      await binding.flushSession()
      if (!current()) throw new Error()
      if (ticket.acceptance !== 'durable') binding.durableAccepted++
      ticket.acceptance = 'durable'
    } catch {
      ticket.acceptance = 'review'
      binding.acceptanceReview++
      binding.report('controller_acceptance_unconfirmed')
    }
  })()
}
