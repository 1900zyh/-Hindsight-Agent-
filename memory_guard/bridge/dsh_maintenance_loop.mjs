// Explicit trusted-host scheduling around the existing authorized RPC step.
export function createDshMaintenanceLoop({ step, call, signal, intervalMs = 1000, onFailure = () => {} }) {
  if (typeof step !== 'function' || typeof onFailure !== 'function' || !call || typeof call !== 'object' ||
      signal?.aborted !== false || typeof signal.addEventListener !== 'function' ||
      !Number.isSafeInteger(intervalMs) || intervalMs < 10 || intervalMs > 60000)
    throw new TypeError('Expected an explicit current maintenance scheduler')
  const controller = new AbortController()
  const combined = AbortSignal.any([signal, controller.signal])
  let running = false, closed = false, notified = false, waiting, done, lastStatus = null, steps = 0
  function wake() { waiting?.() }
  combined.addEventListener('abort', wake, { once:true })
  function wait() {
    if (notified || combined.aborted) { notified = false; return Promise.resolve() }
    return new Promise(resolve => {
      let timer
      const finish = () => { clearTimeout(timer); waiting = undefined; notified = false; resolve() }
      waiting = finish
      timer = setTimeout(finish, intervalMs)
      if (combined.aborted || notified) finish()
    })
  }
  function start() {
    if (running || closed || combined.aborted) throw new Error('Maintenance scheduler is unavailable')
    running = true
    done = (async () => {
      try {
        while (!combined.aborted) {
          notified = false
          const result = await step({ call, signal:combined })
          if (combined.aborted) break
          if (!result || typeof result.status !== 'string') throw new Error('Maintenance step receipt unavailable')
          lastStatus = result.status; steps++
          if (['unauthorized','PermissionError'].includes(lastStatus)) throw new Error('Maintenance permission lost')
          if (!['verified','semantic_verified'].includes(lastStatus)) await wait()
        }
      } catch (error) {
        if (!combined.aborted) { try { onFailure('maintenance_scheduler_stopped') } catch {} }
      } finally { running = false; closed = true; waiting?.() }
    })()
    return done
  }
  function notify() {
    if (closed || !running || combined.aborted) return false
    notified = true; wake(); return true
  }
  async function close() {
    closed = true; controller.abort(); wake(); await done
    combined.removeEventListener('abort', wake)
  }
  return Object.freeze({ start, notify, close,
    status:() => Object.freeze({ running, closed, steps, lastStatus }) })
}
