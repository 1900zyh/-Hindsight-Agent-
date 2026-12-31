// Pin the reviewed entry points. Never patch a live installation in place or
// silently accept a release whose other entry points might replay raw memory.
import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs'
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const hashes = {
  'codex-hook.js': '9b7e7d1b9c5764fc857d063f48163c8ae22e909907cffdb4a674e9a5345f9dc3',
  'codex-sessionstart-hook.js': 'dc14ab47f2fc77e155737f520a9aeeafd8e8df32684974f7e4e461a3becc2116',
  'codex-live-hook.js': 'c56ab7de7cb798fbeb776c74f30dfbbb4938949947f1e0c9dabfe45e14173630',
  'codex-stop-hook.js': '072d2c626b80f0bb3d4132ac03842f3b5144db5bb793e66c68af0231795b23e8',
  'dsh.js': 'e39664c250c48d874a0dae5cfd93eb175559cdac51d6ffe5c1c8f23c2e96e899',
  'mcp-server.js': 'b18d048a46bf613b7904dec2d29ce0e0fac26f416a310de3fb90445a26cbb656',
}

const entries = {
  'codex-hook.js': ['void runHarnessPrompt("codex");', 'await guard.codex("UserPromptSubmit", readHookEvent("codex"));'],
  'codex-sessionstart-hook.js': ['void runHarnessSessionStart("codex");', 'await guard.codex("SessionStart", readHookEvent("codex"));'],
  'codex-live-hook.js': ['runLiveHook("codex");', ''],
  'codex-stop-hook.js': ['void runHarnessRetain("codex");', ''],
  'dsh.js': ['function apply(ctx) {', 'return guard.dsh(ctx, { zod: external_exports, promptOf, injectionMessage, toDshParameters });'],
  'mcp-server.js': ['async function main() {', [
    'const cwd = process.env.HINDSIGHT_MCP_PROJECT_CWD ?? process.cwd();',
    'const tools = guard.readTools(external_exports, resolveHarness(), () => cwd);',
    'return buildMcpServer(tools).connect(new StdioServerTransport());',
  ].join('\n')],
}

function instrument(name, source, hostBound) {
  const [entry, branch] = entries[name]
  if (source.split(entry).length !== 2) throw new Error('Unrecognized entry point in ' + name)
  // A missing enable flag must never restore upstream read/write handlers.
  const insert = entry.endsWith('{') ? entry + '\n  {\n' + branch + '\n  }' : branch
  const adapter = JSON.stringify(new URL(hostBound ? './host.mjs' : './adapters.mjs', import.meta.url).href)
  const prelude = 'const guard = await import(' + adapter + ');\n'
  return source.replace(entry, () => prelude + insert)
}

export function stage(source, output) {
  return copyEntries(source, output, false)
}

// Opt-in only from the supervising host. The ordinary CLI stays local-only.
export function stageHostCopy(source, output) {
  return copyEntries(source, output, true)
}

function copyEntries(source, output, hostBound) {
  const from = realpathSync(source)
  const to = join(realpathSync(dirname(resolve(output))), basename(resolve(output)))
  for (const root of [from, fileURLToPath(new URL('../..', import.meta.url))]) {
    const part = relative(root, to)
    if (!part || !(part === '..' || part.startsWith('..' + sep) || isAbsolute(part))) {
      throw new Error('Choose a new directory outside the package and source tree.')
    }
  }
  const pkg = JSON.parse(readFileSync(join(from, 'package.json'), 'utf8'))
  if (pkg.name !== '@vectorize-io/hindsight-coding-agents' || pkg.version !== '0.10.1') throw new Error('Expected coding-agents 0.10.1.')
  const files = Object.entries(hashes).map(([name, digest]) => {
    const source = readFileSync(join(from, 'dist', name))
    if (createHash('sha256').update(source).digest('hex') !== digest) throw new Error('Unexpected bundle in ' + name)
    return [name, instrument(name, source.toString('utf8'), hostBound)]
  })
  // No recursive copy. In particular, no installed settings, state or logs.
  mkdirSync(to, { mode: 0o700 })
  mkdirSync(join(to, 'dist'))
  writeFileSync(join(to, 'package.json'), JSON.stringify({ private: true, type: 'module', version: pkg.version }), { flag: 'wx' })
  for (const [name, source] of files) writeFileSync(join(to, 'dist', name), source, { flag: 'wx' })
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  if (process.argv.length !== 4) throw new Error('Usage: node stage.mjs <package> <new-directory>')
  stage(process.argv[2], process.argv[3])
}
