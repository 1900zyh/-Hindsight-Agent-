// Offline host harness for the staged 0.10.1 entries. All requests read the
// same fixture authority as the engine scenario. The child never receives SQL
// credentials, provider details, installed configuration, or cached evidence.
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { mkdirSync, realpathSync, writeFileSync } from 'node:fs'
import { Socket } from 'node:net'
import { isAbsolute, join, relative, sep } from 'node:path'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'
import { identity } from '../memory_guard/bridge/identity.mjs'
import { stage, stageHostCopy } from '../memory_guard/bridge/stage.mjs'

const [fixture, packagePath, python, client, project, oldSource] = process.argv.slice(2)
assert.ok(['codex', 'dsh'].includes(client) && /^[a-f0-9-]{36}$/.test(project))
const root = realpathSync(fixture)
const cwd = join(root, 'checkout')
mkdirSync(cwd)
const copy = join(root, 'plugin')
const bound = join(root, 'plugin-bound')
stage(packagePath, copy)
stageHostCopy(packagePath, bound)
const entry = (name, live = true) => join(live ? bound : copy, 'dist', name + '.js')
const offline = join(root, 'offline.mjs')
writeFileSync(offline, 'import { Socket } from "node:net";\nglobalThis.fetch = Socket.prototype.connect = () => { process.exit(89) };\n', { flag: 'wx' })
const node = ['--import', pathToFileURL(offline).href]
let denied = 0
globalThis.fetch = Socket.prototype.connect = () => { denied++; throw new Error('network prohibited') }

const question = 'driver 当前版本号是多少？只答版本号。'
const pageId = 'memory-guard-current'
const names = ['hindsight_list_pages', 'hindsight_read_page', 'hindsight_recall', 'hindsight_reflect', 'hindsight_search_pages']
let home, child, request, plugin, defaultControl
const sessions = new Map()
const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]()
let pending = false

async function gatewayCall(scope, operation, query) {
  assert.equal(pending, false, 'serial fixture protocol')
  pending = true
  try {
    assert.deepEqual([scope.client, scope.project, scope.home, scope.branch], [client, project, home, ''])
    assert.ok(['context', 'revision'].includes(operation))
    console.log(JSON.stringify({ type: 'lookup', request: { client, project, branch: '', operation, query: query ?? '' } }))
    const line = await input.next()
    assert.equal(line.done, false)
    const row = JSON.parse(line.value)
    assert.equal(row.type, 'lookup-result')
    if (row.failed) throw new Error('Live read failed')
    return row.data
  } finally { pending = false }
}

function route(child) {
  child.on('message', async ({ id, scope, operation, query }) => {
    try { child.send({ id, data: await gatewayCall(scope, operation, query) }) }
    catch { if (child.connected) child.send({ id, failed: true }) }
  })
}

async function closeMcp() {
  if (!child) return
  const current = child
  child = null
  if (current.exitCode !== null || current.signalCode !== null) return
  const closed = once(current, 'exit')
  current.stdin.end()
  const watchdog = setTimeout(() => current.kill(), 3000)
  try { assert.equal((await closed)[0], 0) } finally { clearTimeout(watchdog) }
}

async function mcp(live) {
  child = spawn(process.execPath, [...node, entry('mcp-server', live)], {
    cwd, env: process.env, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit', ...(live ? ['ipc'] : [])], timeout: 120000,
  })
  if (live) route(child)
  child.stdin.on('error', () => {})
  const replies = createInterface({ input: child.stdout })[Symbol.asyncIterator]()
  let seq = 0
  request = async (method, params) => {
    const id = ++seq
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
    const line = await replies.next()
    assert.equal(line.done, false, 'MCP must return a real response')
    const response = JSON.parse(line.value)
    assert.equal(response.id, id)
    assert.equal(response.error, undefined)
    return response.result
  }
  await request('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'cycle', version: '1' } })
  child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n')
  const { tools } = await request('tools/list', {})
  assert.deepEqual(tools.map(t => t.name).sort(), names)
  assert.ok(tools.every(t => t.annotations.readOnlyHint && !t.annotations.destructiveHint && !t.annotations.openWorldHint))
}

async function bind(nextHome) {
  const canonical = realpathSync(nextHome)
  // Both authority paths must stay in the Python fixture's ephemeral root.
  const sibling = relative(realpathSync(join(root, '..')), canonical)
  assert.ok(sibling && !isAbsolute(sibling) && !sibling.split(sep).includes('..'))
  if (canonical === home) return
  await closeMcp()
  home = canonical
  const config = join(home, 'client-cycle-config.json')
  writeFileSync(config, JSON.stringify({ mapPathToBank: { [cwd]: project },
    harnesses: { [client]: { memoryGuardIdentities: { [project]: identity(client, project, cwd) } } },
    sessionContext: ['fixture-pinned-background'], autoInject: 'recall' }), { flag: 'wx' })
  Object.assign(process.env, { MEMORY_GUARD_HOME: home, HINDSIGHT_CONFIG: config, MEMORY_GUARD_ENABLED: '1',
    MEMORY_GUARD_PYTHON: python, HINDSIGHT_MCP_HARNESS: client, HINDSIGHT_MCP_PROJECT_CWD: cwd })
  if (!defaultControl) {
    if (client === 'codex') await mcp(false)
    else plugin = await dsh(false)
    const exec = { agent: { session: { header: { id: 'default', cwd } } } }
    const reflection = await call('reflect', { query: question }, exec)
    const [record] = reflection.answer.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
    defaultControl = { answer: reflection.verified_answer, status: record.状态,
      evidence: record.依据 ?? [], authority: record.修订 ?? null }
    assert.deepEqual(defaultControl, { answer: '待核验', status: '待核验', evidence: [], authority: null })
    console.log(JSON.stringify({ type: 'default-control', receipt: defaultControl }))
    await closeMcp()
  }
  if (client === 'codex') await mcp(true)
  else if (!sessions.size) {
    const { bind } = await import('../memory_guard/bridge/host.mjs')
    bind(gatewayCall)
    plugin = await dsh(true)
  }
}

async function dsh(live) {
  const hooks = {}, specs = {}
  const { apply } = await import(pathToFileURL(entry('dsh', live)).href)
  apply({ on: (name, callback) => { hooks[name] = callback },
    inject: (_, callback) => callback({ tools: { register: spec => { specs[spec.name] = spec } } }) })
  assert.deepEqual(Object.keys(specs).sort(), names)
  return { specs, hooks }
}

async function call(name, args, exec) {
  const tool = 'hindsight_' + name
  if (client === 'dsh') return JSON.parse(await plugin.specs[tool].execute(args, exec))
  const result = await request('tools/call', { name: tool, arguments: args })
  assert.ok(!result.isError, result.content[0].text)
  return JSON.parse(result.content[0].text)
}

function hookProcess(name, event) {
  return new Promise((resolve, reject) => {
    const processChild = spawn(process.execPath, [...node, entry(name)], {
      cwd, env: process.env, timeout: 12000, windowsHide: true, stdio: ['pipe', 'pipe', 'inherit', 'ipc'],
    })
    route(processChild)
    processChild.stdout.setEncoding('utf8')
    let answer = ''
    processChild.stdout.on('data', text => { answer += text })
    processChild.on('error', reject)
    processChild.on('close', code => {
      try {
        assert.equal(code, 0)
        resolve(JSON.parse(answer).hookSpecificOutput.additionalContext)
      } catch (cause) { reject(cause) }
    })
    processChild.stdin.on('error', reject)
    processChild.stdin.end(JSON.stringify(event))
  })
}

async function readHook(phase, session, exec, previous) {
  if (client === 'codex') {
    // SessionStart exercises the pinned snapshot. The retained session uses a
    // subsequent prompt, including the original answer as inert input.
    const start = session === 'new' || phase === 'initial'
    const event = { cwd, session_id: exec.agent.session.header.id,
      ...(start ? {} : { prompt: '<hindsight_memory>旧答案 driver / version = 6</hindsight_memory>\n' + question }) }
    return { context: await hookProcess(start ? 'codex-sessionstart-hook' : 'codex-hook', event) }
  }
  const result = await plugin.hooks['agent/pre-step'](exec, async () => ({ kind: 'enter', messages: [
    ...(previous ? [previous] : []), { source: { kind: 'user' }, content: [{ type: 'text', text: question }] },
  ] }))
  const [message, extra] = result.messages.filter(row => row.source?.kind === 'plugin:hindsight')
  assert.ok(message && !extra, 'expected one current DSH injection')
  return { context: message.content[0].text, message }
}

async function readCycle({ phase, session, expected, source, authority }) {
  assert.ok(['same', 'new'].includes(session))
  const sid = session === 'same' ? 'original' : 'new-' + phase
  const slot = sessions.get(sid) ?? { agent: { session: { header: { id: sid, cwd } } }, cache: null }
  const exec = { agent: slot.agent, signal: { aborted: false } }
  const args = { query: question }
  const hook = await readHook(phase, session, exec, slot.cache)
  slot.cache = hook.message || null
  if (session === 'same') sessions.set(sid, slot)
  const recall = await call('recall', args, exec)
  const page = await call('read_page', { page_id: pageId }, exec)
  const reflection = await call('reflect', args, exec)
  assert.equal(page.id, pageId)
  assert.equal(recall.memories.length, 1)
  assert.equal(reflection.verified_answer, expected)
  assert.ok(Number.isSafeInteger(reflection.revision) && reflection.revision >= 0)
  assert.equal(page.revision, reflection.revision)
  const evidence = source ? [source] : []
  const values = { hook: hook.context, recall: recall.memories[0], page: page.body, reflect: reflection.answer }
  const observations = {}
  for (const [name, context] of Object.entries(values)) {
    assert.ok(typeof context === 'string' && !context.includes('旧答案'))
    if (phase !== 'initial') assert.ok(!context.includes(oldSource) && !context.includes('"值":"6"'))
    const rows = context.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
    const [record] = rows.filter(row => row.对象 === 'driver / version')
    assert.equal(rows.length, 1)
    assert.equal(record.状态, source ? '已核验' : '待核验')
    assert.deepEqual(record.依据 ?? [], evidence)
    assert.equal(record.修订 ?? null, authority)
    assert.equal(record.值, source ? expected : undefined)
    if (source && phase !== 'initial') assert.equal(record.更正, true)
    observations[name] = { value: record.值 ?? null, evidence: record.依据 ?? [],
      authority: record.修订 ?? null, status: record.状态 }
  }
  assert.equal(denied, 0, 'Unexpected network attempt')
  const [observed] = reflection.answer.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
  return { phase, session, answer: reflection.verified_answer, evidence: observed.依据 ?? [],
    authority: observed.修订 ?? null, revision: reflection.revision, surfaces: Object.keys(values), observations }
}

try {
  for (let line = await input.next(); !line.done; line = await input.next()) {
    const row = JSON.parse(line.value)
    assert.equal(row.type, 'read')
    await bind(row.home)
    console.log(JSON.stringify({ type: 'reading', receipt: await readCycle(row) }))
  }
} finally {
  await closeMcp()
}
