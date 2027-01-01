// Explicit host binding for the version-pinned staged public DSH controller.
// No prototype or agent methods are replaced, and imports alone install nothing.
import { AsyncLocalStorage } from 'node:async_hooks'
import { isDeepStrictEqual } from 'node:util'
import { bindDshOwnerIntake } from './dsh_owner_intake.mjs'

const staged = new WeakSet(), bindings = new WeakMap(), invocation = new AsyncLocalStorage()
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
      bindings.get(key)?.dispose()
      staged.delete(key)
    }, 'memory-controller-lifetime')
  }
}

export function bindDshControllerIntake({ controller, ctx, agent, ownerPrimarySession, project, cwd, scopeStamp,
  identity, isAuthorized, storeOriginal, reviewOriginal, applyExcludedOriginal, onMemoryFailure = () => {} }) {
  const key = original(controller)
  if (!staged.has(key) || !controller?.commands || !controller.ctx || bindings.has(key) ||
      typeof reviewOriginal !== 'function' || typeof applyExcludedOriginal !== 'function' ||
      typeof onMemoryFailure !== 'function' || typeof isAuthorized !== 'function' || typeof storeOriginal !== 'function') {
    throw new TypeError('Expected an unbound staged public controller and trusted host callbacks')
  }
  const binding = { controller, key, commands: original(controller.commands), agent, disposed: false,
    calls: new Set(), tickets: new Map(), flights: new Map(), nonOwnerFiltered: 0 }
  binding.report = code => {
    try { syncResult(() => onMemoryFailure(code)) } catch {}
  }
  const currentTicket = admission => {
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
      return !binding.disposed && original(controller.commands) === binding.commands &&
        currentTicket(admission) !== null && syncResult(() => isAuthorized(admission)) === true
    },
    async storeOriginal(payload, options) {
      const ticket = currentTicket(payload.admission)
      if (!ticket || binding.disposed) throw new Error('Controller memory permission unavailable')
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
    if (bindings.get(key) === binding) bindings.delete(key)
    for (const call of binding.calls) call.cancel()
    for (const ticket of binding.tickets.values()) { ticket.cancelled = true; ticket.release() }
    binding.calls.clear()
    binding.tickets.clear()
    intake.dispose()
    try { offDispose?.() } catch { binding.report('controller_listener_cleanup_failed') }
  }
  binding.dispose = dispose
  try {
    offDispose = ctx.on('agent/disposed', disposedAgent => { if (disposedAgent === agent) dispose() })
    if (typeof offDispose !== 'function') throw new TypeError('Expected a removable lifecycle listener')
    bindings.set(key, binding)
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
      activePrompts: binding.calls.size, nonOwnerFiltered: binding.nonOwnerFiltered }),
    dispose,
  })
}

export function enterPrompt(controller, request, signal, operation) {
  const binding = bindings.get(original(controller))
  if (!binding || binding.disposed || request?.sessionId !== binding.agent.id) return operation()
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
    try { return await operation() }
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
  if (!binding || binding.disposed || bindings.get(original(call.controller)) !== binding || call.commands !== original(commands) ||
      original(call.controller.commands) !== original(commands) || original(agent) !== original(binding.agent)) return null
  const failed = () => {
    if (call.ticket) {
      binding.tickets.delete(call.ticket.messageId)
      call.ticket.cancelled = true
      call.ticket.release()
    }
    binding.report('controller_memory_admission_failed')
    return null
  }
  try {
    if (call.cancelled || call.signal.aborted || !owner(call.ownerInvocation) || request !== call.request ||
        !isDeepStrictEqual(request, call.snapshot) || source?.kind !== 'user' || source.principal !== undefined ||
        source.rpcId !== request.requestId || !isDeepStrictEqual(message?.source, source) || request.sessionId !== agent.id) {
      throw new Error('Unverified actual controller admission')
    }
    const approval = syncResult(() => binding.reviewOriginal(request, message))
    const ticket = { binding, requestId: request.requestId, messageId: message.id, tracked: false,
      cancelled: false, settled: false, release: call.release }
    call.ticket = ticket
    binding.tickets.set(message.id, ticket)
    if (approval?.policy?.record === true && approval.policy.withdrawn === false && approval.policy.subagent === false) {
      binding.intake.admit(request, message, approval)
      ticket.tracked = true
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
  if (ticket.tracked) { try { ticket.binding.intake.cancel(ticket.messageId) } catch {} }
  ticket.release()
  ticket.binding.report('controller_dispatch_rejected')
}
