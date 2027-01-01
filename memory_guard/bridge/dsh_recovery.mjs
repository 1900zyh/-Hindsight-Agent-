// Read-only identity verification for one prepared input in a complete SDK log.
// The caller independently obtains the log and grants current recovery access.
import { createHash } from 'node:crypto'

const canonical = value => Array.isArray(value) ? value.map(canonical) : value && typeof value === 'object'
  ? Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])])) : value
const nonempty = value => typeof value === 'string' && value.length > 0 && value === value.trim()

export function preparedMessageDigest(message) {
  if (!message || !nonempty(message.id) || typeof message.role !== 'string' ||
      !Array.isArray(message.content) || !message.source || typeof message.source !== 'object') {
    throw new TypeError('Expected a complete SDK message')
  }
  return createHash('sha256').update(JSON.stringify(canonical({
    id: message.id, role: message.role, content: message.content, source: message.source,
  }))).digest('hex')
}

export function foldPreparedMessage(log, prepared) {
  const review = () => ({ state: 'review', sequence: null })
  try {
    if (!prepared || !['session_id', 'message_id', 'request_id', 'source_version'].every(key => nonempty(prepared[key])) ||
        !/^[0-9a-f]{64}$/.test(prepared.message_digest) || log?.header?.id !== prepared.session_id ||
        !Array.isArray(log.events) || !Number.isSafeInteger(log.inheritedEventCount) ||
        log.inheritedEventCount < 0 || log.inheritedEventCount > log.events.length) return review()
    const queues = { 'next-turn': [], 'next-step': [] }
    let accepted = false, changed = false, removed = false, inherited = false, last = null, consumed = null
    const inspect = (message, sequence, own) => {
      if (message?.id !== prepared.message_id) return
      if (!own) { inherited = true; return }
      if (message.role !== 'user' || message.source?.kind !== 'user' || message.source.principal !== undefined ||
          message.source.rpcId !== prepared.request_id || preparedMessageDigest(message) !== prepared.message_digest) changed = true
      last = sequence
    }
    for (const [index, event] of log.events.entries()) {
      if (!event || event.seq !== index || typeof event.type !== 'string') return review()
      const own = index >= log.inheritedEventCount
      if (event.type === 'agent/inbox/spliced') {
        const data = event.data, queue = queues[data?.target]
        const count = data?.removedCount ?? 0
        if (!queue || !Number.isSafeInteger(data.start) || data.start < 0 || data.start > queue.length ||
            !Number.isSafeInteger(count) || count < 0 || data.start + count > queue.length ||
            !Array.isArray(data.inserted) || (data.outcome !== undefined && data.outcome !== 'canceled') ||
            data.inserted.some(message => !message || !nonempty(message.id))) return review()
        const old = queue.splice(data.start, count, ...data.inserted)
        for (const message of data.inserted) {
          if (!own) inspect(message, index, false)
          if (own && consumed && message.id === prepared.message_id) return review()
        }
        const ids = new Set()
        for (const message of [...queues['next-turn'], ...queues['next-step']]) {
          if (ids.has(message.id)) return review()
          ids.add(message.id)
        }
        if (own) {
          for (const message of old) {
            inspect(message, index, true)
            if (message.id === prepared.message_id) removed = data.outcome === 'canceled'
          }
          for (const message of data.inserted) {
            inspect(message, index, true)
            if (message.id === prepared.message_id) { accepted = true; removed = false }
          }
        }
      } else if (event.type === 'user/message' && event.data?.id === prepared.message_id) {
        if (!own) { inherited = true; continue }
        if (consumed || removed || [...queues['next-turn'], ...queues['next-step']].some(message => message.id === prepared.message_id)) return review()
        inspect(event.data, index, true)
        consumed = { sequence: index, message: event.data }
      }
    }
    if (inherited) return review()
    if (changed) return { state: 'changed', sequence: last }
    if (!accepted) return review()
    if (consumed) return { state: 'consumed', sequence: consumed.sequence, message: structuredClone(consumed.message) }
    if ([...queues['next-turn'], ...queues['next-step']].some(message => message.id === prepared.message_id)) {
      return { state: 'queued', sequence: last }
    }
    return removed ? { state: 'removed', sequence: last } : review()
  } catch { return review() }
}
