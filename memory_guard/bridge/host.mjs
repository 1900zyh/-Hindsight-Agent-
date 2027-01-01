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

// For a DSH plugin in the host process. One reader per serial channel.
export function bind(callback) {
  if (typeof callback !== 'function' || bound || busy || closed || process.send) throw new QueryFailure()
  bound = callback
}

// The host owns channel lifetime. A closed channel cannot be rebound.
export function close() {
  closed = true
  activeRead?.abort()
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
export const dsh = (ctx, host) => guard.dsh(ctx, host, read)
export const readTools = (zod, client, location) => guard.readTools(zod, client, location, read)
