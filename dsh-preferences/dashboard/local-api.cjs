// Hindsight manual extraction control v1
'use strict'

// Mounted by the local dashboard before Next's request handler. Only this
// server-private directory contains the interpreter and module configuration.
const { execFile } = require('node:child_process')
const { randomBytes, timingSafeEqual } = require('node:crypto')
const fs = require('node:fs/promises')
const path = require('node:path')
const { TextDecoder } = require('node:util')

const ROUTE = /^\/api\/local-preferences\/(codex|dsh)$/
const CLIENT = 'dashboard-v3'
const MAX_BODY = 4096
const MAX_OUTPUT = 1024 * 1024
const localIPs = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1'])
const readActions = new Set(['summary', 'list'])
const csrf = { codex: randomBytes(32).toString('hex'), dsh: randomBytes(32).toString('hex') }
const writing = new Set()
let active = 0
const pythonErrors = Object.freeze({
  invalid: 400, credentials: 400, local_required: 400, conflict: 409, unsupported: 400,
  storage: 503, unavailable: 503, sync_failed: 503, internal: 500, extraction_paused: 409, extraction_busy: 409,
})

function respond(res, status, body) {
  if (res.destroyed || res.writableEnded) return
  // No cache, CORS or JSONP, including failures. Never echo an input, stack,
  // interpreter output or configuration in error responses.
  const data = JSON.stringify(body)
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(data),
    'Cache-Control': 'no-store, private, max-age=0',
    'Cross-Origin-Resource-Policy': 'same-origin',
    'X-Content-Type-Options': 'nosniff',
    'Content-Security-Policy': "default-src 'none'; frame-ancestors 'none'",
    ...(status >= 400 ? { Connection: 'close' } : {}),
  })
  res.end(data)
}

function allowed(req) {
  const { remoteAddress, localAddress, localPort } = req.socket
  const h = req.headers
  if (!localIPs.has(remoteAddress) || !localIPs.has(localAddress)
    || !Number.isInteger(localPort) || localPort < 1 || localPort > 65535) return false
  if (!['localhost', '127.0.0.1', '[::1]'].some(host => h.host === host + ':' + localPort)
    || h.origin !== 'http://' + h.host || h['sec-fetch-site'] !== 'same-origin'
    || h['x-preferences-client'] !== CLIENT) return false
  // Node normally discards duplicate Host / Content-Type headers.
  const seen = new Set()
  for (let i = 0; i < req.rawHeaders.length; i += 2) {
    const key = req.rawHeaders[i].toLowerCase()
    if (key === 'forwarded' || key.startsWith('x-forwarded-')) return false
    if (['host', 'origin', 'content-type', 'sec-fetch-site', 'x-preferences-client', 'x-preferences-csrf'].includes(key)) {
      if (seen.has(key)) return false
      seen.add(key)
    }
  }
  return true
}

function validToken(actual, owner) {
  return typeof actual === 'string' && /^[0-9a-f]{64}$/.test(actual)
    && timingSafeEqual(Buffer.from(actual), Buffer.from(csrf[owner]))
}

function object(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function fields(value, ...keys) {
  return Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key))
}

function isText(value, limit) {
  return typeof value === 'string' && value.trim().length > 0 && Array.from(value).length <= limit
    && !/[\p{Cc}\p{Cs}]/u.test(value)
}

function identified(body) {
  return typeof body.id === 'string' && /^[a-f0-9]{32}$/.test(body.id)
    && typeof body.version === 'string'
    && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?$/.test(body.version)
    && Number.isFinite(Date.parse(body.version))
}

function validBody(body) {
  if (!object(body)) return false
  if (body.action === 'review_retry') return fields(body,'action','id') && typeof body.id === 'string' && /^[a-f0-9]{64}$/.test(body.id)
  if (body.action === 'extract') return fields(body,'action') ||
    (fields(body,'action','mode') && ['full','incremental'].includes(body.mode))
  if (readActions.has(body.action) || body.action === 'sync') return fields(body, 'action')
  if (body.action === 'toggle') return fields(body, 'action', 'enabled') && typeof body.enabled === 'boolean'
  if (body.action === 'remove') return fields(body, 'action', 'id', 'version') && identified(body)
  if (body.action !== 'save' || !isText(body.text, 120) || !isText(body.scope, 24)
    || typeof body.localOnly !== 'boolean') return false
  const keys = ['action', 'text', 'scope', 'localOnly']
  return fields(body, ...keys) || (fields(body, ...keys, 'id', 'version') && identified(body))
}

function readBody(req, length) {
  return new Promise(resolve => {
    const chunks = []
    let size = 0
    const timer = setTimeout(finish, 3000)
    function finish(body = null) {
      clearTimeout(timer)
      req.off('data', onData)
      req.off('end', onEnd)
      req.off('aborted', onAbort)
      req.off('error', onAbort)
      resolve(body)
    }
    function onAbort() { finish() }
    function onData(chunk) {
      size += chunk.length
      if (size > length) return finish()
      chunks.push(chunk)
    }
    function onEnd() {
      try {
        const raw = new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks))
        finish(size === length ? JSON.parse(raw) : null)
      } catch { finish() }
    }
    req.once('error', onAbort)
    req.once('aborted', onAbort)
    req.once('end', onEnd)
    req.on('data', onData)
  })
}

async function localFile(filename, directory = false) {
  if (typeof filename !== 'string' || !path.isAbsolute(filename) || /^[\\/]{2}/.test(filename)
    || /[\\/]\.{1,2}(?:[\\/]|$)/.test(filename)
    || (process.platform === 'win32' && !/^[a-z]:[\\/][^:]*$/i.test(filename))) throw new Error()
  const info = await fs.lstat(filename)
  if (!(directory ? info.isDirectory() : info.isFile()) || path.relative(filename, await fs.realpath(filename))) {
    throw new Error()
  }
  return info
}

async function configuration(owner) {
  if (/(?:^|[\\/])(?:public|\.next[\\/]static)(?:[\\/]|$)/i.test(__dirname)) throw new Error()
  const filename = path.join(__dirname, 'private-config.json')
  const info = await localFile(filename)
  if (info.nlink !== 1 || info.size > 16 * 1024) throw new Error()
  const config = JSON.parse(await fs.readFile(filename, 'utf8'))
  const spec = config[owner]
  if (!object(spec) || !fields(spec, 'python', 'script', 'moduleDir')
    || !/^python(?:3(?:\.\d+)?)?(?:\.exe)?$/i.test(path.basename(spec.python))
    || !/\.py$/i.test(spec.script)) throw new Error()
  await Promise.all([localFile(spec.python), localFile(spec.script), localFile(spec.moduleDir, true)])
  return spec
}

function invoke({ python, script, moduleDir }, owner, body) {
  // No shell, search path, raw user-controlled arguments, or inherited API
  // secrets. The Python module uses the OS account's own preference store.
  const env = {}
  for (const key of ['SystemRoot', 'WINDIR', 'SystemDrive', 'USERPROFILE', 'HOME', 'APPDATA',
    'LOCALAPPDATA', 'HOMEDRIVE', 'HOMEPATH', 'TEMP', 'TMP', 'TMPDIR']) {
    if (process.env[key]) env[key] = process.env[key]
  }
  return new Promise(resolve => {
    const unavailable = { ok: false, error: 'unavailable' }
    const child = execFile(python, ['-I', '-B', '-X', 'utf8', script, owner, moduleDir], {
      env, cwd: path.dirname(script), shell: false, windowsHide: true, encoding: 'buffer',
      timeout: 15000, killSignal: 'SIGKILL', maxBuffer: MAX_OUTPUT,
    }, (err, stdout) => {
      if (err) {
        const timedOut = err.killed && err.code !== 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER'
        return resolve(timedOut ? { ok: false, error: 'timeout' } : unavailable)
      }
      try {
        const result = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(stdout))
        if (object(result) && result.ok === false && typeof result.error === 'string'
          && Object.hasOwn(pythonErrors, result.error)) return resolve({ ok: false, error: result.error })
        if (!object(result) || result.ok !== true || result.owner !== owner || !object(result.summary)
          || (body.action !== 'summary' && !Array.isArray(result.items))) return resolve(unavailable)
        const safe = { ok: true, owner, summary: result.summary, csrf: csrf[owner] }
        if (body.action !== 'summary') safe.items = result.items
        resolve(safe)
      } catch { resolve(unavailable) }
    })
    // A child which fails to start can close the pipe before the write. Wait
    // for its one completion callback before releasing the concurrency slot.
    child.stdin.on('error', () => {})
    child.stdin.end(JSON.stringify(body), 'utf8')
  })
}

async function handle(req, res) {
  const match = ROUTE.exec(req.url)
  if (!match) return false
  const owner = match[1]
  const deny = (status, error) => {
    respond(res, status, { ok: false, error })
    return true
  }
  let reserved = false
  let mutating = false
  try {
    if (req.method !== 'POST' || !allowed(req)) return deny(403, 'forbidden')
    const headers = req.headers
    if (!/^application\/json(?:\s*;\s*charset=utf-8)?$/i.test(headers['content-type'] || '')
      || headers['content-encoding'] !== undefined || headers['transfer-encoding'] !== undefined
      || !/^[1-9]\d{0,3}$/.test(headers['content-length'] || '')) return deny(400, 'invalid')
    const length = Number(headers['content-length'])
    if (length > MAX_BODY) return deny(413, 'invalid')
    if (active >= 4) return deny(429, 'busy')
    active++
    reserved = true
    const body = await readBody(req, length)
    if (!validBody(body)) return deny(400, 'invalid')
    if (!readActions.has(body.action)) {
      if (!validToken(headers['x-preferences-csrf'], owner)) return deny(403, 'csrf')
      if (writing.has(owner)) return deny(429, 'busy')
      writing.add(owner)
      mutating = true
    }
    const config = await configuration(owner)
    if (res.destroyed) return true
    const data = await invoke(config, owner, body)
    respond(res, data.ok ? 200 : data.error === 'timeout' ? 504 : pythonErrors[data.error], data)
  } catch {
    if (!res.headersSent) return deny(503, 'unavailable')
  } finally {
    if (mutating) writing.delete(owner)
    if (reserved) active--
  }
  return true
}

module.exports = { handle }
