// Trusted DSH host composition. Importing this file installs no plugin or grant.
import { isDeepStrictEqual } from 'node:util'
import { bindDshControllerIntake } from './dsh_controller.mjs'
import { foldPreparedMessage, preparedMessageDigest } from './dsh_recovery.mjs'

const required = value => {
  if (typeof value !== 'string' || !value.trim() || value !== value.trim()) throw new TypeError('Invalid host identity')
  return value
}
const synchronous = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') {
    Promise.resolve(value).catch(() => {})
    throw new TypeError('Expected synchronous authorization')
  }
  return value
}
const originalText = content => {
  if (!Array.isArray(content) || !content.length || content.some(part => !part ||
      Object.getPrototypeOf(part) !== Object.prototype || Object.keys(part).sort().join(',') !== 'text,type' ||
      part.type !== 'text' || typeof part.text !== 'string')) throw new TypeError('Expected complete text input')
  const text = content.map(part => part.text).join('\n')
  if (!text.trim()) throw new TypeError('Expected complete text input')
  return text
}

// request is a private, parent-owned transport. The parent independently fixes
// storage scope and rechecks its live grant at every commit and await boundary.
export function createDshLifecycle({ ctx, controller, agent, ownerPrimarySession, project, cwd, scopeStamp,
  identity, request, isAuthorized, reviewOriginal, onMemoryFailure = () => {}, qualifyOriginals = false }) {
  if (!ctx || typeof ctx.on !== 'function' || typeof ctx.sessionPersistence?.open !== 'function' ||
      typeof ctx.sessions?.flush !== 'function' || typeof request !== 'function' ||
      typeof identity !== 'function' || typeof isAuthorized !== 'function' ||
      typeof reviewOriginal !== 'function' || typeof onMemoryFailure !== 'function' ||
      ownerPrimarySession !== true || typeof qualifyOriginals !== 'boolean' || !agent?.session) throw new TypeError('Expected trusted DSH host services')
  required(project); required(cwd); required(scopeStamp)
  const session = agent.session, sessionId = required(session.header?.id)
  const original = value => value?.[Symbol.for('cordis.original')] ?? value
  const persistence = original(ctx.sessionPersistence), sessions = original(ctx.sessions)
  const active = new Set(), descriptors = new Map()
  const qualifications = new Map()
  const reviewedInputs = new Map()
  let qualificationRevision = 0
  let state = 'new', generation = 0, binding, offDispose, offConsumed, startup, recovery, closing
  const counts = { discovered: 0, publicReads: 0, consumed: 0, queued: 0, changed: 0, removed: 0, review: 0, stored: 0 }
  const report = code => { try { synchronous(() => onMemoryFailure(code)) } catch {} }
  function check(admission, signal, epoch = generation) {
    signal?.throwIfAborted()
    if (binding?.status().controllerBound === false) {
      revoke()
      throw new Error('DSH host controller unavailable')
    }
    if (!['starting', 'running'].includes(state) || generation !== epoch || agent.session !== session ||
        agent.id !== sessionId || session.header.id !== sessionId ||
        original(ctx.sessionPersistence) !== persistence || original(ctx.sessions) !== sessions ||
        identity('dsh', project, cwd) !== scopeStamp ||
        identity('dsh', project, session.header.cwd) !== scopeStamp) throw new Error('DSH host scope unavailable')
    if (admission && (admission.owner !== true || admission.primary_session !== true ||
        admission.scope_identity !== scopeStamp || synchronous(() => isAuthorized(admission)) !== true)) {
      throw new Error('DSH host permission unavailable')
    }
  }
  function operation(admission, signal, callback) {
    const abort = new AbortController(), epoch = generation
    const cancel = () => abort.abort()
    signal?.addEventListener('abort', cancel, { once: true })
    if (signal?.aborted) abort.abort()
    const entry = { abort, promise: null }
    active.add(entry)
    const guard = () => check(admission, abort.signal, epoch)
    entry.promise = Promise.resolve().then(async () => { guard(); return callback(guard, abort.signal) })
      .finally(() => { active.delete(entry); signal?.removeEventListener('abort', cancel) })
    return entry.promise
  }
  async function rpc(op, payload, guard, signal) {
    guard()
    const result = await request(op, structuredClone(payload), { signal })
    guard()
    return result
  }
  function descriptor(value) {
    if (!value || !Number.isSafeInteger(value.sequence) || value.sequence < 0 ||
        !/^[0-9a-f]{64}$/.test(value.message_digest)) throw new Error('Invalid preparation descriptor')
    const admission = value.admission
    for (const key of ['session_id', 'message_id', 'request_id']) required(admission?.[key])
    required(value.source_version); required(value.turn_id)
    if (value.turn_id !== JSON.stringify([admission.session_id, admission.message_id]) ||
        admission.owner !== true || admission.primary_session !== true || admission.scope_identity !== scopeStamp) {
      throw new Error('Invalid preparation descriptor')
    }
    return structuredClone(value)
  }
  function sourceFor(input, message, approval) {
    if (input.sessionId !== sessionId || message?.id === undefined || message.role !== 'user' ||
        message.source?.kind !== 'user' || message.source.principal !== undefined ||
        message.source.rpcId !== input.requestId || !isDeepStrictEqual(input.content, message.content)) {
      throw new Error('Unmatched owner input')
    }
    required(message.id); required(input.requestId)
    const policy = approval?.policy, provenance = approval?.provenance
    if (!policy || !provenance || typeof provenance.context !== 'string' ||
        !Array.isArray(provenance.sources) || provenance.sources.some(value => typeof value !== 'string' || !value) ||
        !Array.isArray(policy.sensitive) || policy.sensitive.some(value => typeof value !== 'string' || !value)) {
      throw new Error('Invalid reviewed original')
    }
    for (const flag of ['record', 'withdrawn', 'subagent', 'temporary', 'project_only', 'quoted', 'chunked']) {
      if (typeof policy[flag] !== 'boolean') throw new Error('Invalid reviewed original')
    }
    if (approval.topic !== null && (!approval.topic || Object.keys(approval.topic).sort().join(',') !== 'key,value')) {
      throw new Error('Invalid reviewed topic')
    }
    if (approval.topic !== null) { required(approval.topic.key); required(approval.topic.value) }
    const admission = { session_id: sessionId, message_id: message.id, request_id: input.requestId,
      owner: true, primary_session: true, scope_identity: scopeStamp }
    const source = { source_client: 'dsh', session_client: 'dsh', project,
      turn_id: JSON.stringify([sessionId, message.id]), role: 'user', text: originalText(input.content),
      key: approval.topic?.key ?? '', context: provenance.context, version: required(provenance.version),
      origin: 'user_turn', sources: [...provenance.sources], sensitive: [...policy.sensitive] }
    for (const flag of ['record', 'withdrawn', 'subagent', 'temporary', 'project_only', 'quoted', 'chunked']) source[flag] = policy[flag]
    return { source, admission }
  }
  async function inspect(item, guard, signal, qualifyOnly = false) {
    guard()
    let stage = 'open'
    let handle
    let log
    try {
      handle = await ctx.sessionPersistence.open(item.admission.session_id, 'read')
      guard()
      stage = 'read'
      const read = await handle.read()
      guard()
      stage = 'clone'
      log = structuredClone({ header: handle.header, inheritedEventCount: handle.inheritedEventCount, events: read.events })
      stage = 'scope'
      if (identity('dsh', project, log.header?.cwd) !== scopeStamp) throw new Error('Persisted session scope changed')
    } catch (error) {
      report('original_log_' + stage + '_unconfirmed')
      throw error
    } finally { if (handle) await handle.close() }
    guard()
    const folded = foldPreparedMessage(log, { ...item.admission, source_version: item.source_version,
      message_digest: item.message_digest })
    counts.publicReads++
    counts[folded.state]++
    if (folded.state !== 'consumed') return { stored: false, status: folded.state, turn_id: item.turn_id }
    const observation = { ...item, state: folded.state, text: originalText(folded.message.content),
      durable: true, session_id: log.header.id, publicRead: true, observed_sequence: folded.sequence,
      eventCount: log.events.length, inheritedEventCount: log.inheritedEventCount }
    const result = await rpc(qualifyOnly ? 'qualify' : 'observe', observation, guard, signal)
    if (qualifyOnly) {
      if (result?.qualified !== true || result.turn_id !== item.turn_id ||
          result.source_version !== item.source_version) throw new Error('Local original review unconfirmed')
      return result
    }
    if (result?.stored !== true || result.turn_id !== item.turn_id || result.source_version !== item.source_version) {
      return { stored: false, status: ['review', 'blocked', 'busy', 'conflict', 'excluded'].includes(result?.status)
        ? result.status : 'review', turn_id: item.turn_id, source_version: item.source_version }
    }
    counts.stored++
    return result
  }
  function qualify(item, signal) {
    let phase = 'permission'
    const work = operation(item.admission, signal, async (guard, currentSignal) => {
      // Only persisted consumption can release a local user correction.
      phase = 'flush'
      const flushed = await ctx.sessions.flush(session)
      guard()
      if (flushed !== true) throw new Error('Consumption persistence unavailable')
      phase = 'inspect'
      const result = await inspect(item, guard, currentSignal, true)
      if (result.qualified !== true) throw new Error('Consumed original review unavailable')
      return result
    })
    qualifications.set(item.turn_id, work)
    qualificationRevision++
    void work.catch(() => report('local_review_' + phase + '_unconfirmed'))
    return work
  }
  async function beforeRead({ signal } = {}) {
    check(null, signal)
    if (!qualifyOriginals) return
    const epoch = generation
    // Registered synchronously at the actual user/message event. Remote
    // extraction and document delivery are outside this local review barrier.
    let abort
    try {
      const cancelled = new Promise((_, reject) => {
        abort = () => reject(new Error('Memory read cancelled'))
        signal?.addEventListener('abort', abort, { once: true })
        if (signal?.aborted) abort()
      })
      let observed
      do {
        observed = qualificationRevision
        await Promise.race([Promise.all([...qualifications.values()]), cancelled])
        check(null, signal, epoch)
      } while (observed !== qualificationRevision)
      check(null, signal, epoch)
    } finally { signal?.removeEventListener('abort', abort) }
  }
  function recover({ signal: requestedSignal } = {}) {
    // One caller owns a recovery operation and its cancellation signal. A
    // concurrent caller cannot attach to or cancel that caller's requests.
    if (recovery) return Promise.reject(new Error('DSH host recovery busy'))
    recovery = operation(null, requestedSignal, async (guard, signal) => {
      const discovered = await rpc('pending', {}, guard, signal)
      if (discovered?.status !== 'ok' || !Array.isArray(discovered.items)) throw new Error('Preparation discovery unconfirmed')
      const items = discovered.items.map(descriptor), seen = new Set()
      for (const item of items) {
        if (seen.has(item.turn_id)) throw new Error('Duplicate preparation descriptor')
        seen.add(item.turn_id)
      }
      counts.discovered += items.length
      const outcomes = []
      for (const item of items) {
        guard()
        // A past owner admission contains no restorable authorization.
        let permitted = false
        try { check(item.admission, signal); permitted = true } catch {}
        if (!permitted) { outcomes.push({ turn_id: item.turn_id, stored: false, status: 'unauthorized' }); continue }
        try {
          if (qualifyOriginals) {
            // Historical queued, edited and removed inputs have no local
            // fact effect. Let the same complete log fold decide first.
            const localWork = operation(item.admission, signal, (live, childSignal) => inspect(item, live, childSignal, true))
            qualifications.set(item.turn_id, localWork)
            qualificationRevision++
            void localWork.catch(() => {})
            const local = await localWork
            if (local.qualified !== true) { outcomes.push(local); continue }
          }
          outcomes.push(await operation(item.admission, signal, (live, childSignal) => inspect(item, live, childSignal)))
        } catch {
          // A single uncertain handoff or unreadable historical log remains
          // review. Scope, shutdown and caller cancellation stop this run.
          guard()
          let authorized = false
          try { check(item.admission, signal); authorized = true } catch {}
          outcomes.push({ stored: false, status: authorized ? 'review' : 'unauthorized', turn_id: item.turn_id })
          report('lifecycle_recovery_unconfirmed')
        }
      }
      guard()
      return outcomes
    }).finally(() => { recovery = undefined })
    return recovery
  }
  function revoke() {
    if (['revoked', 'closed'].includes(state)) return
    state = 'revoked'; generation++
    binding?.dispose()
    for (const entry of active) entry.abort.abort()
    descriptors.clear()
    reviewedInputs.clear()
    try { offDispose?.() } catch { report('lifecycle_listener_cleanup_failed') }
    try { offConsumed?.() } catch { report('lifecycle_listener_cleanup_failed') }
    offDispose = undefined
    offConsumed = undefined
  }
  function start() {
    if (startup) return startup
    if (state !== 'new') return Promise.reject(new Error('DSH host lifecycle unavailable'))
    state = 'starting'
    startup = Promise.resolve().then(async () => {
      check()
      binding = bindDshControllerIntake({ controller, ctx, agent, ownerPrimarySession, project, cwd, scopeStamp, identity,
        isAuthorized(admission) { try { check(admission); return true } catch { return false } },
        reviewOriginal(input, message) {
          check()
          // This records only that the authenticated owner input must finish
          // its local review. A failed preparation can still be consumed by
          // the SDK, so it must not silently bypass the next read barrier.
          reviewedInputs.set(JSON.stringify([sessionId, message.id]), 'pending')
          return synchronous(() => reviewOriginal(input, message))
        },
        prepareOriginal(input, message, approval) {
          const payload = sourceFor(input, message, approval)
          return operation(payload.admission, null, async (guard, signal) => {
            const message_digest = preparedMessageDigest(message)
            const result = await rpc('prepare', { ...payload, message_digest }, guard, signal)
            if (!['prepared', 'duplicate'].includes(result?.status) || result.turn_id !== payload.source.turn_id ||
                result.source_version !== payload.source.version) throw new Error('Original preparation unconfirmed')
            const item = descriptor({ sequence: result.sequence, turn_id: payload.source.turn_id,
              source_version: payload.source.version, admission: payload.admission, message_digest })
            descriptors.set(item.turn_id, item)
            return { prepared: true, session_id: sessionId, message_id: message.id,
              request_id: input.requestId, source_version: payload.source.version }
          })
        },
        storeOriginal(payload, { signal }) {
          return operation(payload.admission, signal, async (guard, childSignal) => {
            const item = descriptors.get(payload.source.turn_id)
            if (!item || item.source_version !== payload.source.version || !isDeepStrictEqual(item.admission, payload.admission)) {
              throw new Error('Original preparation unavailable')
            }
            if (qualifyOriginals) {
              const local = qualifications.get(item.turn_id)
              if (!local) throw new Error('Consumed original review unavailable')
              await local
              guard()
            }
            return inspect(item, guard, childSignal)
          })
        },
        applyExcludedOriginal(input, message, approval) {
          const payload = sourceFor(input, message, approval)
          // Privacy restrictions may need persistence even after record permission is withdrawn.
          return operation(null, null, async (guard, signal) => {
            const result = await rpc('excluded', payload, guard, signal)
            if (result?.excluded !== true) throw new Error('Original exclusion unconfirmed')
            reviewedInputs.set(payload.source.turn_id, 'excluded')
          })
        },
        onMemoryFailure: report,
        onDisposed: revoke,
      })
      if (qualifyOriginals) {
        offConsumed = ctx.on('session/event', (eventSession, event) => {
          if (eventSession !== session || event?.type !== 'user/message') return
          const turnId = JSON.stringify([sessionId, event.data?.id])
          const item = descriptors.get(turnId)
          if (!item && (!reviewedInputs.has(turnId) || reviewedInputs.get(turnId) === 'excluded')) return
          try {
            if (!item) throw new Error('Consumed input preparation unavailable')
            check(item.admission)
            if (preparedMessageDigest(event.data) !== item.message_digest) throw new Error('Consumed input changed')
            qualify(item, binding.consumptionSignal(item.admission))
          } catch {
            report('local_review_registration_unconfirmed')
            const failed = Promise.reject(new Error('Consumed original review unavailable'))
            qualifications.set(turnId, failed)
            qualificationRevision++
            void failed.catch(() => {})
          }
        })
        if (typeof offConsumed !== 'function') throw new TypeError('Expected removable consumption listener')
      }
      offDispose = ctx.on('agent/disposed', event => {
        if (original(event?.agent ?? event) === original(agent)) revoke()
      })
      if (typeof offDispose !== 'function') throw new TypeError('Expected removable host lifecycle listener')
      const outcomes = await recover()
      check()
      state = 'running'
      return outcomes
    }).catch(error => { revoke(); throw error })
    return startup
  }
  // Cancelling this wait does not cancel work submitted by other callers.
  async function flush({ signal } = {}) {
    check(null, signal)
    await binding.flush()
    while (active.size) await Promise.all([...active].map(entry => entry.promise))
    check(null, signal)
    return status()
  }
  function shutdown() {
    if (closing) return closing
    revoke()
    closing = (async () => {
      if (startup) await Promise.allSettled([startup])
      while (active.size) await Promise.allSettled([...active].map(entry => entry.promise))
      // Disposing the binding cancels its queued work. It does not assert a rollback.
      if (binding) await Promise.allSettled([binding.flush()])
      state = 'closed'
      return status()
    })()
    return closing
  }
  function status() { return Object.freeze({ state, generation, pending: active.size, ...counts,
    intake: binding?.status() ?? null }) }
  return Object.freeze({ start, recover, flush, beforeRead, revoke, shutdown, status,
    acceptance: requestId => binding?.acceptance(requestId) ?? Object.freeze({ state: 'unknown' }) })
}
