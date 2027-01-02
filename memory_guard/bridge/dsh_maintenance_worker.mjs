// A startup-owned maintenance process with request-scoped parent authority.
import { createProjectWorker } from './project_worker.mjs'
import { createDshMaintenanceLoop } from './dsh_maintenance_loop.mjs'

const sameKeys = (value, keys) => value && typeof value === 'object' && !Array.isArray(value) &&
  Object.keys(value).sort().join(',') === keys.sort().join(',')
const original = value => value?.[Symbol.for('cordis.original')] ?? value
const syncTrue = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') { Promise.resolve(value).catch(() => {}); return false }
  return value === true
}

export function createDshMaintenanceWorker({ worker: options, binding, agent, session, isCurrent, isAuthorized, onFailure }) {
  if (!options || typeof isCurrent !== 'function' || typeof isAuthorized !== 'function' ||
      !agent || agent.session !== session || !session) throw new TypeError('Expected fixed maintenance host binding')
  let closed = false, closing, started, channelSequence = 0, scheduler
  const active = new Map()
  const localCurrent = row => !closed && active.get(row.channel) === row && row.signal.aborted === false &&
    agent.session === session && original(row.call.agent) === original(agent) && row.call.agent.session === session
  const current = row => localCurrent(row) && syncTrue(isCurrent) && localCurrent(row)
  const authorized = row => {
    try {
      return current(row) && syncTrue(() => isAuthorized(Object.freeze({ agent, session, call: row.call }))) && current(row)
    } catch { return false }
  }
  const worker = createProjectWorker({ ...options, binding, onFailure,
    authorizeRequest({ operation, payload, channel }) {
      const row = active.get(channel)
      return operation === 'maintenance' && sameKeys(payload, ['operation','input']) && payload.operation === 'step' &&
        sameKeys(payload.input, []) && Boolean(row && authorized(row))
    } })
  const check = row => { if (!authorized(row)) throw new Error('Current maintenance permission unavailable') }
  function validate(options) {
    if (!sameKeys(options, ['call','signal']) || !options.call || typeof options.call !== 'object' ||
        options.signal?.aborted !== false || typeof options.signal.addEventListener !== 'function')
      throw new TypeError('Expected current host call and abort signal')
  }
  async function step(options) {
    validate(options)
    const channel = ++channelSequence
    if (!Number.isSafeInteger(channel)) throw new Error('Maintenance channels exhausted')
    const row = Object.freeze({ channel, call: options.call, signal: options.signal })
    active.set(channel, row)
    try {
      check(row)
      if (!started) { started = worker.start(); void started.catch(() => {}) }
      await started
      check(row)
      worker.openChannel(channel)
      const result = await worker.request('maintenance', { operation:'step', input:{} }, { channel, signal:row.signal })
      check(row)
      return result
    } finally {
      active.delete(channel)
      worker.closeChannel(channel)
    }
  }
  function startLoop(options) {
    validate(options)
    if (closed || scheduler) throw new Error('Maintenance scheduler is already owned')
    // Validate current authorization without spawning or retaining a grant.
    const probe = Object.freeze({ channel:++channelSequence, call:options.call, signal:options.signal })
    if (!Number.isSafeInteger(probe.channel)) throw new Error('Maintenance channels exhausted')
    active.set(probe.channel, probe)
    try { check(probe) } finally { active.delete(probe.channel) }
    scheduler = createDshMaintenanceLoop({ step, call:options.call, signal:options.signal, onFailure })
    const done = scheduler.start()
    void done.then(() => close()).catch(() => { try { onFailure('maintenance_worker_cleanup_unconfirmed') } catch {} })
    return Object.freeze({ notify:scheduler.notify, close, status:scheduler.status })
  }
  function close() {
    if (closing) return closing
    closed = true
    for (const channel of active.keys()) worker.closeChannel(channel)
    active.clear()
    closing = Promise.all([scheduler?.close(),worker.close()]).then(() => undefined)
    return closing
  }
  return Object.freeze({ step, startLoop, close, status:() => Object.freeze({ closed, active:active.size, ...worker.status(),
    ...(scheduler ? { scheduler:scheduler.status() } : {}) }) })
}
