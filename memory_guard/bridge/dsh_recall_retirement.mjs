// A residual guard belongs to the existing controller Context. It survives
// only until stale recall retirement is durable or that agent is disposed.
import { retireDshRecalls } from './adapters.mjs'
const original = value => value?.[Symbol.for('cordis.original')] ?? value

export function registerDshRecallRetirementGuard({ ctx, agent, flushSession, timeoutMs = 4000, onFailure = () => {} }) {
  const session = agent?.session, header = session?.header, id = agent?.id, cwd = header?.cwd
  if (!ctx || typeof ctx.on !== 'function' || typeof ctx.effect !== 'function' || !session || !header ||
      typeof id !== 'string' || !id || header.id !== id || typeof cwd !== 'string' || !cwd ||
      typeof flushSession !== 'function' || typeof onFailure !== 'function' ||
      !Number.isSafeInteger(timeoutMs) || timeoutMs <= 0) throw new TypeError('Expected an existing retirement binding')
  const off = [], active = new Set()
  let closed = false, retired = false, flight, attempts = 0
  const same = () => agent.session === session && session.header === header && agent.id === id && header.id === id && header.cwd === cwd
  const report = () => { try {
    const result = onFailure('plugin_recall_retirement_unconfirmed')
    if (result && typeof result.then === 'function') Promise.resolve(result).catch(() => {})
  } catch {} }
  function close() {
    if (closed) return
    closed = true
    for (const abort of active) abort.abort()
    for (const stop of off.splice(0).reverse()) { try { stop() } catch {} }
  }
  function check(signal) {
    signal.throwIfAborted()
    if (closed || !same()) throw new Error('Retirement binding unavailable')
  }
  function attempt({ signal } = {}) {
    if (retired) return Promise.resolve(true)
    if (closed || signal?.aborted) return Promise.resolve(false)
    if (flight) return flight
    const abort = new AbortController(), cancel = () => abort.abort()
    signal?.addEventListener('abort', cancel, { once:true })
    active.add(abort); attempts++
    let timer
    const task = Promise.resolve().then(async () => {
      check(abort.signal)
      if (!await retireDshRecalls(agent, { signal: abort.signal })) throw new Error('Recall retirement unavailable')
      check(abort.signal)
      if (await flushSession(session, { signal: abort.signal }) !== true) throw new Error('Recall retirement persistence unavailable')
      check(abort.signal)
      if (session.deriveMessages?.().some(value => value?.source?.kind === 'plugin:hindsight' && value.source.form === 'recall')) {
        throw new Error('Recall retirement changed')
      }
      retired = true
      close()
      return true
    })
    const bounded = Promise.race([task, new Promise(resolve => { timer = setTimeout(() => { abort.abort(); resolve(false) }, timeoutMs) })])
      .catch(() => false).then(ok => { if (!ok && !retired) report(); return ok })
      .finally(() => { clearTimeout(timer); abort.abort(); active.delete(abort); signal?.removeEventListener('abort', cancel); if (flight === bounded) flight = undefined })
    flight = bounded
    return bounded
  }
  async function attemptMaintenance({ signal } = {}) {
    if (retired) return true
    if (closed || signal?.aborted || !same() || typeof agent.runMaintenance !== 'function') return false
    const abort = new AbortController(), cancel = () => abort.abort()
    signal?.addEventListener('abort', cancel, { once:true })
    active.add(abort)
    let timer
    try {
      const ok = await Promise.race([Promise.resolve().then(() => agent.runMaintenance(async maintenanceSignal => {
        check(abort.signal)
        const signal = maintenanceSignal ? AbortSignal.any([abort.signal, maintenanceSignal]) : abort.signal
        signal.throwIfAborted()
        return attempt({ signal })
      })), new Promise(resolve => { timer = setTimeout(() => { abort.abort(); resolve(false) }, timeoutMs) })]) === true
      if (!ok) report()
      return ok
    } catch { report(); return false }
    finally { clearTimeout(timer); abort.abort(); active.delete(abort); signal?.removeEventListener('abort', cancel) }
  }
  try {
    for (const [event, callback] of [
      ['agent/pre-step', async (step, next) => {
        if (closed || original(step?.agent) !== original(agent)) return next()
        if (step?.agent?.session !== session || !same() || step.signal?.aborted || !await attempt({ signal:step.signal })) return { kind:'reject' }
        return next()
      }],
      ['agent/disposed', event => { if (original(event?.agent ?? event) === original(agent)) close() }],
    ]) {
      const stop = ctx.on(event, callback, event === 'agent/pre-step' ? { prepend:true } : undefined)
      if (typeof stop !== 'function') throw new TypeError('Expected removable retirement listeners')
      off.push(stop)
    }
    const stopLifetime = ctx.effect(() => close, 'memory-guard-residual-recall-retirement')
    if (typeof stopLifetime === 'function') off.push(stopLifetime)
  } catch (error) { close(); throw error }
  return Object.freeze({ attempt, attemptMaintenance, close,
    status: () => Object.freeze({ closed, retired, attempts, pending:active.size }),
  })
}
