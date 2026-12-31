import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { lstatSync, realpathSync, statSync } from 'node:fs'
import { dirname, isAbsolute, join, relative, sep } from 'node:path'
import { pathToFileURL } from 'node:url'

const ambiguous = () => new Error('Unverified project mapping.')

export function localPath(path) {
  if (!path || !isAbsolute(path) || /^[\\/]{2}/.test(path)) throw ambiguous()
  return realpathSync.native(path)
}

export function within(root, child) {
  const part = relative(root, child)
  return !isAbsolute(part) && part !== '..' && !part.startsWith('..' + sep)
}

function marker(root) {
  const entry = lstatSync(join(root, '.git'), { bigint: true, throwIfNoEntry: false })
  if (entry && !entry.isDirectory() && !entry.isFile()) throw ambiguous()
  return entry
}

// No shell or inherited repository overrides. The checkout must be rooted at
// the registered directory. Never search its parents for a convenient branch.
function git(root, ...args) {
  if (!marker(root)) throw ambiguous()
  const env = { GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: '/dev/null', GIT_OPTIONAL_LOCKS: '0',
    GIT_NO_LAZY_FETCH: '1', GIT_ALLOW_PROTOCOL: '', GIT_TERMINAL_PROMPT: '0' }
  for (const name of ['PATH', 'SYSTEMROOT', 'WINDIR', 'TMP', 'TEMP']) {
    if (process.env[name]) env[name] = process.env[name]
  }
  return execFileSync('git', ['--git-dir=' + join(root, '.git'), ...args], {
    env, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true, timeout: 1500, maxBuffer: 32768,
  }).trimEnd()
}

export function verifyBranch(root, branch) {
  if (branch && git(root, 'symbolic-ref', '--quiet', 'HEAD') !== 'refs/heads/' + branch) throw ambiguous()
}

// A rename on one volume preserves this identity. A copy or a different folder
// at the old location needs independent verification, even after a restart.
export function identity(client, project, path) {
  const root = localPath(path)
  const stat = statSync(root, { bigint: true })
  if (!stat.isDirectory() || stat.ino === 0n) throw ambiguous()
  const fields = [client, project, String(stat.dev), String(stat.ino), String(stat.birthtimeNs)]
  const repo = marker(root)
  if (repo) fields.push(String(repo.dev), String(repo.ino), String(repo.birthtimeNs))
  return createHash('sha256').update(JSON.stringify(fields)).digest('hex')
}

export function matching(table, cwd) {
  let best
  const roots = new Set()
  for (const [dir, value] of Object.entries(table ?? {})) {
    const root = localPath(dir)
    if (!within(root, cwd)) continue
    if (roots.has(root)) throw ambiguous()
    roots.add(root)
    if (!best || root.length > best.root.length) best = { root, value }
  }
  return best
}

export function resolveMapping({ client, cwd, table, identities }) {
  const { root, value: project } = matching(table, cwd) ?? {}
  if (typeof project !== 'string' || !project.trim() || [...project].length > 256 || /[\p{C}\p{Zl}\p{Zp}]/u.test(project)) throw ambiguous()
  for (let dir = cwd; dir !== root; dir = dirname(dir)) {
    if (dir === dirname(dir) || marker(dir)) throw ambiguous()
  }
  if (!identities || !Object.hasOwn(identities, project)) throw ambiguous()
  const binding = identities[project]
  const roots = Object.keys(table).filter(path => table[path] === project)
  const stamp = identity(client, project, root)
  if (typeof binding === 'string') {
    if (roots.length !== 1 || binding !== stamp) throw ambiguous()
    return { root, project, stamp }
  }
  // A shared bank requires a complete, unambiguous directory-to-branch map.
  // Never enroll a replacement directory on its first request, even in a new process.
  if (!binding || Array.isArray(binding) || Object.keys(binding).length !== roots.length) throw ambiguous()
  const branches = new Set()
  let common
  for (const dir of roots) {
    const branch = binding[identity(client, project, dir)]
    if (typeof branch !== 'string' || !branch.trim() || branch !== branch.trim() || branches.has(branch)) throw ambiguous()
    const repo = localPath(git(localPath(dir), 'rev-parse', '--path-format=absolute', '--git-common-dir'))
    if (common && common !== repo) throw ambiguous()
    common = repo
    branches.add(branch)
  }
  if (!Object.hasOwn(binding, stamp)) throw ambiguous()
  return { root, project, stamp, branch: binding[stamp] }
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const [client, project, path] = process.argv.slice(2)
  if (!['codex', 'dsh'].includes(client) || !project || !path) throw new Error('Usage: node identity.mjs codex|dsh <bank> <project-directory>')
  console.log(identity(client, project, path))
}
