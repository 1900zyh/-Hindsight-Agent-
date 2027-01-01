// Create an opt-in external copy of the reviewed public SDK controller bundle.
// The installation remains untouched. The generated copy imports installed dependencies.
import { createHash } from 'node:crypto'
import { createRequire } from 'node:module'
import { existsSync, readFileSync, realpathSync, writeFileSync } from 'node:fs'
import { basename, dirname, extname, isAbsolute, join, relative, resolve, sep } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const expected = '4f717863f9ec0a3d0350bd62591cb3b2564d55673ff3c3ec52b655b38899a9c3'
const sha = value => createHash('sha256').update(value).digest('hex')
const within = (root, target) => {
  const part = relative(root, target)
  return !part || !(part === '..' || part.startsWith('..' + sep) || isAbsolute(part))
}
function once(source, before, after) {
  if (source.split(before).length !== 2) throw new Error('Unrecognized SDK controller boundary')
  return source.replace(before, () => after)
}
function importTarget(require, specifier) {
  // Anchor package lookup at the original installation, then preserve the
  // import condition. require.resolve alone chooses a separate CJS Zod and
  // Schemastery build for this bundle. All reviewed imports are package roots.
  const packageFile = require.resolve(specifier + '/package.json')
  const root = dirname(realpathSync(packageFile))
  const pkg = JSON.parse(readFileSync(packageFile, 'utf8'))
  if (pkg.exports === undefined) return realpathSync(require.resolve(specifier))
  let entry = pkg.exports?.['.'] ?? pkg.exports
  const conditions = new Set(['node-addons', 'node', 'import', 'default'])
  while (entry && typeof entry === 'object' && !Array.isArray(entry)) {
    const selected = Object.entries(entry).find(([condition]) => conditions.has(condition))
    if (!selected) throw new Error('Unrecognized SDK import conditions')
    entry = selected[1]
  }
  if (typeof entry !== 'string' || !entry.startsWith('./')) throw new Error('Unrecognized SDK import target')
  const target = realpathSync(join(root, entry))
  if (!within(root, target)) throw new Error('SDK import escaped package')
  return target
}

export function stageDshController(sourcePackageDir, outputFile) {
  const from = realpathSync(sourcePackageDir)
  const destination = resolve(outputFile)
  const to = join(realpathSync(dirname(destination)), basename(destination))
  const repository = fileURLToPath(new URL('../..', import.meta.url))
  if (extname(to) !== '.mjs' || [from, dirname(dirname(from)), repository].some(root => within(root, to))) {
    throw new Error('Choose a new external .mjs file outside the SDK and repository')
  }
  const pkg = JSON.parse(readFileSync(join(from, 'package.json'), 'utf8'))
  if (pkg.name !== '@deepseek-ai/dsh-api-session-controller' || pkg.version !== '0.4.0-rc.2' || pkg.license !== 'MIT') {
    throw new Error('Expected the reviewed MIT-licensed DSH controller 0.4.0-rc.2')
  }
  const raw = readFileSync(join(from, 'lib/index.js'))
  if (sha(raw) !== expected) throw new Error('Unexpected public SDK controller bundle')
  if (existsSync(to) || existsSync(to + '.LICENSE')) throw new Error('Choose unused staging paths')
  let source = raw.toString('utf8').replace(/\r\n/g, '\n')
  const require = createRequire(join(from, 'package.json'))
  const dependencies = {}
  source = source.replace(/^import (.+?) from "([^"]+)";$/gm, (line, clause, specifier) => {
    if (specifier.startsWith('node:')) return line
    if (specifier.startsWith('.') || specifier.startsWith('/') || specifier.includes('://')) {
      throw new Error('Unrecognized SDK dependency')
    }
    const location = importTarget(require, specifier)
    dependencies[specifier] = location
    return 'import ' + clause + ' from ' + JSON.stringify(pathToFileURL(location).href) + ';'
  })
  if (Object.keys(dependencies).length !== 19) throw new Error('Unexpected SDK import inventory')
  source = once(source,
    '\t\t\tthis.searchExpandedLimit = resolved.searchExpandedLimit;',
    '\t\t\tthis.searchExpandedLimit = resolved.searchExpandedLimit;\n\t\t\t__memoryController.registerStagedController(this);')
  source = once(source,
    '\t\t\treturn this.commands.prompt(request, source);',
    '\t\t\treturn __memoryController.enterPrompt(this, request, signal, () => this.commands.prompt(request, source));')
  source = once(source,
    '\tasync prompt(request, source) {\n\t\tconst agent = await this.resolveAgent(request.sessionId);',
    '\tasync prompt(request, source) {\n\t\tconst agent = await this.resolveAgent(request.sessionId);\n\t\tawait __memoryController.ensurePromptBinding(this, request, source, agent);')
  const dispatch = '\t\t\t\t\tif (request.mode === "steer") agent.steer(message); // [dsh-purge-safe-85] steer stays interrupt\n\t\t\t\t\telse agent.followup(message);'
  const fileBinding = '\t\t\t\t\tconst binding = __addDisposableResource$5(env_2, this.ctx.fileUploads.bindPrompt(agent, admission.receiptIds, request.requestId), false);'
  source = once(source, fileBinding + '\n' + dispatch, [
    '\t\t\t\t\tconst __memoryAdmission = __memoryController.admitPrompt(this, request, source, agent, message);',
    '\t\t\t\t\tconst __memoryTicket = __memoryAdmission && typeof __memoryAdmission.then === "function" ? await __memoryAdmission : __memoryAdmission;',
    '\t\t\t\t\tif (this.hasPromptRequest(agent.session, request.requestId)) { __memoryController.rejectPrompt(__memoryTicket); return { accepted: true }; }',
    '\t\t\t\t\tif (this.ctx.agents.get(agent.id) !== agent) { __memoryController.rejectPrompt(__memoryTicket); throw new RemoteError("session/not-found", `session "${agent.id}" was disposed during prompt admission`, { sessionId: agent.id }); }',
    fileBinding,
    '\t\t\t\t\ttry {', dispatch, '\t\t\t\t\t} catch (__memoryError) {',
    '\t\t\t\t\t\tif (!this.hasPromptRequest(agent.session, request.requestId)) __memoryController.rejectPrompt(__memoryTicket);',
    '\t\t\t\t\t\tthrow __memoryError;', '\t\t\t\t\t}',
  ].join('\n'))
  source = once(source, '\t\t\t\t\tbinding.commit();', [
    '\t\t\t\t\tbinding.commit();',
    '\t\t\t\t\tconst __memoryComplete = __memoryController.completePrompt(__memoryTicket, agent);',
    '\t\t\t\t\tif (__memoryComplete && typeof __memoryComplete.then === "function") await __memoryComplete;',
  ].join('\n'))
  const adapter = new URL('./dsh_controller.mjs', import.meta.url).href
  source = 'import * as __memoryController from ' + JSON.stringify(adapter) + ';\n' + source
  // A byte-pinned installed bundle has a fixed license. Preserve its notice.
  const license = readFileSync(join(from, 'LICENSE'))
  const licenseFile = to + '.LICENSE'
  writeFileSync(licenseFile, license, { flag: 'wx', mode: 0o600 })
  writeFileSync(to, source, { flag: 'wx', mode: 0o600 })
  return Object.freeze({ output: to, sourceSha256: expected, stagedSha256: sha(source),
    license: licenseFile, dependencies: Object.freeze(dependencies) })
}
