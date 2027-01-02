// A trusted Cordis startup service owns this private project process.
// No SDK context, network listener, model or credential discovery is created.
import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { realpathSync, statSync } from 'node:fs'
import { isAbsolute } from 'node:path'
import { isDeepStrictEqual } from 'node:util'

const file = value => {
  if (typeof value !== 'string' || !isAbsolute(value) || !statSync(realpathSync(value)).isFile()) throw new TypeError('Expected explicit startup files')
  return realpathSync(value)
}
const number = value => Number.isSafeInteger(value) && value > 0
const pairToken = value => typeof value === 'string' && /^[\x21-\x7e]{1,256}$/.test(value)
const deferred = () => { let resolve, reject; const promise = new Promise((ok, fail) => { resolve = ok; reject = fail }); return { promise, resolve, reject } }
const clone = value => JSON.parse(JSON.stringify(value))
const operations = new Set(['pending', 'prepare', 'qualify', 'observe', 'excluded', 'status', 'read', 'task', 'maintenance'])
function parseFrame(line) {
  const value = JSON.parse(line, (_key, item) => {
    if (typeof item === 'number' && !Number.isFinite(item)) throw new Error('Nonfinite worker value')
    return item
  })
  // Syntax has already been validated. A JSON string followed by a colon is
  // an object member, including escaped spellings of an earlier member.
  const objects = []
  for (let index = 0; index < line.length; index++) {
    if (line[index] === '{') objects.push(new Set())
    else if (line[index] === '}') objects.pop()
    else if (line[index] === '"') {
      const begin = index++
      while (index < line.length && line[index] !== '"') {
        if (line[index] === '\\') index++
        index++
      }
      let next = index + 1
      while (/\s/.test(line[next] ?? '') && next < line.length) next++
      if (line[next] === ':') {
        const key = JSON.parse(line.slice(begin, index + 1)), keys = objects.at(-1)
        if (!keys || keys.has(key)) throw new Error('Duplicate worker member')
        keys.add(key)
      }
    }
  }
  return value
}

export function createProjectWorker({ pythonExecutable, workerFile, bootstrap, cwd, env, options = {}, binding,
  authorizeRequest, timeoutMs = 10000, maxFrame = 1048576, maxPending = 128, onFailure = () => {} }) {
  const python = file(pythonExecutable), entry = file(workerFile), startup = file(bootstrap)
  if (typeof cwd !== 'string' || !isAbsolute(cwd) || !statSync(realpathSync(cwd)).isDirectory() ||
      typeof authorizeRequest !== 'function' || typeof onFailure !== 'function' ||
      !number(timeoutMs) || !number(maxPending) || maxPending > 65536 || !number(maxFrame) || maxFrame < 1024 || maxFrame > 67108864 ||
      !env || Object.entries(env).some(([key, value]) => !key || typeof value !== 'string') ||
      !binding || Object.keys(binding).sort().join(',') !== 'bank,client,project,scope_identity' || binding.client !== 'dsh' ||
      ['project', 'bank', 'scope_identity'].some(key => typeof binding[key] !== 'string' || !binding[key].trim())) {
    throw new TypeError('Expected an explicit trusted project worker binding')
  }
  const frozenBinding = clone(binding), frozenOptions = clone(options), environment = { ...env }
  const nonce = randomBytes(32).toString('hex'), ready = deferred(), exited = deferred()
  // Rejections are also awaited by start/close. Avoid early process-event warnings.
  void ready.promise.catch(() => {})
  const pending = new Map(), channels = new Set(), removedChannels = new Set()
  const pairs = new Map(), retiredPairs = new Map()
  let child, state = 'new', closing, outSeq = 0, inSeq = 0, requestSequence = 0, epoch = 1, buffer = Buffer.alloc(0), stderr = Buffer.alloc(0)
  const locallyCurrent = row => state === 'running' && !row.cancelled && row.epoch === epoch &&
    (row.channel === undefined || channels.has(row.channel)) &&
    (row.operation !== 'read' || pairToken(row.payload.pair) && pairs.get(row.channel) === row.payload.pair)
  function authorized(row) {
    if (!locallyCurrent(row)) return false
    try {
      const result = authorizeRequest(Object.freeze({ operation: row.operation, payload: clone(row.payload), channel: row.channel }))
      if (result && typeof result.then === 'function') Promise.resolve(result).catch(() => {})
      return result === true && locallyCurrent(row)
    } catch { return false }
  }
  function settleRejected(row) {
    if (row.settled) return
    row.settled = true
    clearTimeout(row.timer)
    row.reject(new Error('Project worker operation completion unconfirmed'))
  }
  function fail() {
    if (['failed', 'closed'].includes(state)) return
    state = 'failed'; epoch++
    ready.reject(new Error('Project worker startup unconfirmed'))
    for (const row of pending.values()) { row.cancelled = true; row.release(); settleRejected(row) }
    try { onFailure('project_worker_unavailable') } catch {}
    child?.stdin.destroy()
    if (child && child.exitCode === null) child.kill()
  }
  function send(value, recheck) {
    if (!child || child.exitCode !== null || child.stdin.destroyed) throw new Error('Project worker channel unavailable')
    if (recheck && recheck() !== true) throw new Error('Project permission changed')
    const data = Buffer.from(JSON.stringify({ ...value, nonce, seq: outSeq + 1 }) + '\n')
    if (data.length > maxFrame || child.stdin.writableLength > maxFrame * maxPending) throw new Error('Project worker frame limit')
    outSeq++
    child.stdin.write(data, error => { if (error) fail() })
  }
  function cancel(identifier, row) {
    if (row.cancelled) return
    row.cancelled = true; row.release(); settleRejected(row)
    try { send({ kind: 'cancel', id: identifier }) } catch { fail() }
  }
  function accept(frame) {
    if (!frame || typeof frame !== 'object' || Array.isArray(frame) || frame.nonce !== nonce || frame.seq !== inSeq + 1) throw new Error('Project worker framing lost')
    inSeq++
    if (frame.kind === 'ready') {
      if (state !== 'starting' || !isDeepStrictEqual(frame.binding, frozenBinding) ||
          frame.format !== 'memory-guard-project-worker-v1') throw new Error('Project worker startup binding changed')
      state = 'running'; ready.resolve({ ...frame.binding }); return
    }
    if (frame.kind === 'permission-request') {
      if (!number(frame.checkId) || !number(frame.requestId)) throw new Error('Project permission framing lost')
      const row = pending.get(frame.requestId)
      // This handler never awaits the outstanding request. It uses only the
      // parent's existing actual grant and the parent's own request snapshot.
      send({ kind: 'permission-result', checkId: frame.checkId, requestId: frame.requestId, epoch, allowed: Boolean(row && authorized(row)) })
      return
    }
    if (frame.kind === 'response') {
      const row = pending.get(frame.id)
      if (!number(frame.id) || !row || frame.operation !== row.operation || frame.epoch !== row.epoch) throw new Error('Project response pairing lost')
      pending.delete(frame.id); row.release(); clearTimeout(row.timer)
      const valid = authorized(row) && frame.failed !== true && 'result' in frame && !('failed' in frame)
      if (!valid && row.operation === 'read' && number(row.channel)) send({kind:'discard-response',id:frame.id,channel:row.channel})
      if (row.settled) return
      row.settled = true
      if (!valid) row.reject(new Error('Project worker operation completion unconfirmed'))
      else row.resolve(frame.result)
      return
    }
    if (frame.kind === 'stopped') {
      if (state !== 'closing') throw new Error('Unexpected worker shutdown')
      return
    }
    throw new Error('Project worker failed')
  }
  async function start() {
    if (state !== 'new') throw new Error('Project worker already started')
    state = 'starting'
    child = spawn(python, ['-I', '-B', '-X', 'utf8', entry, '--bootstrap', startup], {
      cwd: realpathSync(cwd), env: environment, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true, shell: false,
    })
    child.once('error', () => { fail(); exited.resolve({ code: null, signal: 'spawn-error' }) })
    child.stdin.on('error', fail)
    child.stdout.on('error', fail)
    child.stdout.on('data', chunk => {
      if (['closed', 'failed'].includes(state)) return
      try {
        buffer = Buffer.concat([buffer, chunk])
        let index
        while ((index = buffer.indexOf(10)) >= 0) {
          if (index + 1 > maxFrame) throw new Error('Project worker frame too large')
          const line = buffer.subarray(0, index).toString('utf8')
          buffer = buffer.subarray(index + 1)
          accept(parseFrame(line))
        }
        if (buffer.length > maxFrame) throw new Error('Project worker frame too large')
      } catch { fail() }
    })
    child.stdout.once('end', () => { if (state !== 'closing') fail() })
    child.stderr.on('data', chunk => { stderr = Buffer.concat([stderr, chunk]); if (stderr.length > 65536) stderr = stderr.subarray(stderr.length - 65536) })
    child.once('exit', (code, signal) => {
      if (state !== 'closing') fail()
      for (const row of pending.values()) { row.release(); settleRejected(row) }
      pending.clear(); state = 'closed'; exited.resolve({ code, signal })
    })
    let timer
    try {
      send({ kind: 'init', binding: frozenBinding, options: frozenOptions, maxFrame, maxPending })
      return await Promise.race([ready.promise, new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('Project worker startup timed out')), timeoutMs) })])
    } catch (error) { fail(); await close(); throw error }
    finally { clearTimeout(timer) }
  }
  function request(operation, payload = {}, { signal, channel } = {}) {
    if (state !== 'running' || !operations.has(operation) || !payload || typeof payload !== 'object' || Array.isArray(payload) ||
        pending.size >= maxPending || signal?.aborted || channel !== undefined && !channels.has(channel)) return Promise.reject(new Error('Project worker request unavailable'))
    const snapshot = clone(payload)
    const row = { operation, payload: snapshot, channel, epoch, cancelled: false, settled: false }
    if (!authorized(row)) return Promise.reject(new Error('Project permission unavailable'))
    const id = ++requestSequence
    return new Promise((resolve, reject) => {
      row.resolve = resolve; row.reject = reject
      const abort = () => cancel(id, row)
      row.release = () => signal?.removeEventListener('abort', abort)
      row.timer = setTimeout(abort, timeoutMs)
      pending.set(id, row)
      signal?.addEventListener('abort', abort, { once: true })
      try { send({ kind: 'request', id, operation, payload: snapshot, epoch, ...(channel === undefined ? {} : { channel }) }, () => authorized(row)) }
      catch { fail() }
    })
  }
  function openChannel(channel) {
    if (state !== 'running' || !number(channel) || channels.has(channel) || removedChannels.has(channel)) throw new Error('Project read channel unavailable')
    channels.add(channel)
    try { send({ kind: 'open-channel', channel }) } catch { fail(); throw new Error('Project read channel registration failed') }
  }
  function closeChannel(channel) {
    if (!channels.delete(channel)) return
    removedChannels.add(channel)
    const pair = pairs.get(channel)
    if (pair !== undefined) discardPair(channel, pair)
    for (const [id, row] of pending) if (row.channel === channel) cancel(id, row)
    try { send({ kind: 'close-channel', channel }) } catch { fail() }
  }
  function registerPair(channel, pair) {
    if (state !== 'running' || !channels.has(channel) || !pairToken(pair) ||
        retiredPairs.get(channel)?.has(pair) || pairs.has(channel) && pairs.get(channel) !== pair) {
      throw new Error('Project read pair unavailable')
    }
    if (pairs.get(channel) === pair) return
    pairs.set(channel, pair)
    try { send({ kind: 'register-pair', channel, pair }) } catch { fail(); throw new Error('Project pair registration failed') }
  }
  function discardPair(channel, pair) {
    if (!number(channel) || !pairToken(pair)) throw new TypeError('Expected a bound read pair')
    if (!retiredPairs.has(channel)) retiredPairs.set(channel, new Set())
    retiredPairs.get(channel).add(pair)
    if (pairs.get(channel) === pair) pairs.delete(channel)
    for (const [id, row] of pending) if (row.channel === channel && row.payload.pair === pair) cancel(id, row)
    if (state !== 'running') return
    try { send({ kind: 'discard-pair', channel, pair }) } catch { fail() }
  }
  function invalidate() {
    if (state !== 'running') return
    epoch++
    for (const row of pending.values()) { row.cancelled = true; row.release(); settleRejected(row) }
    for (const channel of channels) removedChannels.add(channel)
    for (const [channel, pair] of pairs) {
      if (!retiredPairs.has(channel)) retiredPairs.set(channel, new Set())
      retiredPairs.get(channel).add(pair)
    }
    pairs.clear()
    channels.clear()
    try { send({ kind: 'invalidate', epoch }) } catch { fail() }
  }
  async function close() {
    if (closing) return closing
    if (state === 'new') { state = 'closed'; exited.resolve({code:null,signal:'never-started'}); return exited.promise }
    if (state === 'closed') return exited.promise
    state = 'closing'; epoch++
    ready.reject(new Error('Project worker startup closed'))
    for (const row of pending.values()) { row.cancelled = true; row.release(); settleRejected(row) }
    try { send({ kind: 'shutdown' }); child.stdin.end() } catch { child?.kill() }
    closing = (async () => {
      const timer = setTimeout(() => child?.kill(), timeoutMs)
      try { return await exited.promise } finally { clearTimeout(timer) }
    })()
    return closing
  }
  return Object.freeze({ start, request, openChannel, closeChannel, registerPair, discardPair, invalidate, close,
    status: () => Object.freeze({ state, epoch, pending: pending.size, channels: channels.size, pid: child?.pid ?? null }),
    diagnostic: () => stderr.toString('utf8'),
  })
}
