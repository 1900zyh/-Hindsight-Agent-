// Executable SDK host. Startup selects a trusted bootstrap once. Incoming
// commands cannot replace it, select storage or grant memory permission.
import { createInterface } from 'node:readline'
import { isAbsolute } from 'node:path'
import { realpathSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import { createDshLifecycle } from './dsh_lifecycle.mjs'
import { bind as bindHostReader, close as closeHostReader } from './host.mjs'

const args = process.argv.slice(2)
if (args.length !== 2 || args[0] !== '--bootstrap' || !isAbsolute(args[1])) {
  process.stderr.write('Expected a trusted absolute SDK bootstrap module\n')
  process.exit(1)
}
const bootstrap = realpathSync(args[1])
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })
const initial = Promise.withResolvers()
let initialized = false, nonce, host, lifecycle, closing = false, failed = false
let maxFrame = 1048576, storageSequence = 0, commandSequence = 0
const storage = new Map(), commands = new Map(), tasks = new Set(), retired = new Set()
const lifetime = new AbortController()
let closingWork
let readerBound = false

function bindMemoryReader() {
  if (readerBound || closing) throw new Error('Memory reader binding unavailable')
  bindHostReader(async (scope, operation, query, { signal }) => {
    if (closing || !lifecycle) throw new Error('DSH lifecycle unavailable')
    await lifecycle.beforeRead({ signal })
    return request('read', { scope, operation, query: query ?? '' }, { signal })
  })
  readerBound = true
}

function emit(value) {
  const data = JSON.stringify({ ...value, nonce }) + '\n'
  if (Buffer.byteLength(data) > maxFrame) return Promise.reject(new Error('Configured frame limit exceeded'))
  return new Promise((resolve, reject) => {
    process.stdout.write(data, error => error ? reject(error) : resolve())
  })
}
function tracked(work) {
  tasks.add(work)
  void work.finally(() => tasks.delete(work)).catch(() => {})
  return work
}
function stopRequests() {
  lifetime.abort()
  for (const row of commands.values()) row.abort()
  for (const row of storage.values()) {
    row.release()
    row.reject(new Error('Parent channel unavailable'))
  }
  storage.clear()
}
function request(operation, payload, { signal } = {}) {
  if (closing || !initialized || lifetime.signal.aborted || signal?.aborted) {
    return Promise.reject(new Error('Storage permission unavailable'))
  }
  const id = ++storageSequence
  return new Promise((resolve, reject) => {
    const cancel = () => {
      const row = storage.get(id)
      if (!row) return
      storage.delete(id)
      retired.add(id)
      row.release()
      void emit({ kind: 'cancel-storage', id }).catch(() => { void finish(true) })
      reject(new Error('Storage operation cancelled'))
    }
    const release = () => {
      signal?.removeEventListener('abort', cancel)
      lifetime.signal.removeEventListener('abort', cancel)
    }
    storage.set(id, { operation, resolve, reject, release })
    signal?.addEventListener('abort', cancel, { once: true })
    lifetime.signal.addEventListener('abort', cancel, { once: true })
    void emit({ kind: 'storage', id, operation, payload }).catch(() => {
      const row = storage.get(id)
      if (row) { storage.delete(id); row.release(); row.reject(new Error('Storage channel failed')) }
      void finish(true)
    })
  })
}

async function runCommand(value) {
  const signal = new AbortController()
  commands.set(value.id, signal)
  try {
    let result
    const payload = value.payload
    if (value.operation === 'status') result = lifecycle.status()
    else if (value.operation === 'flush') result = await lifecycle.flush({ signal: signal.signal })
    else if (value.operation === 'recover') result = await lifecycle.recover({ signal: signal.signal })
    else if (['prompt', 'updateQueue', 'resumeQueue'].includes(value.operation)) {
      const controller = host.ownerContext?.sessionController
      if (!controller || typeof controller[value.operation] !== 'function') throw new Error('Owner controller unavailable')
      result = value.operation === 'prompt' ? await controller.prompt(payload, signal.signal)
        : await controller[value.operation](payload)
    } else if (value.operation === 'host' && typeof host.command === 'function') {
      // This callback is selected by the trusted startup module, never by a
      // filename, executable, principal or function supplied in a command.
      result = await host.command(payload, { signal: signal.signal })
    } else throw new Error('Unknown host command')
    signal.signal.throwIfAborted()
    if (!closing) await emit({ kind: 'command-result', id: value.id, result: result ?? null })
  } catch {
    if (!closing) await emit({ kind: 'command-result', id: value.id, failed: true })
  } finally { commands.delete(value.id) }
}

async function finish(error = false) {
  if (closingWork) return closingWork
  closing = true
  failed ||= error
  closeHostReader()
  stopRequests()
  try { lifecycle?.revoke() } catch {}
  closingWork = (async () => {
    // SDK closure can release reads or prompt work awaited by the lifecycle.
    // Start both after revocation so neither waits for the other's cleanup.
    // The parent applies its configured termination deadline.
    const cleanup = await Promise.allSettled([
      Promise.resolve().then(() => lifecycle?.shutdown()),
      Promise.resolve().then(() => host?.close?.()),
    ])
    if (cleanup.some(row => row.status === 'rejected')) failed = true
    await Promise.allSettled([...tasks])
    if (initialized && !process.stdout.destroyed) {
      try { await emit({ kind: failed ? 'fatal' : 'stopped' }) } catch {}
    }
    lines.close()
    process.stdin.pause()
    process.exitCode = failed ? 1 : 0
  })()
  return closingWork
}

lines.on('line', line => {
  try {
    if (Buffer.byteLength(line) + 1 > maxFrame) throw new Error()
    const value = JSON.parse(line)
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error()
    if (!initialized) {
      if (value.kind !== 'init' || !/^[0-9a-f]{64}$/.test(value.nonce) ||
          !Number.isSafeInteger(value.maxFrame) || value.maxFrame < 1024 ||
          value.maxFrame > 67108864) throw new Error()
      initialized = true
      nonce = value.nonce
      maxFrame = value.maxFrame
      initial.resolve(value.options)
      return
    }
    if (value.nonce !== nonce) throw new Error()
    if (value.kind === 'shutdown') { void finish(); return }
    if (closing) return
    if (value.kind === 'storage-result') {
      if (!Number.isSafeInteger(value.id) || value.id <= 0) throw new Error()
      if (retired.delete(value.id)) return
      const row = storage.get(value.id)
      if (!row || row.operation !== value.operation) throw new Error()
      storage.delete(value.id)
      row.release()
      if (value.failed === true && !('result' in value)) row.reject(new Error('Storage completion unconfirmed'))
      else if (!('failed' in value) && 'result' in value) row.resolve(value.result)
      else throw new Error()
    } else if (value.kind === 'command') {
      if (!lifecycle || !Number.isSafeInteger(value.id) || value.id !== commandSequence + 1 ||
          !value.payload || typeof value.payload !== 'object' || Array.isArray(value.payload)) throw new Error()
      commandSequence = value.id
      void tracked(runCommand(value)).catch(() => { void finish(true) })
    } else if (value.kind === 'cancel-command') {
      if (!Number.isSafeInteger(value.id) || value.id <= 0 || value.id > commandSequence) throw new Error()
      commands.get(value.id)?.abort()
    } else throw new Error()
  } catch {
    initial.reject(new Error('Parent framing lost'))
    void finish(true)
  }
})
lines.on('close', () => {
  if (!initialized) initial.reject(new Error('Parent channel ended'))
  if (!closing) void finish(true)
})
process.stdin.on('error', () => { void finish(true) })
process.stdout.on('error', () => { void finish(true) })
process.on('SIGTERM', () => { void finish() })
process.on('SIGINT', () => { void finish() })

try {
  const options = await initial.promise
  if (!closing) {
    const module = await import(pathToFileURL(bootstrap).href)
    if (typeof module.createHost !== 'function') throw new Error('Expected createHost export')
    host = await module.createHost(options, Object.freeze({ bindMemoryReader }))
    if (closing) await host?.close?.()
    else {
      lifecycle = createDshLifecycle({ ...host, request, qualifyOriginals: readerBound || host.qualifyOriginals === true })
      const recovery = await lifecycle.start()
      if (!closing) await emit({ kind: 'ready', result: { recovery, status: lifecycle.status() } })
    }
  }
} catch { await finish(true) }
