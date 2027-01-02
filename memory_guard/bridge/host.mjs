// Explicitly staged host reads only. No endpoint, key, callback or executable
// is selected by a tool request. Keep scope and revision checks in the gateway.
import * as guard from './adapters.mjs'
import { QueryFailure, readContext } from './gateway.mjs'

let sequence = 0
let bound
let busy = false
let closed = false
let activeRead
class RejectedRead extends Error {}

// DSH runtime registrations use actual SDK agent objects, never tool fields.
const dshSessions = new WeakMap(), dshChannels = new Set()
const original = value => value?.[Symbol.for('cordis.original')] ?? value
let dshSessionMode = false

export function bindDshSession(agent, callback, { isAuthorized, onPairClosed = () => {}, taskProjection } = {}) {
  const key = original(agent), session = agent?.session, header = session?.header
  const id = header?.id, cwd = header?.cwd
  if (closed || process.send || bound || busy || !key || typeof key !== 'object' ||
      !session || typeof id !== 'string' || !id || typeof cwd !== 'string' || !cwd ||
      agent.id !== id || dshSessions.has(key) || typeof callback !== 'function' ||
      typeof isAuthorized !== 'function' || typeof onPairClosed !== 'function' ||
      taskProjection !== undefined && typeof taskProjection !== 'function') throw new QueryFailure()
  dshSessionMode = true
  const channel = { key, agent, session, header, id, cwd, callback, isAuthorized, onPairClosed, taskProjection, busy: false, closed: false, active: null }
  dshSessions.set(key, channel)
  dshChannels.add(channel)
  function stop() {
    if (channel.closed) return
    channel.closed = true
    channel.active?.abort()
    if (dshSessions.get(key) === channel) dshSessions.delete(key)
    dshChannels.delete(channel)
  }
  channel.stop = stop
  return Object.freeze({ close: stop, status: () => Object.freeze({ closed: channel.closed }) })
}

function authorizedDshCall(channel, call, cwd, signal, execution) {
  function identityMatches() {
    return !closed && !channel.closed && call && call.agent === execution.agent &&
      call.turn === execution.turn && call.step === execution.step && original(call.agent) === channel.key &&
      channel.agent.session === channel.session && call.agent.session === channel.session &&
      channel.session.header === channel.header && channel.agent.id === channel.id &&
      channel.header.id === channel.id && channel.header.cwd === channel.cwd && cwd === channel.cwd &&
      call.signal === signal && typeof signal?.aborted === 'boolean' && !signal.aborted &&
      typeof signal.addEventListener === 'function' && typeof signal.removeEventListener === 'function'
  }
  if (!identityMatches()) throw new QueryFailure()
  const grant = channel.isAuthorized({ agent: channel.agent, session: channel.session, call })
  if (grant && typeof grant.then === 'function') Promise.resolve(grant).catch(() => {})
  // A host callback can synchronously replace the execution binding or abort.
  if (grant !== true || !identityMatches()) throw new QueryFailure()
}
async function readDshSession(cwd, mode, query, call, binding) {
  const channel = dshSessions.get(original(call?.agent))
  if (!channel || channel.closed || channel.busy || closed) throw new QueryFailure()
  const signal = call?.signal
  const execution = { agent: call?.agent, turn: call?.turn, step: call?.step }
  authorizedDshCall(channel, call, cwd, signal, execution)
  channel.busy = true
  const pairAbort = new AbortController()
  const pair = Object.freeze({})
  let completed = false
  channel.active = pairAbort
  const cancel = () => pairAbort.abort()
  signal.addEventListener('abort', cancel, { once: true })
  function current() {
    if (pairAbort.signal.aborted) throw new QueryFailure()
    authorizedDshCall(channel, call, cwd, signal, execution)
  }
  async function dispatchSession(target, operation, question) {
    current()
    const { client, project, home, branch, zone } = target
    const scope = { client, project, home, branch, zone }
    let timer, onAbort
    try {
      const data = await Promise.race([
        Promise.resolve().then(() => {
          current()
          try { return Promise.resolve(channel.callback(scope, operation, question,
            { signal: pairAbort.signal, call, pair })).catch(() => { throw new RejectedRead() }) }
          catch { throw new RejectedRead() }
        }),
        new Promise((_, reject) => { timer = setTimeout(() => reject(new QueryFailure(true)), 4000) }),
        new Promise((_, reject) => { onAbort = () => reject(new QueryFailure()); pairAbort.signal.addEventListener('abort', onAbort, { once: true }); if (pairAbort.signal.aborted) onAbort() }),
      ])
      current()
      if (!Number.isSafeInteger(data?.revision) || data.revision < 0 || typeof data.context !== 'string' ||
          Buffer.byteLength(data.context) > 1800 || data.error ||
          (operation === 'context' && (typeof data.answer !== 'string' || typeof data.method !== 'string' || !data.method)) ||
          (operation === 'revision' && data.context !== '')) throw new QueryFailure()
      return data
    } catch (error) {
      if (error instanceof RejectedRead) {
        try { current() } catch { channel.stop() }
        throw new QueryFailure()
      }
      channel.stop()
      throw error instanceof QueryFailure ? error : new QueryFailure()
    } finally {
      clearTimeout(timer)
      pairAbort.signal.removeEventListener('abort', onAbort)
    }
  }
  try {
    const result = await readContext('dsh', cwd, mode, query, dispatchSession, binding)
    current()
    completed = true
    return result
  } finally {
    try {
      const notified = channel.onPairClosed(Object.freeze({ pair, call, completed }))
      if (notified && typeof notified.then === 'function') {
        Promise.resolve(notified).catch(() => {})
        throw new Error('Expected a synchronous pair-closure notification')
      }
      if (completed) current()
    } catch { channel.stop(); throw new QueryFailure() }
    finally {
      pairAbort.abort()
      signal.removeEventListener('abort', cancel)
      if (channel.active === pairAbort) channel.active = null
      channel.busy = false
    }
  }
}


// For a DSH plugin in the host process. One reader per serial channel.
export function bind(callback) {
  if (typeof callback !== 'function' || dshSessionMode || bound || busy || closed || process.send) throw new QueryFailure()
  bound = callback
}

// The host owns channel lifetime. A closed channel cannot be rebound.
export function close() {
  closed = true
  activeRead?.abort()
  for (const channel of [...dshChannels]) channel.stop()
  bound = undefined
}

// Codex children only use the IPC channel inherited from their supervisor.
function parent(scope, operation, query) {
  if (!process.connected || typeof process.send !== 'function') throw new QueryFailure()
  const id = ++sequence
  return new Promise((resolve, reject) => {
    function stop() { reject(new QueryFailure()) }
    function receive(reply) {
      if (reply?.id !== id) return stop()
      if (reply.failed === true && reply.data === undefined) return reject(new RejectedRead())
      if ('failed' in reply) return stop()
      resolve(reply.data)
    }
    process.once('message', receive)
    process.once('disconnect', stop)
    cleanup = () => {
      process.off('message', receive)
      process.off('disconnect', stop)
    }
    process.send({ id, scope, operation, query }, error => { if (error) stop() })
  })
}

let cleanup
async function dispatch(target, operation, query) {
  const { client, project, home, branch, zone } = target
  const scope = { client, project, home, branch, zone }
  const abort = new AbortController()
  activeRead = abort
  let timer
  try {
    const data = await Promise.race([
      bound ? Promise.resolve().then(() => bound(scope, operation, query, { signal: abort.signal })).catch(() => { throw new RejectedRead() })
        : parent(scope, operation, query),
      new Promise((_, reject) => { timer = setTimeout(() => reject(new QueryFailure(true)), 4000) }),
    ])
    if (closed || abort.signal.aborted) throw new QueryFailure()
    if (!Number.isSafeInteger(data?.revision) || data.revision < 0 || typeof data.context !== 'string' ||
        Buffer.byteLength(data.context) > 1800 || data.error ||
        (operation === 'context' && (typeof data.answer !== 'string' || typeof data.method !== 'string' || !data.method)) ||
        (operation === 'revision' && data.context !== '')) throw new QueryFailure()
    return data
  } catch (error) {
    // A correctly framed rejection (e.g. concurrent correction) consumes
    // this pair. The next question starts a fresh source lookup.
    if (error instanceof RejectedRead) throw new QueryFailure()
    // No late answer may be paired with another request after loss of framing.
    closed = true
    throw error instanceof QueryFailure ? error : new QueryFailure()
  } finally {
    clearTimeout(timer)
    abort.abort()
    if (activeRead === abort) activeRead = undefined
    cleanup?.()
    cleanup = undefined
  }
}

async function read(client, cwd, mode, query, _call, binding) {
  if (client === 'dsh' && dshSessionMode) return readDshSession(cwd, mode, query, _call, binding)
  if (busy || closed) throw new QueryFailure()
  busy = true
  try {
    const result = await readContext(client, cwd, mode, query, dispatch, binding)
    if (closed) throw new QueryFailure()
    return result
  }
  finally { busy = false }
}

export const codex = (event, input) => guard.codex(event, input, read)
async function projectTask(step, message) {
  const channel = dshSessions.get(original(step?.agent))
  if (!channel?.taskProjection) return null
  const call = step, signal = call?.signal, cwd = channel.cwd
  const execution = { agent: call?.agent, turn: call?.turn, step: call?.step }
  authorizedDshCall(channel, call, cwd, signal, execution)
  const result = await channel.taskProjection(step, message)
  authorizedDshCall(channel, call, cwd, signal, execution)
  return result
}
export const dsh = (ctx, host) => guard.dsh(ctx, { ...host, taskProjection: projectTask }, read)
export const readTools = (zod, client, location) => guard.readTools(zod, client, location, read)
