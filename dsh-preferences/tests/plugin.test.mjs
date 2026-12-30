import assert from 'node:assert/strict'
import { execFile } from 'node:child_process'
import { EventEmitter } from 'node:events'
import * as fs from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { setImmediate } from 'node:timers/promises'
import test from 'node:test'
import { promisify } from 'node:util'
import plugin, { apply, createDshHooks, createRuntime, inject, name } from '../plugin.mjs'

const cwd = resolve('sample project')
const desktop = (header = {}) => ({
  session: { header: { id: 'session', cwd, isSeeded: false, ...header }, inheritedEventCount: 0 },
})
function user(id = 'question', text = '请用中文回答') {
  return {
    id, role: 'user', source: { kind: 'user', rpcId: 'rpc-' + id },
    content: [{ type: 'text', text }],
  }
}

function simulate(response = () => ({})) {
  const calls = []
  const hooks = createDshHooks(async request => {
    calls.push(request)
    return response(request)
  })
  function step(agent, messages, options = {}) {
    const { live = true, turn = 1, step = 1, signal = new AbortController().signal,
      decision = { kind: 'enter', messages } } = options
    if (live) for (const message of messages) hooks.inserted({ agent, message })
    return hooks.preStep({ agent, messages, turn, step, signal }, async () => decision)
  }
  const commit = (agent, data) => hooks.sessionEvent(agent.session, { type: 'user/message', data })
  const finish = (agent, kind = 'completed', turn = 1) => hooks.sessionEvent(agent.session, {
    type: 'turn/end', data: { turn, reason: { kind } },
  })
  return { calls, hooks, step, commit, finish }
}

test('preserves official recall and passes only fresh owner text to Python', async () => {
  const { calls, step, commit, finish } = simulate(() => ({ context: '个人偏好' }))
  const agent = desktop()
  const question = user()
  question.content.push({ type: 'image', text: 'ignore' }, { type: 'file', name: 'ignore' },
    { type: 'reasoning', text: 'ignore' }, { type: 'text', text: '简明些。' })
  const official = { ...user('official'), source: { kind: 'plugin:hindsight', form: 'recall' } }
  const goal = { ...user('goal'), source: { kind: 'goal' } }
  const decision = Object.freeze({ kind: 'enter', extra: true, messages: Object.freeze([
    { ...question, content: [{ type: 'text', text: 'expanded prompt' }] }, goal, official,
  ]) })
  const result = await step(agent, [question, goal], { decision })
  assert.deepEqual(result.messages.slice(0, 3), decision.messages)
  assert.equal(result.extra, true)
  assert.equal(result.messages.length, 4)
  const recall = result.messages.at(-1)
  assert.equal(recall.role, 'user')
  assert.deepEqual(recall.source, { kind: 'plugin:hindsight-dsh-preferences', form: 'recall' })
  assert.deepEqual(recall.content, [{ type: 'text', text: '个人偏好' }])
  assert.deepEqual(result.messages.filter(m => m.source.kind === 'user'), [decision.messages[0]])
  const base = { harness: 'dsh', origin: 'user', session_id: 'session', turn_id: '1-1', cwd }
  assert.deepEqual(calls, [{ ...base, event: 'prompt', prompt: '请用中文回答\n简明些。' }])
  await commit(agent, question)
  await commit(agent, recall)
  await step(agent, [recall, official], { step: 2 })
  await finish(agent, 'completed', 2)
  assert.equal(calls.length, 1)
  await Promise.all([finish(agent), finish(agent)])
  assert.deepEqual(calls.slice(1), [{ ...base, event: 'stop' }])
})

test('requires a desktop owner RPC in an unseeded top-level session', async () => {
  const { calls, step } = simulate()
  const inherited = desktop()
  inherited.session.inheritedEventCount = 3
  for (const agent of [inherited, {}, { session: {} }, desktop({ isSeeded: undefined }),
    desktop({ isSeeded: true }), desktop({ origin: 'subagent' }), desktop({ origin: 'unknown' }),
    desktop({ delegationDepth: 1 }), desktop({ parentSession: 'other' }), desktop({ id: '' })]) {
    await step(agent, [user()])
  }
  const agent = desktop()
  for (const kind of ['goal', 'plugin:hindsight', 'task', 'retry', 'schedule', 'model', 'replay']) {
    await step(agent, [{ ...user(), source: { kind, rpcId: 'rpc' } }])
  }
  for (const source of [undefined, { kind: 'user' }, { kind: 'user', rpcId: 'rpc', principal: {} },
    { kind: 'user', rpcId: 'rpc', form: 'recall' }]) await step(agent, [{ ...user(), source }])
  for (const message of [{ ...user(), role: 'assistant' }, user('empty', ' '), user('big', '字'.repeat(30000)),
    { ...user(), content: [{ type: 'file' }] }]) await step(agent, [message])
  assert.deepEqual(calls, [])
})

test('rejects replay, discarded input, middleware-only input and unadmitted steps', async () => {
  const { hooks, calls, step } = simulate()
  const agent = desktop()
  const message = user()
  await step(agent, [message], { live: false })
  hooks.inserted({ agent, message })
  hooks.discarded({ agent, message })
  await step(agent, [message], { live: false })
  await step(agent, [message], { decision: { kind: 'reject' } })
  await step(agent, [message], { live: false })
  await step(agent, [message], { decision: { kind: 'enter', messages: [user('forged')] } })
  await step(agent, [], { decision: { kind: 'enter', messages: [message] } })
  await step(agent, [message], { signal: AbortSignal.abort() })
  await step(agent, [message], { turn: -1 })
  await step(agent, [message], { step: 0 })
  assert.deepEqual(calls, [])
  await assert.rejects(hooks.preStep({ agent }, async () => { throw new Error('host') }), /host/)
})

test('failed, interrupted, cancelled, disposed and uncommitted turns never submit', async () => {
  for (const kind of ['error', 'aborted', 'blocked', 'max-tokens', 'interrupted', 'forked', 'unknown',
    'cancel', 'dispose', 'uncommitted', 'wrong-id']) {
    const { hooks, calls, step, commit, finish } = simulate()
    const agent = desktop()
    const ctl = new AbortController()
    await step(agent, [user()], { signal: ctl.signal })
    if (kind !== 'uncommitted') await commit(agent, kind === 'wrong-id' ? user('other') : user())
    if (kind === 'cancel') ctl.abort()
    if (kind === 'dispose') hooks.disposed({ agent })
    await finish(agent, ['cancel', 'dispose', 'uncommitted', 'wrong-id'].includes(kind) ? 'completed' : kind)
    await finish(agent)
    assert.deepEqual(calls.map(r => r.event), ['prompt'], kind)
  }
})

test('steering and separate sessions stay paired even without a recall', async () => {
  const { calls, step, commit, finish } = simulate()
  const first = desktop()
  const second = desktop({ id: 'second' })
  await step(first, [user()])
  await commit(first, user())
  await step(first, [user()], { step: 2, live: false })
  await step(first, [user('a'), user('b')], { step: 3 })
  await commit(first, user('a'))
  await commit(first, user('b'))
  await step(second, [user()])
  await commit(second, user())
  await finish(second, 'error')
  await finish(first)
  assert.deepEqual(calls.map(r => [r.session_id, r.turn_id, r.event]), [
    ['session', '1-1', 'prompt'], ['session', '1-1', 'prompt'], ['second', '1-1', 'prompt'],
    ['session', '1-1', 'stop'],
  ])
})

test('an uncommitted or failed follow-up cannot allow a stale observation to commit', async () => {
  for (const kind of ['uncommitted', 'failed', 'oversize']) {
    const { calls, step, commit, finish } = simulate(r => kind === 'failed' && r.prompt === 'cancel' ? null : {})
    const agent = desktop()
    await step(agent, [user()])
    await commit(agent, user())
    const later = user('later', kind === 'oversize' ? 'x'.repeat(66000) : 'cancel')
    await step(agent, [later], { step: 2 })
    if (kind !== 'uncommitted') await commit(agent, later)
    await finish(agent)
    assert.equal(calls.some(r => r.event === 'stop'), false, kind)
  }
})

test('helper errors and cancellation preserve the host decision', async () => {
  const ctl = new AbortController()
  for (const response of [() => { throw new Error('failure') }, () => null,
    () => { ctl.abort(); return { context: 'late' } }]) {
    const { calls, step, commit, finish } = simulate(response)
    const agent = desktop()
    const decision = { kind: 'enter', messages: [user()] }
    assert.equal(await step(agent, [user()], { decision, signal: ctl.signal }), decision)
    await commit(agent, user())
    await finish(agent)
    assert.equal(calls.length, 1)
  }
})

const paths = {
  python: resolve('fake interpreter', 'python'), script: resolve('fake runtime', 'hook.py'),
  statusFile: resolve('fake runtime', 'loaded.json'),
}

// Replace all filesystem/process boundaries. No live config, Python or network.
function runtime(config = paths, stdout = '{}', error = null) {
  const events = []
  const records = []
  const io = {
    async readFile(url) { events.push(['read', url]); return JSON.stringify(config) },
    async writeFile(...args) { events.push(['write', ...args]) },
    async rename(...args) { events.push(['rename', ...args]) },
    async unlink(...args) { events.push(['unlink', ...args]) },
  }
  const execute = (file, args, opts, callback) => {
    events.push(['exec', file, args, opts])
    const stdin = new EventEmitter()
    stdin.end = (payload, encoding) => {
      events.push(['stdin', payload, encoding])
      callback(error, stdout, 'untrusted stderr')
    }
    return { stdin }
  }
  return { ...createRuntime({ io, execute, observe: row => records.push(row) }), events, io, records }
}

test('Cordis exports, registration and atomic load marker containing only process metadata', async () => {
  assert.equal(name, 'hindsight-dsh-preferences')
  assert.deepEqual(inject, ['agents'])
  assert.deepEqual(plugin, { name, inject, apply })
  const fake = runtime()
  const registered = new Map()
  fake.apply({ on: (key, hook, options) => registered.set(key, { hook, options }) })
  await setImmediate()
  assert.deepEqual([...registered.keys()], ['agent/inbox/inserted', 'agent/inbox/discarded',
    'agent/pre-step', 'session/event', 'agent/disposed'])
  assert.deepEqual(registered.get('agent/pre-step').options, { prepend: true })
  const [read, write, rename] = fake.events
  assert.equal(read[1].href, new URL('../runtime.json', import.meta.url).href)
  assert.equal(write[0], 'write')
  assert.equal(dirname(write[1]), dirname(paths.statusFile))
  assert.notEqual(write[1], paths.statusFile)
  assert.equal(write[3].flag, 'wx')
  const info = JSON.parse(write[2])
  assert.deepEqual(info, { version: 1, pid: process.pid, loadedAt: info.loadedAt })
  assert.ok(Number.isSafeInteger(info.loadedAt) && info.loadedAt > 0)
  assert.deepEqual(rename, ['rename', write[1], paths.statusFile])
  const failed = runtime()
  failed.io.rename = async () => { throw new Error('busy') }
  await failed.markLoaded()
  assert.deepEqual(failed.events.at(-1), ['unlink', failed.events[1][1]])
  const skipped = runtime({ ...paths, statusFile: 'relative.json' })
  await skipped.markLoaded()
  assert.equal(skipped.events.length, 1)
})

test('runs isolated Python with bounded lifetime and sends UTF-8 solely over stdin', async () => {
  const fake = runtime(paths, '{"context":"示例"}')
  const request = { event: 'prompt', prompt: '中文 "$PATH" & *' }
  assert.deepEqual(await fake.invoke(request), { context: '示例' })
  const [, [op, file, args, options], stdin] = fake.events
  assert.equal(op, 'exec')
  assert.equal(file, paths.python)
  assert.deepEqual(args, ['-I', '-B', '-X', 'utf8', paths.script, 'dsh'])
  assert.equal(options.shell, false)
  assert.equal(options.windowsHide, true)
  assert.equal(options.cwd, dirname(paths.script))
  assert.ok(options.signal instanceof AbortSignal)
  assert.ok(options.timeout > 0 && options.timeout <= 3000)
  assert.ok(options.maxBuffer <= 65536)
  assert.deepEqual(stdin, ['stdin', JSON.stringify(request), 'utf8'])
  assert.deepEqual(await runtime().invoke({ event: 'stop' }), {})
})

test('bad runtime, cancelled launch, subprocess error and noisy responses fail closed', async () => {
  for (const config of [null, {}, { ...paths, python: 'python' }, { ...paths, script: 'hook.py' }]) {
    const fake = runtime(config)
    assert.equal(await fake.invoke({ event: 'prompt' }), null)
    assert.equal(fake.events.length, 1)
  }
  const cancelled = runtime()
  assert.equal(await cancelled.invoke({ event: 'prompt' }, AbortSignal.abort()), null)
  assert.equal(cancelled.events.length, 1)
  for (const output of ['', 'log\n{}', '{}{}', 'null', '[]', '{"context":1}', '{"extra":"unexpected"}']) {
    assert.equal(await runtime(paths, output).invoke({ event: 'prompt' }), null)
  }
  const failed = runtime(paths, '{"context":"partial"}', new Error('timeout'))
  assert.equal(await failed.invoke({ event: 'prompt' }), null)
})

function checkRow(row, event, reason, result) {
  assert.ok(Number.isSafeInteger(row.at) && row.at > 0 && row.at <= Date.now())
  assert.ok(Number.isSafeInteger(row.ms) && row.ms >= 0 && row.ms <= 86_400_000)
  assert.deepEqual(row, { at: row.at, event, reason, result, ms: row.ms })
}

test('diagnostics distinguish failures without recording errors, inputs or successful Python events', async () => {
  const ok = runtime()
  await ok.markLoaded()
  await ok.invoke({ event: 'prompt', prompt: 'private-fixture' })
  await ok.invoke({ event: 'stop' })
  assert.equal(ok.records.length, 1)
  checkRow(ok.records[0], 'load', 'loaded', 'ok')
  const bad = runtime({})
  await bad.markLoaded()
  checkRow(bad.records[0], 'load', 'runtime_error', 'error')
  const failure = code => Object.assign(new Error('private-fixture'), { code })
  for (const [fake, reason, signal] of [
    [runtime({}), 'runtime_error'],
    [runtime(paths, '{}', failure('ENOENT')), 'python_error'],
    [runtime(paths, '{}', failure(1)), 'bridge_error'],
    [runtime(paths, 'private-fixture'), 'invalid_reply'],
    [runtime(paths, '{"context":1}'), 'invalid_reply'],
    [runtime(paths, '', failure('ERR_CHILD_PROCESS_STDIO_MAXBUFFER')), 'invalid_reply'],
    [runtime(paths, '', failure('ETIMEDOUT')), 'timeout'],
    [runtime(), 'interrupted', AbortSignal.abort('private-fixture')],
  ]) {
    for (const event of ['prompt', 'stop']) {
      assert.equal(await fake.invoke({ event, prompt: 'private-fixture' }, signal), null)
      checkRow(fake.records.pop(), event, reason, signal ? 'skipped' : 'error')
    }
    assert.equal(fake.records.length, 0)
  }
  await bad.invoke({ event: 'private-fixture' })
  assert.equal(bad.records.length, 1)
  const broken = createRuntime({ io: bad.io, observe: async () => { throw new Error('busy') } })
  assert.equal(await broken.invoke({ event: 'stop' }), null)
})

test('oversize, cancellation, failures and disposal produce one diagnostic and never call stop', async () => {
  const fake = runtime()
  const events = new Map()
  fake.apply({ on: (key, fn) => events.set(key, fn) })
  await setImmediate()
  fake.records.length = 0
  for (const kind of ['oversize', 'before', 'error', 'interrupted', 'cancel', 'dispose', 'uncommitted']) {
    const agent = desktop({ id: 'private-session' })
    const message = user('private-rpc', kind === 'oversize' ? '中'.repeat(21846) : 'private-fixture')
    const messages = [message]
    const ctl = new AbortController()
    if (kind === 'before') ctl.abort()
    events.get('agent/inbox/inserted')({ agent, message })
    const decision = { kind: 'enter', messages }
    const result = await events.get('agent/pre-step')({ agent, messages, step: 1, turn: 1,
      signal: ctl.signal }, async () => decision)
    assert.equal(result, decision)
    const emit = (type, data) => events.get('session/event')(agent.session, { type, data })
    if (kind !== 'uncommitted') await emit('user/message', message)
    if (kind === 'cancel') ctl.abort()
    if (kind === 'dispose') events.get('agent/disposed')({ agent })
    await emit('turn/end', { turn: 1, reason: { kind: ['error', 'interrupted'].includes(kind) ? kind : 'completed' } })
    events.get('agent/disposed')({ agent })
    assert.equal(fake.records.length, 1)
    checkRow(fake.records.pop(), ['oversize', 'before'].includes(kind) ? 'prompt' : 'stop',
      kind === 'oversize' ? 'too_large' : 'interrupted', 'skipped')
  }
  const requests = fake.events.filter(([type]) => type === 'stdin').map(([, json]) => JSON.parse(json).event)
  assert.deepEqual(requests, Array(5).fill('prompt'))
})

// Exercise real writes from a child with an isolated home. Its intentionally
// missing Python executable is never resolved via PATH or the user's profile.
async function installed(t) {
  const base = await fs.realpath(tmpdir())
  const home = await fs.mkdtemp(join(base, 'dsh-bridge-'))
  t.after(async () => {
    assert.equal(dirname(home), base)
    assert.equal(await fs.realpath(home), home)
    await fs.rm(home, { recursive: true, force: true })
  })
  const release = join(home, '.hindsight', 'dsh-preferences', 'releases', 'ab'.repeat(10))
  const folder = join(home, '.hindsight', 'personal-prefs', 'dsh')
  const root = join(home, 'web')
  const target = join(root, 'node_modules/@vectorize-io/hindsight-control-plane/standalone/.next/static/dsh-preferences/bridge.json')
  const log = join(folder, 'bridge.jsonl')
  const config = join(folder, 'dashboard.json')
  await fs.mkdir(join(release, 'dsh_prefs'), { recursive: true })
  await fs.copyFile(new URL('../plugin.mjs', import.meta.url), join(release, 'plugin.mjs'))
  const settings = { python: join(home, 'missing-private-interpreter'), apiPort: 4321,
    script: join(release, 'dsh_prefs', 'hook.py'), statusFile: join(release, 'status.json') }
  await fs.writeFile(join(release, 'runtime.json'), JSON.stringify(settings))
  const env = { HOME: home, USERPROFILE: home, TEMP: home, TMP: home, TMPDIR: home }
  for (const key of ['SystemRoot', 'WINDIR', 'SystemDrive']) if (process.env[key]) env[key] = process.env[key]
  async function run(code, cwd = release) {
    const script = ["import assert from 'node:assert/strict'", "import { homedir } from 'node:os'",
      "import { createRuntime } from './plugin.mjs'", "assert.equal(homedir(), process.env.HOME)",
      'const runtime = createRuntime()', code].join('\n')
    const result = await promisify(execFile)(process.execPath, ['--input-type=module', '--eval', script],
      { cwd, env, timeout: 10000, windowsHide: true })
    assert.equal(result.stdout + result.stderr, '')
  }
  return { home, release, folder, settings, log, config, root, target, run }
}

test('installed bridge rotates complete rows and only publishes to an existing dashboard marker', async t => {
  const { folder, settings, log, config, root, target, run } = await installed(t)
  await run('await runtime.markLoaded()')
  const read = async path => JSON.parse(await fs.readFile(path, 'utf8'))
  checkRow(await read(log), 'load', 'loaded', 'ok')
  const marker = await read(settings.statusFile)
  assert.deepEqual(marker, { version: 1, pid: marker.pid, loadedAt: marker.loadedAt })
  await fs.mkdir(dirname(target), { recursive: true })
  await fs.writeFile(config, JSON.stringify({ root }))
  await run("await runtime.invoke({ event: 'stop' })")
  await assert.rejects(fs.access(target), { code: 'ENOENT' })
  await fs.writeFile(target, '{}')
  const line = JSON.stringify({ at: 1, event: 'load', reason: 'loaded', result: 'ok', ms: 0 }) + '\n'
  await fs.writeFile(log, line.repeat(Math.floor(65536 / line.length)))
  await run("await Promise.all([0,1,2].map(() => runtime.invoke({ event: 'prompt', prompt: 'private-fixture' })))")
  const content = await fs.readFile(log, 'utf8')
  assert.ok(Buffer.byteLength(content) <= 65536 && content.endsWith('\n'))
  const rows = content.trimEnd().split('\n').map(line => JSON.parse(line))
  assert.ok(rows.length > 3)
  for (const row of rows.slice(-3)) checkRow(row, 'prompt', 'python_error', 'error')
  const { at, event, result, ms } = rows.at(-1)
  assert.deepEqual(await read(target), { at, event, result, ms, label: '无法启动 Python' })
  assert.deepEqual(await read(settings.statusFile), marker)
  assert.deepEqual((await fs.readdir(folder)).sort(), ['bridge.jsonl', 'dashboard.json'])
  assert.deepEqual(await fs.readdir(dirname(target)), ['bridge.json'])
  await fs.writeFile(log, 'private-fixture\n{"event":"stop","reason":"private-fixture"}\n' + line)
  await fs.writeFile(target, '{"unrelated":true}')
  await run('await runtime.markLoaded()')
  const clean = await fs.readFile(log, 'utf8')
  assert.deepEqual(JSON.parse(clean.split('\n')[0]), JSON.parse(line))
  assert.equal(clean.includes('private-fixture'), false)
  assert.deepEqual(await read(target), { unrelated: true })
})

test('source, redirected paths, invalid runtime and unrelated files stay isolated', async t => {
  const { home, release, folder, log, config, root, target, run } = await installed(t)
  await fs.copyFile(join(release, 'plugin.mjs'), join(home, 'plugin.mjs'))
  await fs.copyFile(join(release, 'runtime.json'), join(home, 'runtime.json'))
  await run('await runtime.markLoaded()', home)
  await assert.rejects(fs.access(join(release, 'status.json')), { code: 'ENOENT' })
  await assert.rejects(fs.access(folder), { code: 'ENOENT' })
  await fs.writeFile(join(release, 'runtime.json'), '{private-fixture')
  await fs.mkdir(folder, { recursive: true })
  await fs.mkdir(dirname(target), { recursive: true })
  await fs.writeFile(config, JSON.stringify({ root }))
  const other = join(home, 'untouched')
  await fs.writeFile(other, '{}')
  await fs.link(other, target)
  await run('await runtime.markLoaded()')
  checkRow(JSON.parse(await fs.readFile(log, 'utf8')), 'load', 'runtime_error', 'error')
  assert.equal(await fs.readFile(target, 'utf8'), '{}')
  await fs.unlink(log)
  await fs.link(other, log)
  await run("assert.equal(await runtime.invoke({ event: 'stop' }), null)")
  assert.equal(await fs.readFile(log, 'utf8'), '{}')
  assert.equal(await fs.readFile(other, 'utf8'), '{}')
})
