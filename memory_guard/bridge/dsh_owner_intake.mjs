// Explicit integration for one host-authorized primary DSH session. Importing
// this module installs nothing. The host retains its existing prompt handling,
// independently selects policy/topics, and owns original storage and recovery.
import { createHash } from 'node:crypto'
import { isDeepStrictEqual } from 'node:util'

const canonical = value => Array.isArray(value) ? value.map(canonical) : value && typeof value === 'object'
  ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])])) : value
const original = value => value?.[Symbol.for('cordis.original')] ?? value
const digest = message => createHash('sha256').update(JSON.stringify(canonical({
  id: message.id, role: message.role, content: message.content, source: message.source,
}))).digest('hex')
const required = value => {
  if (typeof value !== 'string' || !value.trim() || value !== value.trim()) throw new TypeError()
  return value
}
const strings = values => {
  if (!Array.isArray(values) || values.some(value => typeof value !== 'string' || !value)) throw new TypeError()
  return [...values]
}
const freeze = value => {
  if (value && typeof value === 'object') {
    for (const child of Object.values(value)) freeze(child)
    Object.freeze(value)
  }
  return value
}
function originalText(content) {
  if (!Array.isArray(content) || !content.length || content.some(part =>
    !part || Object.getPrototypeOf(part) !== Object.prototype ||
    Object.keys(part).length !== 2 || part.type !== 'text' || typeof part.text !== 'string')) throw new TypeError()
  const text = content.map(part => part.text).join('\n')
  if (!text.trim()) throw new TypeError()
  return text
}

// isAuthorized(admission) is a synchronous live host-grant lookup. Owner
// invocation is checked separately at admission. Absence of principal in an
// SDK event never proves ownership. The host must attest the primary session.
// storeOriginal(payload, { signal }) must recheck live permission and scope
// at its actual commit, be idempotent by turn_id and return a matching receipt.
// A successful receipt proves storage only. It grants no project fact status.
export function bindDshOwnerIntake({
  ctx, ownerContext, agent, ownerPrimarySession, project, cwd, scopeStamp,
  identity, isAuthorized, storeOriginal,
}) {
  if (!ctx || typeof ctx.on !== 'function' || typeof identity !== 'function' ||
      typeof isAuthorized !== 'function' || typeof storeOriginal !== 'function' ||
      !ownerContext || !agent?.session || ownerPrimarySession !== true) {
    throw new TypeError('Expected a trusted primary owner binding')
  }
  required(project)
  required(cwd)
  required(scopeStamp)
  const session = agent.session
  const sessionId = required(session.header?.id)
  const scopeMatches = () => agent.session === session && session.header?.id === sessionId &&
    agent.id === sessionId && identity('dsh', project, cwd) === scopeStamp &&
    identity('dsh', project, session.header.cwd) === scopeStamp
  let matched = false
  try { matched = scopeMatches() } catch {}
  if (!matched) throw new Error('Unverified scope')
  const entries = new Map(), requests = new Set(), pending = new Set(), failures = []
  const counts = { admitted: 0, skipped: 0, stored: 0, duplicate: 0, filtered: 0, rejected: 0, cancelled: 0 }
  let disposed = false, offEvent, offDispose, writeTail = Promise.resolve()
  const fail = code => {
    counts.rejected++
    failures.push(code)
    return new Error(code)
  }
  function activeScope() {
    if (disposed) throw new Error('Intake binding disposed')
    let matched = false
    try { matched = scopeMatches() } catch {}
    if (!matched) throw new Error('Scope changed')
  }
  function authorized(admission) {
    activeScope()
    const allowed = isAuthorized(admission)
    if (allowed && typeof allowed.then === 'function') Promise.resolve(allowed).catch(() => {})
    if (allowed !== true) throw new Error('Host authorization changed')
  }
  function checkedInput(request, message) {
    activeScope()
    if (ownerContext.invocation?.peer?.principal?.kind !== 'owner' || request?.sessionId !== sessionId) throw new Error()
    const requestId = required(request.requestId), messageId = required(message?.id)
    const text = originalText(request.content)
    if (message.role !== 'user' || message.source?.kind !== 'user' || message.source.principal !== undefined ||
        message.source.rpcId !== requestId || !isDeepStrictEqual(message.content, request.content) ||
        entries.has(messageId) || requests.has(requestId)) throw new Error()
    return { requestId, messageId, text }
  }
  // Call only after the host has applied its no-record or revocation controls.
  // This records an expected event's identity, never a source or permission.
  function skip(request, message) {
    try {
      const { requestId, messageId } = checkedInput(request, message)
      entries.set(messageId, { state: 'skipped', requestId, digest: digest(message) })
      requests.add(requestId)
      counts.skipped++
      return JSON.stringify([sessionId, messageId])
    } catch { throw fail('Skip registration rejected') }
  }
  function admit(request, message, options) {
    try {
      const { policy, provenance, topic } = options
      const { requestId, messageId, text } = checkedInput(request, message)
      if (!policy || !provenance) throw new Error()
      for (const flag of ['record', 'withdrawn', 'subagent', 'temporary', 'project_only', 'quoted', 'chunked']) {
        if (typeof policy[flag] !== 'boolean') throw new TypeError()
      }
      if (!policy.record || policy.withdrawn || policy.subagent) throw new Error()
      const sensitive = strings(policy.sensitive), sources = strings(provenance.sources)
      const version = required(provenance.version)
      if (typeof provenance.context !== 'string') throw new TypeError()
      const turnId = JSON.stringify([sessionId, messageId])
      let candidate = null
      if (topic !== null) {
        if (!topic || Object.keys(topic).sort().join(',') !== 'key,value') throw new TypeError()
        candidate = { project, turn_id: turnId, key: required(topic.key), value: required(topic.value),
          quote: text, context: provenance.context }
      }
      const admission = freeze({ session_id: sessionId, message_id: messageId, request_id: requestId,
        owner: true, primary_session: true, scope_identity: scopeStamp })
      authorized(admission)
      const source = { source_client: 'dsh', session_client: 'dsh', project, turn_id: turnId, role: 'user',
        text, key: topic?.key ?? '', context: provenance.context, version, origin: 'user_turn', sources, sensitive,
        record: policy.record, withdrawn: policy.withdrawn, subagent: policy.subagent,
        temporary: policy.temporary, project_only: policy.project_only, quoted: policy.quoted, chunked: policy.chunked }
      entries.set(messageId, { state: 'admitted', requestId, digest: digest(message), admission,
        abort: new AbortController(), payload: freeze({ source, candidate, admission }) })
      requests.add(requestId)
      counts.admitted++
      return turnId
    } catch { throw fail('Admission rejected') }
  }
  function onEvent(eventSession, event) {
    if (eventSession !== session) return
    if (disposed) { fail('Late event after disposal'); return }
    if (event?.type !== 'user/message') return
    const message = event.data
    if (message?.role !== 'user' || message.source?.kind !== 'user') { counts.filtered++; return }
    let entry
    try {
      activeScope()
      entry = entries.get(required(message.id))
      if (!entry || message.source.rpcId !== entry.requestId || digest(message) !== entry.digest ||
          entry.state === 'cancelled') throw new Error()
      if (entry.state === 'skipped') { counts.filtered++; return }
      authorized(entry.admission)
      if (entry.state !== 'admitted') { counts.duplicate++; return }
      entry.state = 'queued'
      const task = writeTail.then(async () => {
        let payload = entry.payload
        delete entry.payload
        try {
          authorized(entry.admission)
          entry.abort.signal.throwIfAborted()
          entry.state = 'storing'
          const expectedTurn = payload.source.turn_id, expectedVersion = payload.source.version
          const work = storeOriginal(payload, { signal: entry.abort.signal })
          payload = undefined
          const receipt = await work
          authorized(entry.admission)
          entry.abort.signal.throwIfAborted()
          if (receipt?.stored !== true || receipt.turn_id !== expectedTurn ||
              receipt.source_version !== expectedVersion) throw new Error()
          entry.state = 'stored'
          counts.stored++
        } finally { payload = undefined }
      }).catch(() => {
        delete entry.payload
        if (entry.state !== 'cancelled') entry.state = 'failed'
        fail('Host intake failed')
      }).finally(() => { pending.delete(task) })
      writeTail = task
      pending.add(task)
    } catch {
      if (entry && entry.state === 'admitted') {
        delete entry.payload
        entry.state = 'failed'
        entry.abort.abort()
      }
      fail('User event rejected')
    }
  }
  function cancel(messageId) {
    const entry = entries.get(messageId)
    if (!entry || !['admitted', 'queued', 'storing'].includes(entry.state)) throw fail('Cannot cancel consumed admission')
    entry.state = 'cancelled'
    delete entry.payload
    entry.abort.abort()
    counts.cancelled++
  }
  function status() {
    const states = [...entries.values()]
    return freeze({ disposed, pending: pending.size, awaitingEvent: states.filter(entry => entry.state === 'admitted').length,
      retainedPayloads: states.filter(entry => entry.payload !== undefined).length, ...counts, errors: [...failures] })
  }
  async function flush() {
    while (pending.size) await Promise.all([...pending])
    for (const entry of entries.values()) {
      if (entry.state !== 'admitted') continue
      delete entry.payload
      entry.state = 'failed'
      entry.abort.abort()
      fail('Original event missing')
    }
    if (failures.length) throw new AggregateError(failures.map(code => new Error(code)), 'DSH intake did not complete cleanly')
    if (disposed) throw new Error('DSH intake binding disposed')
    return status()
  }
  function dispose() {
    if (disposed) return
    disposed = true
    // A queued Promise can wait forever behind a host callback. Remove its
    // body now, without waiting for that callback to release the queue.
    for (const entry of entries.values()) { delete entry.payload; entry.abort?.abort() }
    entries.clear()
    requests.clear()
    for (const detach of [offEvent, offDispose]) {
      try { detach?.() } catch { fail('Listener cleanup failed') }
    }
  }
  try {
    offEvent = ctx.on('session/event', onEvent)
    offDispose = ctx.on('agent/disposed', event => {
      if (original(event?.agent ?? event) === original(agent)) dispose()
    })
    if (typeof offEvent !== 'function' || typeof offDispose !== 'function') throw new Error('Expected removable SDK subscriptions')
  } catch (error) { dispose(); throw error }
  return Object.freeze({ admit, skip, cancel, flush, status, dispose })
}
