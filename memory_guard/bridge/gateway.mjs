// The isolated adapter accepts no bank, client or executable from a prompt or a tool call.
import { execFile } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFileSync, statSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { localPath, matching, resolveMapping, verifyBranch, within } from './identity.mjs'

const sourceRoot = fileURLToPath(new URL('../..', import.meta.url))
const unavailable = () => new Error('Verified project memory is unavailable.')

// Only a read attempted in a verified, still-eligible scope can report a
// failure to the host. Never include the prompt, path, bank or child stderr.
export class QueryFailure extends Error {
  constructor(timedOut = false) {
    super('Verified project memory is unavailable.')
    this.notice = (timedOut ? '本端项目记忆查询超时。' : '本端项目记忆查询失败。') +
      '请告知用户本端读取受限，当前状态待核验。请勿用旧记录或其他客户端的数据推断现状或执行任务。'
  }
}

function scope(client, directory, mode) {
  if (process.env.MEMORY_GUARD_ENABLED !== '1' || !['codex', 'dsh'].includes(client)) throw unavailable()
  if (process.env.MEMORY_GUARD_SUBAGENT === '1') throw unavailable()
  const home = localPath(process.env.MEMORY_GUARD_HOME)
  const file = localPath(process.env.HINDSIGHT_CONFIG)
  const cwd = localPath(directory)
  if (!within(home, file) || !statSync(file).isFile() || !statSync(cwd).isDirectory()) throw unavailable()
  const config = JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''))
  const local = config.harnesses?.[client] ?? {}
  const { root, project, stamp, branch: worktreeBranch } = resolveMapping({ client, cwd,
    table: local.mapPathToBank ?? config.mapPathToBank,
    identities: local.memoryGuardIdentities ?? config.memoryGuardIdentities,
  })
  const path = matching({ ...config.paths, ...local.paths }, cwd)?.value
  const basePath = matching(config.paths, cwd)?.value
  const clientPath = matching(local.paths, cwd)?.value
  const baseBank = config.banks?.[project], bank = local.banks?.[project]
  // A client display override cannot discard a bank/path's disabled flag,
  // automatic injection policy or branch binding.
  if ([config, local, basePath, clientPath, baseBank, bank].some(rule => rule?.disabled) ||
      baseBank?.bank || bank?.bank) throw unavailable()
  const cfg = { ...config, ...local, ...basePath, ...path, ...baseBank, ...bank }
  if (worktreeBranch && cfg.memoryGuardBranch !== undefined && cfg.memoryGuardBranch !== worktreeBranch) throw unavailable()
  const branch = worktreeBranch ?? cfg.memoryGuardBranch ?? ''
  if (typeof branch !== 'string' || [...branch].length > 256 || /[\p{C}\p{Zl}\p{Zp}]/u.test(branch)) throw unavailable()
  verifyBranch(root, branch)
  const pinned = Array.isArray(cfg.sessionContext) && cfg.sessionContext.length > 0
  if (mode === 'start' && !pinned) throw unavailable()
  if ((mode === 'prompt' || mode === 'firstPrompt') && cfg.autoInject === 'none' && !(mode === 'firstPrompt' && pinned)) throw unavailable()
  // Calendar interpretation belongs to this host binding, never to tool arguments.
  const zone = typeof cfg.memoryGuardTimeZone === 'string' && cfg.memoryGuardTimeZone.length <= 9
    ? cfg.memoryGuardTimeZone : ''
  return { home, client, project, root, stamp, pinned, branch, zone, auto: cfg.autoInject !== 'none' }
}

function invoke({ client, project, home, branch, zone }, query) {
  const python = process.env.MEMORY_GUARD_PYTHON
  const env = { MEMORY_GUARD_HOME: home, PYTHONNOUSERSITE: '1', PYTHONUTF8: '1', PYTHONDONTWRITEBYTECODE: '1' }
  for (const name of ['PATH', 'SYSTEMROOT', 'WINDIR', 'TMP', 'TEMP']) {
    if (process.env[name]) env[name] = process.env[name]
  }
  return new Promise((resolve, reject) => {
    const signal = AbortSignal.timeout(4000)
    const child = execFile(python ? localPath(python) : 'python', ['-m', 'memory_guard', 'bridge'], {
      cwd: sourceRoot, env, signal, maxBuffer: 256 * 1024, windowsHide: true,
    }, (error, stdout) => {
      if (error) return reject(new QueryFailure(signal.aborted))
      try {
        const line = stdout.replace(/\r?\n$/, '')
        if (/[\r\n]/.test(line)) throw unavailable()
        const { snapshot, check, error } = JSON.parse(line)
        if (error || snapshot.error || check.error || check.context !== '' ||
            !Number.isSafeInteger(snapshot.revision) || snapshot.revision < 0 ||
            typeof snapshot.context !== 'string' || Buffer.byteLength(snapshot.context) > 1800 ||
            typeof snapshot.answer !== 'string' || typeof snapshot.method !== 'string' || !snapshot.method) throw unavailable()
        resolve({ snapshot, check })
      } catch { reject(unavailable()) }
    })
    child.stdin.on('error', () => reject(new QueryFailure(signal.aborted)))
    child.stdin.end(JSON.stringify({ client, project, operation: 'checked_context', query, branch,
      ...(zone ? { time_zone: zone } : {}) }) + '\n')
  })
}

// An imported transcript may be many times the query budget. Preserve the new
// question, never a leading context block or a replay of the previous answer.
export function currentQuery(raw) {
  const text = raw.replace(/<(hindsight_memory|hindsight_session_context|hindsight_page_refresh|history|archive|conversation_history)\b[^>]*>[\s\S]*?<\/\1>/gi, '\n').trim()
  const marker = /^(?:#{1,4}[ \t]*)?(?:当前问题|最新问题|新问题|用户新问题|本轮问题|当前请求|current question|latest user message|new question)[ \t]*[：:][ \t]*/gim
  const question = text.split(marker).at(-1).trim()
  if (question.length <= 4000) return question
  const tail = question.slice(-4000)
  const last = tail.slice(tail.lastIndexOf('\n') + 1).trim()
  return last && /[?？]$/.test(last) ? last : tail.replace(/^[\uDC00-\uDFFF]/, '')
}

// Neither a session id nor a revision alone is a cache key. Bypass the original
// caches and check the resolved project and commit sequence again before use.
export async function readContext(client, cwd, mode, query = '', call = invoke, binding) {
  let target, text
  try {
    if (typeof query !== 'string') throw unavailable()
    target = scope(client, cwd, mode)
    // Both a DSH continuation and a deferred Codex read can outlive a mapping.
    // Check the selected target before sending that prompt to any reader.
    if (binding?.expected !== undefined && binding.expected !== scopeFingerprint(target)) throw unavailable()
    const prompt = mode === 'prompt' || mode === 'firstPrompt'
    text = prompt && !target.auto ? '' : currentQuery(query)
    if (!text && query && (!prompt || target.auto)) throw unavailable()
  } catch { throw unavailable() }
  let snapshot, failure
  try {
    // DSH's first step already has a question. Appending a second unfiltered
    // snapshot here would also expose other tasks and their constraints.
    let check
    if (call === invoke) {
      // One short-lived process per local request, two independent ledger opens.
      const pair = await invoke(target, text)
      snapshot = pair.snapshot
      check = pair.check
    } else {
      snapshot = await call(target, 'context', text)
      check = await call(target, 'revision')
    }
    if (snapshot.revision !== check.revision) throw new QueryFailure()
  } catch (error) {
    failure = error instanceof QueryFailure ? error : new QueryFailure()
  }
  try {
    const current = scope(client, cwd, mode)
    if (current.home !== target.home || current.project !== target.project || current.root !== target.root ||
        current.stamp !== target.stamp || current.pinned !== target.pinned ||
        current.branch !== target.branch || current.zone !== target.zone || current.auto !== target.auto) throw unavailable()
    if (binding) binding.verified = scopeFingerprint(target)
  } catch { throw unavailable() }
  if (failure) throw failure
  return { revision: snapshot.revision, context: snapshot.context,
    decision: snapshot.method !== 'context' ? snapshot.answer : undefined }
}

function scopeFingerprint({ home, client, project, root, stamp, pinned, branch, zone, auto }) {
  const fields = [home, client, project, root, stamp, pinned, branch, zone, auto]
  return createHash('sha256').update(JSON.stringify(fields)).digest('hex')
}

// Resolve the same policy as readContext, without dispatching any query.
export function codexBinding(cwd) {
  const target = scope('codex', cwd, 'prompt')
  return { home: target.home, binding: scopeFingerprint(target) }
}
