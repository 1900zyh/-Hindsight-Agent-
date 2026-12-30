import { execFile } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import * as fs from 'node:fs/promises'
import { homedir } from 'node:os'
import { basename, dirname, isAbsolute, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'hindsight-dsh-preferences'
export const inject = ['agents']

const runtimeURL = new URL('./runtime.json', import.meta.url)
const nonempty = value => typeof value === 'string' && value.trim().length > 0
const absolute = value => nonempty(value) && isAbsolute(value)
const positive = value => Number.isSafeInteger(value) && value > 0

// The only values allowed in the local log or optional loopback dashboard.
// Python owns all successful prompt and stop diagnostics.
const labels = {
  loaded: ['ok', '插件已加载'],
  too_large: ['skipped', '输入超出处理上限'],
  interrupted: ['skipped', '本轮未完成，不学习'],
  runtime_error: ['error', '无法加载运行配置'],
  python_error: ['error', '无法启动 Python'],
  bridge_error: ['error', 'Python 处理失败'],
  invalid_reply: ['error', '插件返回无效结果'],
  timeout: ['error', '偏好处理超时'],
}
const limit = 64 * 1024
const samePath = (a, b) => relative(a, b) === ''
const webPath = 'node_modules/@vectorize-io/hindsight-control-plane/standalone/.next/static/dsh-preferences/bridge.json'

function entry({ at, event, reason, ms }) {
  if (positive(at) && at <= 32_503_680_000_000 && ['prompt', 'stop', 'load'].includes(event)
    && typeof reason === 'string' && Object.hasOwn(labels, reason)
    && Number.isSafeInteger(ms) && ms >= 0 && ms <= 86_400_000) {
    return { at, event, result: labels[reason][0], reason, ms }
  }
}

function installedLocation() {
  try {
    const entry = fileURLToPath(import.meta.url)
    const folder = dirname(entry)
    const base = join(homedir(), '.hindsight')
    if (basename(entry) === 'plugin.mjs' && /^[0-9a-f]{20}$/.test(basename(folder))
      && samePath(dirname(folder), join(base, 'dsh-preferences', 'releases'))) return { entry, folder, base }
  } catch { /* Source checkouts and non-file modules have no diagnostics directory. */ }
}

// Refuse redirects (including Windows junctions) and shared hard links. Check
// each parent before creating its child. A damaged log must not affect DSH.
async function regular(path, optional = false) {
  let info
  try {
    info = await fs.lstat(path)
  } catch (error) {
    if (optional && error.code === 'ENOENT') return null
    throw error
  }
  if (!info.isFile() || info.nlink !== 1 || !samePath(await fs.realpath(path), path)) throw new Error()
  return info
}

async function replaceFile(path, content, previous) {
  const temp = path + '.' + randomUUID() + '.tmp'
  const file = await fs.open(temp, 'wx', 0o600)
  let published = false
  try {
    try { await file.writeFile(content) } finally { await file.close() }
    const current = await regular(path, !previous)
    if (current?.ino !== previous?.ino || current?.mtimeMs !== previous?.mtimeMs) return
    await fs.rename(temp, path)
    published = true
  } finally {
    if (!published) await fs.unlink(temp).catch(() => {})
  }
}

async function publishBridge(folder, row) {
  const config = join(folder, 'dashboard.json')
  const info = await regular(config, true)
  if (!info || info.size > 8192) return
  const { root } = JSON.parse(await fs.readFile(config, 'utf8'))
  if (!absolute(root) || /^[\\/]{2}|[\\/]\.{1,2}(?:[\\/]|$)/.test(root)
    || (process.platform === 'win32' && !/^[a-z]:[\\/][^:]*$/i.test(root))) return
  const target = join(root, webPath)
  const marker = await regular(target, true)
  if (!marker || marker.size > 1024) return // Only the Python installer can opt in.
  const { at, event, result, ms, reason } = row
  const latest = JSON.parse(await fs.readFile(target, 'utf8'))
  if (!latest || typeof latest !== 'object' || Array.isArray(latest)) return
  if (Object.keys(latest).length) {
    const prior = Object.keys(labels).find(k => labels[k][1] === latest.label)
    if (Object.keys(latest).length !== 5 || !prior || labels[prior][0] !== latest.result
      || !entry({ ...latest, reason: prior })) return
  }
  if (latest.at > at || (await regular(config)).ino !== info.ino) return
  await replaceFile(target, JSON.stringify({ at, event, result, ms, label: labels[reason][1] }), marker)
}

async function persistBridge(location, row) {
  await regular(location.entry)
  let folder = location.base
  for (const part of ['personal-prefs', 'dsh']) {
    folder = join(folder, part)
    await fs.mkdir(folder, { mode: 0o700 }).catch(error => { if (error.code !== 'EEXIST') throw error })
    if (!(await fs.lstat(folder)).isDirectory() || !samePath(await fs.realpath(folder), folder)) return
  }
  const log = join(folder, 'bridge.jsonl')
  const prior = await regular(log, true)
  const lines = []
  if (prior && prior.size <= limit) {
    // Rebuild existing rows from the same whitelist, so even a damaged log
    // cannot contribute arbitrary content to the next atomic replacement.
    for (const line of (await fs.readFile(log, 'utf8')).split('\n')) {
      if (!line || line.length > 256) continue
      try {
        const item = entry(JSON.parse(line))
        if (item) lines.push(JSON.stringify(item))
      } catch { /* Skip a partial line. */ }
    }
  }
  lines.push(JSON.stringify(row))
  let content = Buffer.from(lines.join('\n') + '\n')
  if (content.length > limit) content = content.subarray(content.indexOf(10, content.length - limit / 2) + 1)
  await replaceFile(log, content, prior)
  await publishBridge(folder, row)
}

let writes = Promise.resolve()
function reporter(location, observe) {
  return (event, reason, start) => {
    try {
      const ms = Math.max(0, Math.min(86_400_000, Math.round(performance.now() - start)))
      const row = entry({ at: Date.now(), event, reason, ms })
      if (!row) return
      // Queue only these five fields. Never wait for diagnostic I/O on a model step.
      if (observe) void Promise.resolve(observe(row)).catch(() => {})
      else if (location) writes = writes.then(() => persistBridge(location, row)).catch(() => {})
    } catch { /* Diagnostics never reach the host's exception or event stream. */ }
  }
}

// Desktop RPC stamps the owner's submissions with rpcId. Command helpers can
// also produce role=user, source.kind=user without an actual composer submit.
function ownerMessage(message) {
  const source = message?.source
  return message?.role === 'user' && nonempty(message.id) && source?.kind === 'user'
    && nonempty(source.rpcId) && source.principal === undefined && source.form === undefined
}

function mainSession(session) {
  const header = session?.header
  return nonempty(header?.id) && header.isSeeded === false && header.origin === undefined
    && header.parentSession === undefined && (header.delegationDepth ?? 0) === 0
    && (session.inheritedEventCount ?? 0) === 0
}

function textOf(message) {
  if (!Array.isArray(message.content)) return ''
  return message.content.filter(block => block?.type === 'text' && nonempty(block.text))
    .map(block => block.text).join('\n').trim()
}

// Only identifiers survive a hook invocation. A reconstructed inbox, a fork's
// inherited prefix and a message synthesized by another middleware cannot start
// a preference turn. No transcript or session store is read.
export function createDshHooks(invoke, record = () => {}) {
  const sessions = new WeakMap()

  function inserted({ agent, message }) {
    const session = agent?.session
    if (!mainSession(session) || !ownerMessage(message)) return
    let state = sessions.get(session)
    if (!state) {
      state = { inbox: new Map(), pending: [] }
      sessions.set(session, state)
    }
    state.inbox.set(message.id, message.source.rpcId)
  }

  function discarded({ agent, message }) {
    sessions.get(agent?.session)?.inbox.delete(message?.id)
  }

  async function preStep({ agent, messages, turn, step, signal }, next) {
    // Only our optional work is fail-open. Preserve the host's own rejections.
    const decision = await next()
    const start = performance.now()
    try {
      const session = agent?.session
      const state = sessions.get(session)
      if (!state || !mainSession(session) || !Array.isArray(messages)) return decision
      const claimed = messages.filter(message => {
        const rpcId = state.inbox.get(message?.id)
        state.inbox.delete(message?.id)
        return ownerMessage(message) && rpcId === message.source.rpcId
      })
      if (claimed.length && signal?.aborted) record('prompt', 'interrupted', start)
      if (decision?.kind !== 'enter' || signal?.aborted !== false || !positive(turn)
        || !positive(step) || !Array.isArray(decision.messages)) return decision

      const accepted = claimed.filter(message => textOf(message) && decision.messages.some(item =>
        ownerMessage(item) && item.id === message.id && item.source.rpcId === message.source.rpcId))
      if (!accepted.length) return decision
      // Extract only the live inbox text, even if downstream middleware appended
      // workspace memories, expanded attachments or rewrote the outgoing prompt.
      const prompt = accepted.map(textOf).join('\n')
      if (state.turn !== turn) {
        state.turn = turn
        state.started = start
        state.firstStep = step
        state.pending = []
        state.failed = false
      }
      // A correction or opt-out in a later step applies to the whole user turn.
      // An unhandled follow-up must never leave an earlier step eligible to commit.
      if (Buffer.byteLength(prompt) > limit) {
        state.failed = true
        record('prompt', 'too_large', start)
      }
      if (state.failed) return decision
      const { id, cwd } = session.header
      const base = {
        harness: 'dsh', origin: 'user', session_id: id, turn_id: String(turn) + '-' + state.firstStep,
        cwd: cwd || process.cwd(),
      }
      state.failed = true
      const result = await invoke({ ...base, event: 'prompt', prompt }, signal)
      if (!result) return decision
      if (signal.aborted || sessions.get(session) !== state) {
        record('prompt', 'interrupted', start)
        return decision
      }
      state.failed = false
      const uncommitted = new Map(accepted.map(m => [m.id, m.source.rpcId]))
      state.pending.push({ base, signal, uncommitted })
      if (!nonempty(result.context)) return decision
      const recall = {
        id: randomUUID(), role: 'user', source: { kind: 'plugin:' + name, form: 'recall' },
        content: [{ type: 'text', text: result.context }],
      }
      return { ...decision, messages: [...decision.messages, recall] }
    } catch {
      record('prompt', 'bridge_error', start)
      return decision
    }
  }

  // turn-stopping can run repeatedly and before an abort. Only turn/end has
  // the final DSH outcome. Its observer runs independently of the host loop.
  async function sessionEvent(session, event) {
    const state = sessions.get(session)
    if (!state?.pending.length) return
    const data = event?.data
    if (event?.type === 'user/message' && ownerMessage(data)) {
      for (const { uncommitted } of state.pending) {
        if (uncommitted.get(data.id) === data.source.rpcId) uncommitted.delete(data.id)
      }
    }
    if (event?.type !== 'turn/end' || data?.turn !== state.turn) return
    const completed = state.pending.splice(0)
    if (state.failed) return // The failed step already reported its specific cause.
    if (data.reason?.kind !== 'completed' || !mainSession(session)
      || completed.some(({ uncommitted, signal }) => uncommitted.size || signal.aborted)) {
      record('stop', 'interrupted', state.started)
      return
    }
    try {
      await invoke({ ...completed[0].base, event: 'stop' })
    } catch {
      record('stop', 'bridge_error', state.started)
    }
  }

  function disposed({ agent }) {
    const state = sessions.get(agent?.session)
    if (state?.pending.length && !state.failed) record('stop', 'interrupted', state.started)
    sessions.delete(agent?.session)
  }

  return { inserted, discarded, preStep, sessionEvent, disposed }
}

export function createRuntime({ io = fs, execute = execFile, observe } = {}) {
  const location = io === fs && execute === execFile ? installedLocation() : undefined
  const record = reporter(location, observe)

  async function config(signal) {
    if (location) await regular(join(location.folder, 'runtime.json'))
    const value = JSON.parse(await io.readFile(runtimeURL, { encoding: 'utf8', signal }))
    if (!absolute(value?.python) || !absolute(value?.script)) throw new Error('Invalid runtime')
    if (location && (!positive(value.apiPort) || value.apiPort > 65535
      || !samePath(value.script, join(location.folder, 'dsh_prefs', 'hook.py'))
      || !absolute(value.statusFile) || !samePath(value.statusFile, join(location.folder, 'status.json')))) {
      throw new Error('Invalid runtime')
    }
    return value
  }

  async function markLoaded() {
    const start = performance.now()
    try {
      if (io === fs && !location) return
      const { statusFile } = await config(AbortSignal.timeout(3000))
      if (!absolute(statusFile)) throw new Error('Invalid marker')
      if (location) await regular(statusFile, true)
      const temp = statusFile + '.' + randomUUID() + '.tmp'
      const info = { version: 1, pid: process.pid, loadedAt: Date.now() }
      await io.writeFile(temp, JSON.stringify(info), { flag: 'wx', mode: 0o600 })
      try {
        await io.rename(temp, statusFile)
      } catch (error) {
        await io.unlink(temp)
        throw error
      }
      record('load', 'loaded', start)
    } catch (error) {
      record('load', error?.name === 'TimeoutError' ? 'timeout' : 'runtime_error', start)
    }
  }

  async function invoke(request, cancellation) {
    const start = performance.now()
    let phase = 'runtime_error'
    let deadline
    try {
      const timeout = request.event === 'prompt' ? 3000 : 12000
      deadline = AbortSignal.timeout(timeout)
      const signal = cancellation ? AbortSignal.any([deadline, cancellation]) : deadline
      const { python, script } = await config(signal)
      signal.throwIfAborted()
      phase = 'python_error'
      const output = await new Promise((resolve, reject) => {
        const child = execute(python, ['-I', '-B', '-X', 'utf8', script, 'dsh'], {
          cwd: dirname(script), shell: false, windowsHide: true, encoding: 'utf8',
          timeout, signal, killSignal: 'SIGKILL', maxBuffer: 64 * 1024,
        }, (error, stdout) => error ? reject(error) : resolve(stdout))
        phase = 'bridge_error'
        child.stdin?.on('error', reject)
        child.stdin?.end(JSON.stringify(request), 'utf8')
      })
      signal.throwIfAborted()
      phase = 'invalid_reply'
      const value = JSON.parse(output)
      if (!value || typeof value !== 'object' || Array.isArray(value)
        || Object.keys(value).some(key => key !== 'context')
        || (value.context !== undefined && typeof value.context !== 'string')) throw new Error('Invalid reply')
      return value
    } catch (error) {
      if (cancellation?.aborted) phase = 'interrupted'
      else if (error?.code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER') phase = 'invalid_reply'
      else if (deadline?.aborted || error?.name === 'TimeoutError' || error?.code === 'ETIMEDOUT' || error?.killed) phase = 'timeout'
      else if (phase === 'bridge_error' && (['ENOENT', 'EPERM', 'EACCES', 'ENOEXEC'].includes(error?.code)
        || String(error?.syscall).startsWith('spawn '))) phase = 'python_error'
      record(request?.event, phase, start)
      return null
    }
  }

  function apply(ctx) {
    const hooks = createDshHooks(invoke, record)
    ctx.on('agent/inbox/inserted', hooks.inserted)
    ctx.on('agent/inbox/discarded', hooks.discarded)
    ctx.on('agent/pre-step', hooks.preStep, { prepend: true })
    ctx.on('session/event', hooks.sessionEvent)
    ctx.on('agent/disposed', hooks.disposed)
    void markLoaded()
  }

  return { apply, invoke, markLoaded }
}

export const { apply } = createRuntime()
export default { name, inject, apply }
