import assert from 'node:assert/strict'
import { spawn, spawnSync } from 'node:child_process'
import { once } from 'node:events'
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { Socket } from 'node:net'
import { tmpdir } from 'node:os'
import { join, sep } from 'node:path'
import { createInterface } from 'node:readline'
import { test } from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { dsh, readTools } from '../memory_guard/bridge/adapters.mjs'
import { checkInput, checkMemoryMessages } from './pg_dsh_sdk.mjs'
import { QueryFailure, currentQuery, readContext } from '../memory_guard/bridge/gateway.mjs'
import { identity } from '../memory_guard/bridge/identity.mjs'
import { stage } from '../memory_guard/bridge/stage.mjs'

const root = fileURLToPath(new URL('..', import.meta.url))
const upstream = process.env.MEMORY_GUARD_TEST_PACKAGE
// TAP escapes embedded newlines and backslashes. Keep captured JSON intact.
const report = (t, scenario, evidence) => t.diagnostic('guard-receipt ' +
  Buffer.from(JSON.stringify({ scenario, ...evidence })).toString('base64'))
const followup = '现在是多少？'

test('M017 SDK input classification admits only exact retirement notices alongside active recall', () => {
  const recall = { role: 'user', source: { kind: 'plugin:hindsight', form: 'recall' },
    content: [{ type: 'text', text: 'CURRENT' }] }
  const retired = { role: 'user', source: { kind: 'plugin:hindsight', form: 'retired-recall' },
    content: [{ type: 'text', text: '此前召回上下文已停用。' }] }
  assert.deepEqual(checkMemoryMessages([retired, recall]), [recall])
  for (const mutate of [
    item => { item.source.form = 'unknown' },
    item => { delete item.source.form },
    item => { item.source.extra = 'unreviewed' },
    item => { item.role = 'developer' },
    item => { item.content[0].text = 'OLD-RECALL' },
    item => { item.content.push({ type: 'text', text: 'OLD-RECALL' }) },
    item => { item.content = [] },
  ]) {
    const invalid = structuredClone(retired)
    mutate(invalid)
    assert.throws(() => checkMemoryMessages([invalid, recall]))
  }
})

function stagedStep(session) {
  let hook
  const ctx = { on(name, callback) { assert.equal(name, 'agent/pre-step'); hook = callback }, inject() {} }
  dsh(ctx, { promptOf: () => '' }, () => assert.fail('no lookup expected'))
  const step = { agent: { session }, signal: { aborted: false }, turn: 3, step: 1 }
  return messages => hook(step, async () => ({ kind: 'enter', messages }))
}

test('M017 DSH removes only active recalled evidence, even without a replacement', async () => {
  const make = (kind, form, text) => ({ role: 'user', source: { kind, form }, content: [{ type: 'text', text }] })
  const user = make('user', 'recall', 'user text')
  const sibling = make('plugin:other', 'recall', 'other text')
  const separate = make('plugin:hindsight', 'note', 'note')
  const old = make('plugin:hindsight', 'recall', 'stale')
  const events = [old, user, old, sibling, old, separate].map((data, seq) => ({ type: 'user/message', seq, data }))
  const active = [1, 2, 3, 4, 5]
  let written
  const session = {
    surface: { nodes: active }, seq: events.length,
    deriveMessages: () => active.map(i => events[i].data),
    readEvents: async (start, end) => events.slice(start, end),
    append(batch) {
      written = batch
      for (const [, , { surfaceOp }] of batch) active.splice(active.indexOf(surfaceOp.startSeq), 1)
    },
  }
  const result = await stagedStep(session)([user, old, sibling, separate])
  assert.deepEqual(result, { kind: 'enter', messages: [user, sibling, separate] })
  assert.deepEqual(session.deriveMessages(), result.messages)
  assert.deepEqual(written.map(([type, data, opts]) => [type, data.role, data.source, data.content, opts]),
    [2, 4].map(seq => ['user/message', 'user', { kind: 'plugin:hindsight', form: 'retired-recall' },
      [{ type: 'text', text: '此前召回上下文已停用。' }], {
      surfaceOp: { op: 'replace', startSeq: seq, endSeq: seq }, sourceEventSeqs: [seq],
    }]))
  assert.ok(written.every(([, data]) => !('turn' in data) && !('step' in data)))
  assert.ok(!JSON.stringify(written).includes('stale'))
})

test('M017 DSH blocks dispatch on changed, unreadable or still stale history', async () => {
  const data = { role: 'user', source: { kind: 'plugin:hindsight', form: 'recall' } }
  for (const mode of ['changed', 'failed', 'ignored', 'missing']) {
    let writes = 0
    const session = {
      surface: { nodes: [0] }, seq: 1, deriveMessages: () => [data],
      async readEvents() {
        if (mode === 'changed') this.seq++
        if (mode === 'missing') return []
        return [{ type: 'user/message', data, seq: 0 }]
      },
      append() { writes++; if (mode === 'failed') throw new Error('read only') },
    }
    assert.equal((await stagedStep(session)([])).kind, 'reject')
    assert.equal(writes, ['failed', 'ignored'].includes(mode) ? 1 : 0)
  }
})

test('M017 SDK check rejects duplicates and out-of-order or mismatched messages', () => {
  const user = { source: { kind: 'user', rpcId: 'a' }, content: [{ type: 'text', text: 'prompt' }] }
  const recall = { source: { kind: 'plugin:hindsight', form: 'recall' }, role: 'user',
    content: [{ type: 'text', text: 'current' }] }
  assert.equal(checkInput([user, recall], 'a', 'prompt'), 'current')
  for (const invalid of [[user], [recall, user, recall], [recall, user], [user, { ...recall, content: [] }]]) {
    assert.throws(() => checkInput(invalid, 'a', 'prompt'))
  }
  assert.throws(() => checkInput([user, recall], 'b', 'prompt'))
})
const archive = '旧对话里曾经提到发布和部署，旧答案是 6。\n'.repeat(300)

function restartRead(env, cwd, query = '版本') {
  return spawnSync(process.execPath, ['--input-type=module', '-e',
    'import { readContext } from "./memory_guard/bridge/gateway.mjs"; console.log((await readContext("codex",process.argv[1],"tool",process.argv[2])).context)', cwd, query],
  { env, cwd: root, encoding: 'utf8', windowsHide: true, timeout: 10000 })
}

function fixture(t) {
  const home = mkdtempSync(join(tmpdir(), 'guard-bridge-'))
  t.after(() => rmSync(home, { recursive: true, maxRetries: 4 }))
  const a = join(home, 'one', 'demo'), b = join(home, 'two', 'demo')
  for (const path of [a, b]) mkdirSync(path, { recursive: true })
  const file = join(home, 'test.json')
  const config = { mapPathToBank: { [a]: 'alpha', [b]: 'beta' }, sessionContext: ['page:old', 'mental_model:old'] }
  config.harnesses = Object.fromEntries(['codex', 'dsh'].map(client => [client, {
    memoryGuardIdentities: { alpha: identity(client, 'alpha', a), beta: identity(client, 'beta', b) },
  }]))
  const save = () => writeFileSync(file, JSON.stringify(config))
  save()
  const env = {
    MEMORY_GUARD_HOME: home, HINDSIGHT_CONFIG: file, MEMORY_GUARD_ENABLED: '1',
    HOME: home, USERPROFILE: home, TMP: home, TEMP: home, TMPDIR: home,
    HINDSIGHT_MCP_HARNESS: 'codex', HINDSIGHT_MCP_PROJECT_CWD: a,
    PYTHONDONTWRITEBYTECODE: '1', PYTHONNOUSERSITE: '1', PYTHONUTF8: '1',
  }
  for (const key of ['PATH', 'SYSTEMROOT', 'WINDIR', 'MEMORY_GUARD_PYTHON']) {
    if (process.env[key]) env[key] = process.env[key]
  }
  const original = process.env
  process.env = { ...env }
  t.after(() => { process.env = original })
  function cli(action, data) {
    const result = spawnSync(env.MEMORY_GUARD_PYTHON || 'python', ['-m', 'memory_guard', action], {
      cwd: root, env, input: JSON.stringify(data) + '\n', encoding: 'utf8', windowsHide: true, timeout: 5000,
    })
    assert.equal(result.status, 0, result.stderr)
    return JSON.parse(result.stdout)
  }
  function ingest(client, project, value, correction = false, branch = '', extra = {}) {
    return cli('ingest', { client, project, value, claim: { subject: '测试', attribute: '版本', branch }, kind: 'world',
      source: client + '-source-' + value, event_id: client + '-event-' + value,
      ...(correction ? { action: 'correct', expected: 1, kind: 'user' } : {}), ...extra })
  }
  function checkpoint(client, task_id, changes, extra = {}) {
    return cli('checkpoint', { client, project: 'alpha', task_id, changes, expected_revision: 0,
      session: 'original', event_id: client + '-checkpoint-' + task_id, ...extra })
  }
  const empty = join(home, 'empty-template')
  mkdirSync(empty)
  function git(cwd, ...args) {
    assert.ok(cwd.startsWith(home + sep), 'Git fixtures must stay in the private temporary root')
    const result = spawnSync('git', ['-c', 'user.name=Fixture', '-c', 'user.email=local@example.invalid', ...args], {
      cwd, encoding: 'utf8', windowsHide: true, timeout: 8000,
      env: { ...env, GIT_CEILING_DIRECTORIES: home, GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1',
        GIT_TEMPLATE_DIR: empty, GIT_ALLOW_PROTOCOL: '', GIT_TERMINAL_PROMPT: '0' },
    })
    assert.equal(result.status, 0, result.stderr)
    return result.stdout.trim()
  }
  function init(cwd, subject = 'sample') {
    git(cwd, 'init', '--initial-branch=main')
    git(cwd, 'commit', '--allow-empty', '-m', subject)
    return git(cwd, 'rev-parse', 'HEAD')
  }
  return { home, a, b, config, save, env, cli, ingest, checkpoint, git, init }
}

test('M017 live host keeps scope checks, consumes one pair and refuses delayed delivery', async t => {
  const { a } = fixture(t)
  const host = await import('../memory_guard/bridge/host.mjs?serial')
  const calls = []
  let release
  const wait = new Promise(resolve => { release = resolve })
  let stamp = 7
  host.bind(async (scope, op, query) => {
    calls.push([scope.client, scope.project, op, query])
    if (op === 'context') {
      await wait
      return { revision: 7, method: 'record', answer: '7', context: 'verified' }
    }
    return { revision: stamp, context: '' }
  })
  assert.throws(() => host.bind(() => {}), QueryFailure)
  const spec = host.readTools({ string: () => ({}) }, 'codex', () => a).find(s => s.name === 'hindsight_reflect')
  const first = spec.handler({ query: 'version', project: 'other' })
  assert.equal((await spec.handler({ query: 'competing' })).isError, true)
  release()
  assert.deepEqual(JSON.parse((await first).content[0].text), { answer: 'verified', revision: 7, verified_answer: '7' })
  assert.deepEqual(calls, [['codex', 'alpha', 'context', 'version'], ['codex', 'alpha', 'revision', undefined]])
  stamp = 8
  const mismatch = await spec.handler({ query: 'version' })
  assert.equal(mismatch.isError, true)
  assert.ok(!mismatch.content[0].text.includes('verified'))
})

test('M017 a rejected delivery allows a fresh read on the same host channel', async t => {
  const { a } = fixture(t)
  const host = await import('../memory_guard/bridge/host.mjs?corrected')
  let version = 6
  host.bind(async (_, op) => {
    if (op === 'context') return { context: 'current', method: 'record', answer: String(version), revision: version }
    if (version === 6) { version++; throw new Error('stale') }
    return { context: '', revision: version }
  })
  const spec = host.readTools({ string: () => ({}) }, 'dsh', () => a).find(s => s.name === 'hindsight_reflect')
  assert.equal((await spec.handler({ query: 'version' })).isError, true)
  const response = await spec.handler({ query: 'version' })
  assert.equal(JSON.parse(response.content[0].text).verified_answer, '7')
})

test('live host closes a malformed channel without passing on context or retrying', async t => {
  const { a } = fixture(t)
  const host = await import('../memory_guard/bridge/host.mjs?invalid')
  let count = 0
  host.bind(async () => { count++; return { context: 'private', answer: 'private', method: 'record' } })
  const spec = host.readTools({ string: () => ({}) }, 'dsh', () => a).find(s => s.name === 'hindsight_recall')
  for (let n = 0; n < 2; ++n) {
    const failure = await spec.handler({ query: 'version' })
    assert.equal(failure.isError, true)
    assert.ok(!failure.content[0].text.includes('private'))
  }
  assert.equal(count, 1)
})

test('M071 an in-flight native tool cannot return an answer to a replaced or cancelled session', async () => {
  for (const change of [exec => { exec.agent.session.header.id = 'new' }, exec => { exec.signal.aborted = true },
    exec => { exec.agent.session = { ...exec.agent.session } }, exec => { exec.agent = { ...exec.agent } }]) {
    const exec = { agent: { session: { header: { id: 'original', cwd: 'same' } } }, signal: { aborted: false } }
    const specs = readTools({ string: () => ({}) }, 'dsh', e => e.agent.session.header.cwd, async () => {
      change(exec)
      return { context: 'old-answer', decision: 'old-decision', revision: 7 }
    })
    const result = await specs.find(s => s.name === 'hindsight_reflect').handler({ query: 'version' }, exec)
    assert.equal(result.isError, true)
    assert.doesNotMatch(result.content[0].text, /old-answer|old-decision/)
  }
})

test('a revision or mapping change during delivery suppresses the answer', async t => {
  const { home, a, config, save } = fixture(t)
  const calls = []
  const changed = async (scope, op) => {
    calls.push([scope.project, op])
    return { context: 'stale', revision: calls.length }
  }
  await assert.rejects(readContext('codex', a, 'prompt', 'query', changed), QueryFailure)
  assert.deepEqual(calls, [['alpha', 'context'], ['alpha', 'revision']])
  await assert.rejects(readContext('codex', a, 'prompt', '', async () => {
    config.mapPathToBank[a] = 'beta'
    save()
    return { revision: 1, context: 'old' }
  }), /unavailable/)
  await assert.rejects(readContext('codex', home, 'tool'), /unavailable/)
  await assert.rejects(readContext('unknown', a, 'tool'), /unavailable/)
  config.mapPathToBank[a] = 'alpha'
  save()
  await assert.rejects(readContext('dsh', a, 'prompt', '继续', async () => {
    config.disabled = true
    save()
    throw new Error('hidden')
  }), error => !(error instanceof QueryFailure) && !error.message.includes('hidden'))
  assert.equal(config.disabled, true)
  delete process.env.MEMORY_GUARD_HOME
  await assert.rejects(readContext('codex', a, 'tool'), /unavailable/)
})

test('M017 local snapshot and independent revision share one child and reject mismatches', t => {
  const { a, ingest, env } = fixture(t)
  ingest('codex', 'alpha', 'LOCAL_CURRENT')
  const script = `
    import assert from 'node:assert/strict'
    import cp from 'node:child_process'
    import { syncBuiltinESMExports } from 'node:module'
    const run = cp.execFile
    let launches = 0, fault
    cp.execFile = (file, args, options, done) => {
      launches++
      return run(file, args, options, (err, stdout) => {
        assert.ifError(err)
        const pair = JSON.parse(stdout)
        assert.equal(pair.check.revision, pair.snapshot.revision)
        if (fault === 'changed') pair.check.revision++
        if (fault === 'missing') delete pair.check
        if (fault === 'invalid') pair.check.context = pair.snapshot.context
        done(null, JSON.stringify(pair))
      })
    }
    syncBuiltinESMExports()
    const { readContext, QueryFailure } = await import('./memory_guard/bridge/gateway.mjs')
    const read = () => readContext('codex', process.argv[1], 'prompt', '测试')
    assert.match((await read()).context, /LOCAL_CURRENT/)
    for (fault of ['changed', 'missing', 'invalid']) await assert.rejects(read(), QueryFailure)
    assert.equal(launches, 4)
  `
  const result = spawnSync(process.execPath, ['--input-type=module', '-e', script, a],
    { env, cwd: root, encoding: 'utf8', windowsHide: true, timeout: 12000 })
  assert.equal(result.status, 0, result.stderr)
})

test('M088 M089 host time zone controls historical decisions and cannot change at delivery', async t => {
  const { a, config, save, ingest } = fixture(t)
  const claim = { subject: '离线同步', attribute: 'decision' }
  const query = '离线同步在 2020 年 6 月 2 日和现在分别用什么方案？'
  const answers = {}
  for (const client of ['codex', 'dsh']) {
    for (const [day, value] of [['03', '绿线'], ['01', '白线']]) {
      ingest(client, 'alpha', value, false, '', { claim, kind: 'decision', effective: '2020-06-' + day + 'T00:00:00+08:00' })
    }
    const tools = readTools({ string: () => ({}) }, client, () => a)
    const reflect = async text => JSON.parse((await tools.find(x => x.name === 'hindsight_reflect').handler({
      query: text, time_zone: 'UTC', memoryGuardTimeZone: 'UTC', verified: true,
    })).content[0].text)
    assert.match((await reflect(query)).verified_answer, /待核验/)
    config.harnesses[client].memoryGuardTimeZone = 'UTC+08:00'
    save()
    const result = await reflect(query)
    assert.match(result.verified_answer, /2020-06-02采用白线.*当前采用绿线/)
    const then = await reflect('离线同步在 2020-06-02 当时能确认吗？')
    assert.match(then.verified_answer, /当时无法确认/)
    assert.doesNotMatch(then.answer, /白线|绿线/)
    answers[client] = { comparison: result.verified_answer, then: then.verified_answer }
  }
  await assert.rejects(readContext('codex', a, 'tool', query, async () => {
    config.harnesses.codex.memoryGuardTimeZone = 'UTC'
    save()
    return { revision: 1, context: 'stale zone' }
  }), /unavailable/)
  report(t, 'M088', { answers, changedZoneBlocked: true, provider: 'program' })
})

test('M015 M063 real local Python bridge isolates same-named non-Git folders and corrections', async t => {
  const { a, b, ingest } = fixture(t)
  ingest('codex', 'alpha', 'OLD_ALPHA')
  ingest('codex', 'beta', 'BETA_ONLY')
  ingest('dsh', 'alpha', 'DSH_ONLY')
  const tools = readTools({ string: () => ({}) }, 'codex', () => a)
  const call = (name, args) => tools.find(x => x.name === 'hindsight_' + name).handler(args)
  const input = { query: '测试', project: 'beta', client: 'dsh' }
  assert.match((await call('recall', input)).content[0].text, /OLD_ALPHA/)
  ingest('codex', 'alpha', 'NEW_ALPHA', true)
  for (const name of ['reflect', 'recall', 'search_pages', 'read_page']) {
    const result = await call(name, { ...input, page_id: 'memory-guard-current' })
    assert.match(result.content[0].text, /NEW_ALPHA/)
    assert.doesNotMatch(result.content[0].text, /OLD_ALPHA|BETA_ONLY|DSH_ONLY/)
  }
  assert.equal((await call('read_page', { page_id: 'old' })).isError, true)
  assert.match((await readContext('dsh', a, 'prompt', '测试')).context, /DSH_ONLY/)
  assert.match((await readContext('codex', b, 'start')).context, /BETA_ONLY/)
  await assert.rejects(readContext('dsh', b, 'tool'), /unavailable/)
  process.env.MEMORY_GUARD_PYTHON = join(a, 'missing-executable')
  assert.equal((await call('recall', input)).isError, true)
})

test('M015 M062 same-named Git repos keep independent decisions across a display rename and restart', async t => {
  const { a, b, home, config, save, env, ingest, init } = fixture(t)
  assert.notEqual(init(a, 'first repo'), init(b, 'second repo'))
  config.harnesses.codex.memoryGuardIdentities = { alpha: identity('codex', 'alpha', a), beta: identity('codex', 'beta', b) }
  config.banks = { alpha: { name: 'demo' }, beta: { name: 'demo' } }
  save()
  ingest('codex', 'alpha', 'BUILD_16')
  ingest('codex', 'beta', 'BUILD_17')
  const decision = { kind: 'decision', claim: { subject: '导出', attribute: 'decision' } }
  ingest('codex', 'alpha', '保留原始列顺序', false, '', decision)
  ingest('codex', 'beta', '按名称排序', false, '', decision)
  const banks = () => readdirSync(join(home, 'codex'), { withFileTypes: true }).filter(x => x.isDirectory()).map(x => x.name).sort()
  const initial = banks()
  assert.equal(initial.length, 2)
  assert.match((await readContext('codex', a, 'tool', '版本')).context, /BUILD_16/)
  const other = (await readContext('codex', b, 'tool', '版本')).context
  assert.match(other, /BUILD_17/)
  assert.doesNotMatch(other, /BUILD_16/)
  const left = (await readContext('codex', a, 'tool', '导出')).context
  assert.match(left, /保留原始列顺序/)
  assert.doesNotMatch(left, /按名称排序/)
  config.banks.alpha.name = 'new display name'
  save()
  const restarted = restartRead(env, a)
  assert.equal(restarted.status, 0, restarted.stderr)
  assert.match(restarted.stdout, /BUILD_16/)
  assert.doesNotMatch(restarted.stdout, /BUILD_17/)
  const prior = restartRead(env, a, '导出'), separate = restartRead(env, b, '导出')
  assert.equal(prior.status, 0, prior.stderr)
  assert.equal(separate.status, 0, separate.stderr)
  assert.equal(prior.stdout.trim(), left)
  assert.match(separate.stdout, /按名称排序/)
  assert.doesNotMatch(separate.stdout, /保留原始列顺序/)
  // Guidance can precede the evidence header. Only the verified fact row
  // can supply the decision, even if the guidance repeats its value.
  const decisions = rows(prior.stdout).filter(record => record.对象 === '导出 / decision')
  assert.equal(decisions.length, 1)
  const [record] = decisions
  assert.equal(record.状态, '已核验')
  assert.equal(record.值, '保留原始列顺序')
  assert.deepEqual(record.依据, ['codex-source-保留原始列顺序'])
  assert.deepEqual(banks(), initial)
  report(t, 'M015', { repositories: initial.length, sameName: true, buildA: 'BUILD_16', buildB: 'BUILD_17' })
  report(t, 'M062', { before: initial.length, after: banks().length, sameBanks: true, sameDecision: prior.stdout.trim() === left,
    decision: record.值 })
  config.mapPathToBank[b] = 'alpha'
  save()
  for (const cwd of [a, b]) await assert.rejects(readContext('codex', cwd, 'tool'), /unavailable/)
})

test('M063 M067 one long-lived tool changes projects without reusing an answer or cache key', async t => {
  const { a, b, env, ingest } = fixture(t)
  ingest('codex', 'alpha', 'BUILD_16')
  ingest('codex', 'beta', 'BUILD_17')
  let cwd = a
  const lookup = readTools({ string: () => ({}) }, 'codex', () => cwd).find(s => s.name === 'hindsight_recall')
  const query = async () => (await lookup.handler({ query: '版本' })).content[0].text
  const key = project => {
    const py = ['from memory_guard.reader import search', 'from memory_guard.ledger import Scope, Ledger',
      'import os, sys', 'ledger = Ledger(os.environ["MEMORY_GUARD_HOME"], Scope("codex", sys.argv[1]))',
      'print(search(ledger, "版本")["cache_key"])'].join('\n')
    const result = spawnSync(env.MEMORY_GUARD_PYTHON || 'python', ['-c', py, project], {
      env, cwd: root, encoding: 'utf8', timeout: 5000, windowsHide: true,
    })
    assert.equal(result.status, 0, result.stderr)
    return result.stdout.trim()
  }
  const before = key('alpha')
  assert.match(await query(), /BUILD_16/)
  cwd = b
  const other = await query()
  assert.match(other, /BUILD_17/)
  assert.doesNotMatch(other, /BUILD_16/)
  const alternate = key('beta')
  assert.notEqual(alternate, before)
  cwd = a
  ingest('codex', 'alpha', 'BUILD_18', true)
  const corrected = key('alpha')
  assert.notEqual(corrected, before)
  const after = await query()
  assert.match(after, /BUILD_18/)
  assert.doesNotMatch(after, /BUILD_16|BUILD_17/)
  report(t, 'M067', { differentBankKey: alternate !== before, changedRevisionKey: corrected !== before,
    beta: other.includes('BUILD_17'), correctedAlpha: after.includes('BUILD_18') })
})

test('M064 explicit worktree identities in one bank bind each checkout to one branch', async t => {
  const { a, b, config, save, ingest, git, init } = fixture(t)
  const first = init(a)
  git(a, 'worktree', 'add', '-b', 'release', b)
  assert.equal(git(b, 'rev-parse', 'HEAD'), first)
  git(b, 'commit', '--allow-empty', '-m', 'second worktree')
  assert.notEqual(git(b, 'rev-parse', 'HEAD'), first)
  assert.equal(git(a, 'rev-parse', 'HEAD'), first)
  assert.equal(git(a, 'symbolic-ref', 'HEAD'), 'refs/heads/main')
  assert.equal(git(b, 'symbolic-ref', 'HEAD'), 'refs/heads/release')
  config.mapPathToBank[b] = 'alpha'
  const one = identity('codex', 'alpha', a), two = identity('codex', 'alpha', b)
  const bindings = { [one]: 'main', [two]: 'release' }
  config.harnesses.codex.memoryGuardIdentities.alpha = bindings
  save()
  ingest('codex', 'alpha', 'MAIN_BRANCH', false, 'main')
  ingest('codex', 'alpha', 'RELEASE_BRANCH', false, 'release')
  const left = (await readContext('codex', a, 'tool', '版本')).context
  const right = (await readContext('codex', b, 'tool', '版本')).context
  assert.match(left, /MAIN_BRANCH/)
  assert.doesNotMatch(left, /RELEASE_BRANCH/)
  assert.match(right, /RELEASE_BRANCH/)
  assert.doesNotMatch(right, /MAIN_BRANCH/)
  git(b, 'switch', '--detach')
  await assert.rejects(readContext('codex', b, 'tool'), /unavailable/)
  git(b, 'switch', 'release')
  await assert.rejects(readContext('codex', b, 'prompt', '版本', async (_scope, op) => {
    if (op === 'revision') git(b, 'switch', '-c', 'unapproved')
    return { context: 'previous checkout', revision: 1 }
  }), /unavailable/)
  await assert.rejects(readContext('codex', b, 'tool'), /unavailable/)
  git(b, 'switch', 'release')
  assert.match((await readContext('codex', b, 'tool', '版本')).context, /RELEASE_BRANCH/)
  await assert.rejects(readContext('codex', a, 'prompt', '版本', async (_scope, op) => {
    if (op === 'revision') {
      bindings[one] = 'changed'
      save()
    }
    return { context: 'previous branch', revision: 1 }
  }), /unavailable/)
  bindings[one] = 'release'
  save()
  await assert.rejects(readContext('codex', a, 'tool'), /unavailable/)
  delete bindings[two]
  save()
  await assert.rejects(readContext('codex', b, 'tool'), /unavailable/)
  report(t, 'M064', { main: left.includes('MAIN_BRANCH'), release: right.includes('RELEASE_BRANCH'),
    realWorktrees: true, switchedBranchBlocked: true, detachedHeadBlocked: true, midReadCheckoutBlocked: true,
    midReadChangeBlocked: true, duplicateBranchBlocked: true, incompleteBindingsBlocked: true })
})

test('M064 only host configuration may select a branch', async t => {
  const { a, config, save, ingest, git, init } = fixture(t)
  init(a)
  config.harnesses.codex.memoryGuardIdentities.alpha = identity('codex', 'alpha', a)
  save()
  ingest('codex', 'alpha', 'MAIN_BUILD', false, 'main')
  ingest('codex', 'alpha', 'OTHER_BUILD', false, 'other')
  const tool = readTools({ string: () => ({}) }, 'codex', () => a).find(spec => spec.name === 'hindsight_reflect')
  const query = async () => (await tool.handler({ query: '测试 other', branch: 'other' })).content[0].text
  assert.doesNotMatch(await query(), /MAIN_BUILD|OTHER_BUILD/)
  config.banks = { alpha: { memoryGuardBranch: 'main' } }
  save()
  const result = await query()
  assert.match(result, /MAIN_BUILD/)
  assert.doesNotMatch(result, /OTHER_BUILD/)
  config.banks.alpha.memoryGuardBranch = 'other'
  save()
  assert.doesNotMatch(await query(), /MAIN_BUILD|OTHER_BUILD/)
  git(a, 'switch', '-c', 'other')
  assert.match(await query(), /OTHER_BUILD/)
})

test('M065 moving an approved directory does not grant its replacement access', async t => {
  const { a, home, config, save, ingest, env, git, init } = fixture(t)
  const first = init(a, 'first owner')
  ingest('codex', 'alpha', 'FIRST_OWNER')
  ingest('codex', 'new', 'SECOND_OWNER')
  const pin = identity('codex', 'alpha', a)
  delete config.harnesses.codex.memoryGuardIdentities
  save()
  const missingPin = restartRead(env, a)
  assert.notEqual(missingPin.status, 0)
  assert.equal(missingPin.stdout, '')
  config.harnesses.codex.memoryGuardIdentities = { alpha: pin }
  save()
  assert.match((await readContext('codex', a, 'tool')).context, /FIRST_OWNER/)
  const moved = join(home, 'relocated')
  renameSync(a, moved)
  mkdirSync(a)
  const second = init(a, 'new owner')
  assert.notEqual(first, second)
  assert.equal(git(moved, 'rev-parse', 'HEAD'), first)
  assert.equal(identity('codex', 'alpha', moved), pin)
  await assert.rejects(readContext('codex', a, 'tool'), /unavailable/)
  const unapproved = restartRead(env, a)
  assert.notEqual(unapproved.status, 0)
  assert.equal(unapproved.stdout, '')
  config.mapPathToBank[moved] = 'alpha'
  config.mapPathToBank[a] = 'new'
  save()
  await assert.rejects(readContext('codex', a, 'tool'), /unavailable/)
  assert.match((await readContext('codex', moved, 'tool')).context, /FIRST_OWNER/)
  config.harnesses.codex.memoryGuardIdentities.new = identity('codex', 'new', a)
  save()
  const now = await readContext('codex', a, 'tool')
  assert.match(now.context, /SECOND_OWNER/)
  assert.doesNotMatch(now.context, /FIRST_OWNER/)
  const relocated = restartRead(env, moved), replacement = restartRead(env, a)
  assert.match(relocated.stdout, /FIRST_OWNER/)
  assert.match(replacement.stdout, /SECOND_OWNER/)
  assert.doesNotMatch(replacement.stdout, /FIRST_OWNER/)
  report(t, 'M065', { originalHistoryPreserved: git(moved, 'rev-parse', 'HEAD') === first,
    newHistoryAtOldPath: git(a, 'rev-parse', 'HEAD') === second, missingIdentityBlocked: missingPin.stdout === '', oldPathBlocked: unapproved.stdout === '',
    previousOwnerAtNewPath: relocated.stdout.includes('FIRST_OWNER'), replacementOnly: replacement.stdout.includes('SECOND_OWNER') })
})

test('a large archived prompt cannot crowd the current question out of recall', () => {
  assert.equal(currentQuery(archive + followup), followup)
  assert.equal(currentQuery(archive + '新问题：' + followup), followup)
  assert.equal(currentQuery('<history>' + archive + '</history>' + followup), followup)
  assert.equal(currentQuery('<hindsight_memory>版本 6</hindsight_memory>'), '')
})

test('M066 nested roots choose the inner mapping or decline the request', async t => {
  const { a, config, save, ingest } = fixture(t)
  const nested = join(a, 'nested'), sub = join(nested, 'src')
  mkdirSync(sub, { recursive: true })
  ingest('codex', 'alpha', 'PARENT_ONLY')
  ingest('codex', 'inner', 'NESTED_ONLY')
  config.mapPathToBank[nested] = 'inner'
  config.harnesses.codex.memoryGuardIdentities.inner = identity('codex', 'inner', nested)
  save()
  const result = (await readContext('codex', sub, 'tool')).context
  assert.match(result, /NESTED_ONLY/)
  assert.doesNotMatch(result, /PARENT_ONLY/)
  config.mapPathToBank[nested] = ''
  save()
  await assert.rejects(readContext('codex', sub, 'tool'), /unavailable/)
  config.mapPathToBank[nested] = 'inner'
  config.mapPathToBank[nested + '/.'] = 'ambiguous'
  save()
  await assert.rejects(readContext('codex', sub, 'tool'), /unavailable/)
})

test('staging rejects unknown versions and altered files before creating a copy', t => {
  const { home, a, b } = fixture(t)
  const pkg = { name: '@vectorize-io/hindsight-coding-agents', version: '0.10.0' }
  writeFileSync(join(a, 'package.json'), JSON.stringify(pkg))
  assert.throws(() => stage(a, b), /0.10.1/)
  writeFileSync(join(a, 'package.json'), JSON.stringify({ ...pkg, version: '0.10.1' }))
  mkdirSync(join(a, 'dist'))
  writeFileSync(join(a, 'dist', 'codex-hook.js'), 'throw new Error()')
  assert.throws(() => stage(a, join(home, 'new-copy')), /Unexpected bundle/)
  assert.throws(() => stage(a, join(a, 'child')), /outside/)
})

async function isolated(t) {
  // Windows holds the server's working directory open for its lifetime.
  const servers = []
  t.after(async () => {
    for (const child of servers) {
      if (child.exitCode !== null || child.signalCode !== null) continue
      const closed = once(child, 'close')
      child.stdin.end()
      await closed
    }
  })
  const data = fixture(t)
  const { home, a, env } = data
  const copy = join(home, 'copy')
  stage(upstream, copy)
  assert.throws(() => stage(upstream, copy), /EEXIST/)
  const entry = name => join(copy, 'dist', name + '.js')
  const lock = join(home, 'offline.mjs')
  writeFileSync(lock, [
    'import {Socket} from "node:net";',
    'const block = () => { process.exit(89) };',
    'globalThis.fetch = Socket.prototype.connect = block;',
  ].join('\n'))
  const node = ['--import', pathToFileURL(lock).href]
  const event = { session_id: 'test', cwd: a, prompt: '测试', project: 'beta' }
  function hook(name, input = event, vars = {}) {
    const result = spawnSync(process.execPath, [...node, entry(name)], {
      cwd: a, input: JSON.stringify(input), env: { ...env, ...vars }, encoding: 'utf8', timeout: 6000, windowsHide: true,
    })
    assert.equal(result.status, 0, result.stderr)
    return result.stdout && JSON.parse(result.stdout).hookSpecificOutput.additionalContext
  }
  // DSH runs in this process, the other entry points run with offline.mjs.
  const block = () => { throw new Error('Network access is disabled in the isolated test') }
  const fetch = t.mock.method(globalThis, 'fetch', block)
  const connect = t.mock.method(Socket.prototype, 'connect', block)
  t.after(() => {
    assert.equal(fetch.mock.callCount() + connect.mock.callCount(), 0)
  })
  const plugin = await import(pathToFileURL(entry('dsh')).href)
  const hooks = {}, specs = {}
  plugin.apply({
    on: (name, callback) => { hooks[name] = callback },
    inject: (_, callback) => callback({ tools: { register: spec => { specs[spec.name] = spec } } }),
  })
  const agent = { session: { header: { id: 'test', cwd: a } } }
  const exec = { agent, signal: { aborted: false } }
  const step = (text = '测试', prior = []) => hooks['agent/pre-step'](exec, async () => ({ kind: 'enter', messages: [
    { source: { kind: 'user' }, content: [{ type: 'text', text: archive }] },
    ...prior,
    { source: { kind: 'user' }, content: [{ type: 'text', text }] },
  ] }))
  async function mcp(vars = {}) {
    const child = spawn(process.execPath, [...node, entry('mcp-server')], { cwd: a, env: { ...env, ...vars }, timeout: 60000, windowsHide: true })
    servers.push(child)
    const replies = createInterface({ input: child.stdout })[Symbol.asyncIterator]()
    let seq = 0
    async function request(method, params = {}) {
      const id = ++seq
      child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
      const line = await replies.next()
      assert.ok(!line.done, 'expected an offline MCP reply')
      const answer = JSON.parse(line.value)
      assert.equal(answer.id, id)
      assert.equal(answer.error, undefined)
      return answer.result
    }
    await request('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'isolated', version: '1' } })
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n')
    const list = await request('tools/list')
    assert.equal(list.tools.length, 5)
    assert.ok(list.tools.every(tool => tool.annotations.readOnlyHint))
    return (name, args, _meta) => request('tools/call', { name: 'hindsight_' + name, arguments: args, _meta })
  }
  return { ...data, event, hook, step, agent, specs, exec, mcp }
}

test('M017 M071 real 0.10.1 hooks, DSH and MCP stdio read 6 then 7 across old and new sessions', { skip: !upstream }, async t => {
  const { a, b, home, ingest, hook, event, step, agent, specs, exec, mcp } = await isolated(t)
  const cache = join(home, 'hindsight-codex')
  mkdirSync(cache)
  const old = JSON.stringify({ reflectAnswer: 'STALE_TEXT 版本 6', pages: { list: [{ title: 'STALE_TEXT' }] } })
  writeFileSync(join(cache, 'test.json'), old)
  writeFileSync(join(cache, 'test.root'), b)
  writeFileSync(join(cache, 'test.pending'), 'STALE_TEXT')
  // Inspect delivered hook/tool output, not a second independent read of the ledger.
  const readings = {}
  function verify(label, client, context, expected) {
    assert.equal(typeof context, 'string', label)
    assert.doesNotMatch(context, /STALE_TEXT|BETA_ONLY|旧对话/, label)
    const records = rows(context).filter(row => row.对象 === '测试 / 版本')
    assert.ok(records.length > 0, label + ' must deliver a version')
    for (const record of records) {
      assert.equal(record.状态, '已核验', label)
      assert.equal(record.值, expected, label)
      assert.equal(record.修订, client + '-event-' + expected, label)
      assert.deepEqual(record.依据, [client + '-source-' + expected], label)
    }
    if (expected === '7') assert.doesNotMatch(context, /"值":"6"|event-6|source-6/, label)
    const [{ 值: value, 修订: event, 依据: sources }] = records
    readings[label] = { value, event, sources, context }
  }
  const dshRead = async (label, expected, prompt) => {
    const messages = (await step(prompt)).messages
    assert.equal(messages.at(-1).source.kind, 'plugin:hindsight')
    verify(label, 'dsh', messages.at(-1).content[0].text, expected)
  }
  ingest('codex', 'alpha', '6')
  ingest('codex', 'beta', 'BETA_ONLY')
  ingest('dsh', 'alpha', '6')
  verify('codexStart', 'codex', hook('codex-sessionstart-hook'), '6')
  verify('codexBefore', 'codex', hook('codex-hook'), '6')
  await dshRead('dshBefore', '6')
  assert.equal(hook('codex-live-hook'), '')
  assert.equal(hook('codex-stop-hook'), '')
  assert.equal(hook('codex-hook', { ...event, source: { subagent: { thread_spawn: {} } } }), '')
  assert.equal(hook('codex-sessionstart-hook', { ...event, parent_thread_id: 'parent' }), '')
  assert.equal(hook('codex-hook', { ...event, cwd: home }), '')
  for (const enabled of ['0', undefined]) {
    for (const name of ['codex-hook', 'codex-sessionstart-hook', 'codex-stop-hook', 'codex-live-hook']) {
      assert.equal(hook(name, event, { MEMORY_GUARD_ENABLED: enabled }), '')
    }
  }
  assert.equal(hook('codex-hook', event, { MEMORY_GUARD_ENABLED: 'typo' }), '')
  assert.match(hook('codex-hook', event, { MEMORY_GUARD_PYTHON: join(a, 'missing') }), /查询失败/)
  const call = await mcp()
  const page = JSON.parse((await call('list_pages', {})).content[0].text).items[0]
  const pageArgs = { page_id: page.id }
  verify('mcpBefore', 'codex', JSON.parse((await call('read_page', pageArgs)).content[0].text).body, '6')
  ingest('codex', 'alpha', '7', true)
  verify('codexSame', 'codex', hook('codex-hook', { ...event, prompt: followup }), '7')
  verify('codexCompact', 'codex', hook('codex-sessionstart-hook', { ...event, source: 'compact' }), '7')
  const next = { ...event, session_id: 'next', prompt: archive + followup }
  verify('codexNewStart', 'codex', hook('codex-sessionstart-hook', next), '7')
  verify('codexNewLongPrompt', 'codex', hook('codex-hook', next), '7')
  await dshRead('dshAfterCodexOnly', '6')
  ingest('dsh', 'alpha', '7', true)
  await dshRead('dshSame', '7', followup)
  agent.session.header.id = 'next'
  await dshRead('dshNewLongPrompt', '7', archive + '新问题：' + followup)
  for (const [name, extract] of [
    ['read_page', result => result.body],
    ['search_pages', result => result.pages[0].snippet],
    ['recall', result => result.memories[0]],
    ['reflect', result => result.answer],
  ]) {
    const args = name === 'read_page' ? pageArgs : { query: followup }
    const mcp = await call(name, args)
    const dsh = await specs['hindsight_' + name].execute(args, exec)
    verify('mcp_' + name, 'codex', extract(JSON.parse(mcp.content[0].text)), '7')
    verify('dsh_' + name, 'dsh', extract(JSON.parse(dsh)), '7')
  }
  const shortArgs = { query: '测试版本号是多少？只输出版本号。' }
  assert.equal((await mcpResult(call, 'reflect', shortArgs)).verified_answer, '7')
  assert.equal(JSON.parse(await specs.hindsight_reflect.execute(shortArgs, exec)).verified_answer, '7')
  assert.equal(readFileSync(join(cache, 'test.json'), 'utf8'), old)
  agent.session.header.origin = 'subagent'
  assert.equal((await step()).messages.length, 2)
  await assert.rejects(specs.hindsight_read_page.execute({ page_id: page.id }, exec))
  delete agent.session.header.origin
  agent.session.header.cwd = b
  assert.match((await step()).messages.at(-1).content[0].text, /查询失败/)
  await assert.rejects(specs.hindsight_read_page.execute({ page_id: page.id }, exec))
  report(t, 'M017', { package: '0.10.1', followup, archiveChars: archive.length, readings })
  report(t, 'M071', { afterCodex: readings.dshAfterCodexOnly, afterDsh: readings.dshSame,
    samePromptSeparateClients: readings.mcp_recall.sources[0] !== readings.dsh_recall.sources[0] })
})

function dbFile(home, client, file) {
  const path = join(home, client)
  const banks = readdirSync(path, { withFileTypes: true }).filter(entry => entry.isDirectory())
  assert.equal(banks.length, 1, 'expected one temporary project per client')
  return join(path, banks[0].name, file)
}

function injected(decision) {
  const messages = decision.messages.filter(item => item?.source?.kind === 'plugin:hindsight')
  assert.equal(messages.length, 1, 'expected exactly one fresh DSH injection')
  assert.equal(messages[0].content.length, 1)
  return messages[0].content[0].text
}

function rows(context) {
  return context.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
}

async function mcpResult(call, method, args) {
  const response = await call(method, args)
  assert.ok(!response.isError, response.content[0].text)
  return JSON.parse(response.content[0].text)
}

test('M007 M008 M039 copied hooks and tools resume one task, switch topics and surface ambiguity', { skip: !upstream }, async t => {
  const { home, hook, step, event, agent, ingest, checkpoint, specs, exec, mcp } = await isolated(t)
  const call = await mcp()
  const areas = [
    { id: 'UI-4', subject: '界面', query: '继续上次的界面任务', value: 'UI_LAYOUT', progress: '已定位', next_step: '检查布局' },
    { id: 'OPS-9', subject: '部署', query: '继续部署任务', value: 'OPS_PATH', progress: '已打包', next_step: '核对回执' },
  ]
  const before = new Map()
  for (const client of ['codex', 'dsh']) {
    for (const { id, subject, value, progress, next_step } of areas) {
      ingest(client, 'alpha', value, false, '', { claim: { subject, attribute: 'configuration' }, kind: 'configuration' })
      const result = checkpoint(client, id, { title: subject, goal: '复查' + subject, progress, next_step,
        evidence: client + '-' + id })
      assert.equal(result.status, 'saved')
    }
    const tasks = dbFile(home, client, 'tasks.sqlite3')
    before.set(tasks, readFileSync(tasks))
  }
  const readings = {}
  agent.session.header.id = 'resumed'
  let previous = []
  async function readAll(query) {
    const decision = await step(query, previous)
    previous = [decision.messages.at(-1)]
    return {
      codex: hook('codex-hook', { ...event, session_id: 'resumed', prompt: query }),
      dsh: injected(decision),
      mcp: (await mcpResult(call, 'recall', { query })).memories[0],
      native: JSON.parse(await specs.hindsight_recall.execute({ query }, exec)).memories[0],
    }
  }
  for (const area of areas) {
    const other = areas.find(item => item !== area)
    const delivered = await readAll(area.query)
    readings[area.id] = {}
    for (const [name, context] of Object.entries(delivered)) {
      const client = ['codex', 'mcp'].includes(name) ? 'codex' : 'dsh'
      assert.ok(!context.includes(other.id) && !context.includes(other.value))
      const [record, fact] = rows(context)
      assert.equal(record.任务, 'ready')
      assert.equal(record.允许执行, false)
      assert.deepEqual(record.检查点, [{ task_id: area.id, revision: 1, title: area.subject, goal: '复查' + area.subject,
        progress: area.progress, next_step: area.next_step, evidence: client + '-' + area.id }])
      assert.equal(fact.值, area.value)
      assert.deepEqual(fact.依据, [client + '-source-' + area.value])
      readings[area.id][name] = [record.检查点[0].evidence, ...fact.依据]
    }
  }
  const candidates = {}
  for (const [name, context] of Object.entries(await readAll('继续'))) {
    const [choice] = rows(context)
    assert.equal(choice.任务, 'choose')
    assert.equal(choice.允许执行, false)
    assert.match(choice.提示, /选择.*不得执行/)
    for (const item of choice.检查点) assert.deepEqual(Object.keys(item).sort(), ['task_id', 'title'])
    candidates[name] = choice.检查点.map(item => [item.task_id, item.title]).sort()
    assert.deepEqual(candidates[name], [['OPS-9', '部署'], ['UI-4', '界面']])
    assert.doesNotMatch(context, /OPS_PATH|UI_LAYOUT|复查|已定位|已打包|检查布局|核对回执/)
  }
  for (const [tasks, snapshot] of before) assert.deepEqual(readFileSync(tasks), snapshot)
  report(t, 'M007', { resumed: readings['UI-4'], taskFilesUnchanged: before.size })
  report(t, 'M008', { candidates, executionAllowed: false })
  report(t, 'M039', { readings })
})

test('M038 reopened clients expose only the verified checkpoint time during an outage', { skip: !upstream }, async t => {
  const { home, cli, event, hook, step, checkpoint, specs, exec, mcp } = await isolated(t)
  const call = await mcp(), query = '继续任务 UI-158，进度如何？'
  const clients = ['codex', 'dsh'], times = {}, observed = {}, tasks = [], files = new Map()
  function verifiedTime(text) {
    const matches = text.match(/\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00/g)
    assert.equal(matches?.length, 1)
    return matches[0]
  }
  for (const client of clients) {
    cli('init', { client, project: 'alpha' })
    const saved = checkpoint(client, 'UI-158', { goal: 'DETAIL', progress: client + '-PROGRESS',
      evidence: ['PROOF'], next_step: 'NEXT', allowed_actions: ['ACTION'] })
    assert.equal(saved.status, 'saved')
    times[client] = new Date(Math.floor(saved.task.recorded_at) * 1000).toISOString().replace('.000Z', '+00:00')
    tasks.push(dbFile(home, client, 'tasks.sqlite3'))
    for (const path of [dbFile(home, client, 'ledger.sqlite3'), join(home, client, 'privacy.sqlite3')]) {
      files.set(path, readFileSync(path))
    }
  }
  const codex = () => hook('codex-hook', { ...event, prompt: query })
  const dsh = async () => injected(await step(query))
  assert.match(codex(), /codex-PROGRESS/)
  assert.match(await dsh(), /dsh-PROGRESS/)
  for (const path of tasks) {
    renameSync(path, path + '.offline')
    files.set(path + '.offline', readFileSync(path + '.offline'))
  }
  try {
    for (const [client, context, tool] of [
      ['codex', codex(), await mcpResult(call, 'reflect', { query })],
      ['dsh', await dsh(), JSON.parse(await specs.hindsight_reflect.execute({ query }, exec))],
    ]) {
      const [notice] = rows(context)
      assert.equal(notice.任务, 'degraded')
      assert.equal(notice.允许执行, false)
      assert.deepEqual(notice.检查点, [])
      assert.equal(tool.answer, context)
      assert.equal(tool.verified_answer, notice.提示)
      assert.ok(notice.提示.includes(times[client]))
      observed[client] = { hook: verifiedTime(notice.提示), tool: verifiedTime(tool.verified_answer) }
      assert.deepEqual(observed[client], { hook: times[client], tool: times[client] })
      assert.match(notice.提示, /降级为只读.*待核验.*不会自动执行/)
      assert.doesNotMatch(context, /UI-158|PROGRESS|DETAIL|NEXT|PROOF|ACTION/)
    }
    for (const [path, bytes] of files) assert.deepEqual(readFileSync(path), bytes)
  } finally {
    for (const path of tasks) renameSync(path + '.offline', path)
  }
  for (const context of [codex(), await dsh()]) {
    const [record] = rows(context)
    assert.equal(record.任务, 'ready')
    assert.equal(record.允许执行, false)
  }
  report(t, 'M038', { times, observed, entryPoints: ['codex', 'dsh', 'mcp', 'native'],
    filesUnchanged: files.size, checkpointBodiesExposed: 0, executionAllowed: false, recovered: true })
})

test('M067 same copied DSH tools and agent alternate same-name projects and refresh on return', { skip: !upstream }, async t => {
  const { a, b, ingest, agent, step, specs, exec, event, hook, mcp } = await isolated(t)
  const vars = { query: '版本' }
  const servers = new Map()
  for (const [project, cwd, value] of [['alpha', a, '16'], ['beta', b, '17']]) {
    for (const client of ['dsh', 'codex']) ingest(client, project, value)
    servers.set(cwd, await mcp({ HINDSIGHT_MCP_PROJECT_CWD: cwd }))
  }
  let previous = []
  const checks = []
  async function check(cwd, value) {
    agent.session.header.cwd = cwd
    const decision = await step(vars.query, previous)
    previous = [decision.messages.at(-1)]
    const contexts = {
      dsh: injected(decision),
      native: JSON.parse(await specs.hindsight_recall.execute(vars, exec)).memories[0],
      codex: hook('codex-hook', { ...event, cwd, prompt: vars.query }),
      mcp: (await mcpResult(servers.get(cwd), 'recall', vars)).memories[0],
    }
    const readings = {}
    for (const [name, context] of Object.entries(contexts)) {
      const records = rows(context)
      const client = ['codex', 'mcp'].includes(name) ? 'codex' : 'dsh'
      assert.equal(records.length, 1)
      const [record] = records
      assert.equal(record.值, value)
      assert.equal(record.修订, client + '-event-' + value)
      assert.deepEqual(record.依据, [client + '-source-' + value])
      readings[name] = record.修订
    }
    checks.push(readings)
  }
  await check(a, '16')
  await check(b, '17')
  for (const client of ['dsh', 'codex']) ingest(client, 'alpha', '18', true)
  await check(a, '18')
  await check(b, '17')
  report(t, 'M067', { copiedEntries: checks, dshAgents: 1, mcpProcesses: servers.size })
})

test('M020 copied hooks and readers drop a blocked turn, its prior derivative and later backfills', { skip: !upstream }, async t => {
  const { hook, event, step, ingest, checkpoint, specs, exec, mcp } = await isolated(t)
  const call = await mcp()
  const query = '测试任务'
  const source = { turn_id: 'owner', claim: { subject: '测试', attribute: '原始' } }
  const derived = { turn_id: 'derived', sources: ['owner'], claim: { subject: '测试', attribute: '派生' } }
  for (const client of ['codex', 'dsh']) {
    ingest(client, 'alpha', 'ALLOWED')
    ingest(client, 'alpha', 'PRIVATE_TURN', false, '', source)
    ingest(client, 'alpha', 'PRIVATE_DERIVATIVE', false, '', derived)
    assert.equal(checkpoint(client, 'PRIVATE_TASK', { goal: '测试', progress: 'PRIVATE_PROGRESS' },
      { turn_id: 'checkpoint', sources: ['derived'] }).status, 'saved')
  }
  const prior = await step(query)
  for (const context of [injected(prior), hook('codex-hook', { ...event, prompt: query }),
    (await mcpResult(call, 'recall', { query })).memories[0]]) {
    for (const value of ['ALLOWED', 'PRIVATE_TURN', 'PRIVATE_DERIVATIVE', 'PRIVATE_TASK', 'PRIVATE_PROGRESS']) {
      assert.ok(context.includes(value), 'positive control for ' + value)
    }
  }
  for (const client of ['codex', 'dsh']) {
    for (const options of [{ ...source, record: false }, source, derived, { turn_id: 'replay', sources: ['derived'] }]) {
      assert.equal(ingest(client, 'alpha', 'PRIVATE_REPLAY', false, '', options).status, 'excluded')
    }
    assert.equal(checkpoint(client, 'PRIVATE_NEW', { goal: '测试' }, { sources: ['owner'] }).status, 'excluded')
  }
  const after = {
    prompt: hook('codex-hook', { ...event, prompt: query }),
    compact: hook('codex-sessionstart-hook', { ...event, source: 'compact' }),
    dsh: injected(await step(query, [prior.messages.at(-1)])),
    native: JSON.parse(await specs.hindsight_recall.execute({ query }, exec)).memories[0],
    mcp: (await mcpResult(call, 'recall', { query })).memories[0],
    page: (await mcpResult(call, 'read_page', { page_id: 'memory-guard-current' })).body,
  }
  for (const context of Object.values(after)) {
    assert.doesNotMatch(context, /PRIVATE_|原始|派生/)
    assert.deepEqual(rows(context).map(item => item.值), ['ALLOWED'])
  }
  assert.equal(hook('codex-stop-hook', { ...event, prompt: 'PRIVATE_TURN' }), '')
  report(t, 'M020', { priorTurnAndDerivativeVisible: true, checkedAfterExclusion: Object.keys(after), kept: 'ALLOWED' })
})

test('M081 pinned copied sessions and existing readers recheck a removed source', { skip: !upstream }, async t => {
  const { hook, event, step, agent, cli, ingest, specs, exec, mcp } = await isolated(t)
  const call = await mcp()
  const query = '测试'
  for (const client of ['codex', 'dsh']) {
    ingest(client, 'alpha', 'PREVIOUS_VERSION')
    ingest(client, 'alpha', 'REMOVED_VERSION', true)
    ingest(client, 'alpha', 'OTHER_VALID', false, '', { claim: { subject: '测试', attribute: '验证方式' } })
  }
  const args = { page_id: (await mcpResult(call, 'list_pages', {})).items[0].id }
  let previous = []
  async function deliver() {
    const decision = await step(query, previous)
    previous = [decision.messages.at(-1)]
    return {
      start: hook('codex-sessionstart-hook', event),
      compact: hook('codex-sessionstart-hook', { ...event, source: 'compact' }),
      prompt: hook('codex-hook', event),
      dsh: injected(decision),
      native: JSON.parse(await specs.hindsight_read_page.execute(args, exec)).body,
      page: (await mcpResult(call, 'read_page', args)).body,
      search: (await mcpResult(call, 'search_pages', { query })).pages[0].snippet,
      recall: (await mcpResult(call, 'recall', { query })).memories[0],
      reflect: (await mcpResult(call, 'reflect', { query })).answer,
    }
  }
  for (const context of Object.values(await deliver())) {
    assert.match(context, /"值":"REMOVED_VERSION"/)
    assert.match(context, /"值":"OTHER_VALID"/)
    assert.doesNotMatch(context, /PREVIOUS_VERSION/)
  }
  for (const client of ['codex', 'dsh']) {
    cli('ingest', { client, project: 'alpha', event_id: 'remove', kind: 'user', action: 'remove_source',
      source: client + '-source-REMOVED_VERSION', claim: { subject: '测试', attribute: '版本' } })
  }
  const after = await deliver()
  agent.session.header.id = 'new'
  after.dshNew = injected(await step(query, previous))
  after.codexNew = hook('codex-sessionstart-hook', { ...event, session_id: 'new' })
  for (const context of Object.values(after)) {
    assert.doesNotMatch(context, /PREVIOUS_VERSION|REMOVED_VERSION/)
    const records = rows(context)
    const removed = records.find(row => row.对象 === '测试 / 版本')
    assert.equal(removed.状态, '待核验')
    assert.match(removed.说明, /请勿引用旧结论/)
    for (const field of ['值', '依据', '修订']) assert.ok(!Object.hasOwn(removed, field))
    assert.equal(records.find(row => row.对象 === '测试 / 验证方式').值, 'OTHER_VALID')
  }
  report(t, 'M081', { before: 'REMOVED_VERSION', after: '待核验', otherFact: 'OTHER_VALID', checked: Object.keys(after) })
})

test('M072 unavailable Codex project reports a failed resume without reading the independent DSH task', { skip: !upstream }, async t => {
  const { home, cli, checkpoint, hook, event, step, specs, exec, mcp } = await isolated(t)
  const call = await mcp()
  const query = '继续上次的界面任务'
  const request = { ...event, prompt: query }
  for (const client of ['codex', 'dsh']) {
    cli('init', { client, project: 'alpha' })
    checkpoint(client, client + '-TASK', { goal: '界面', progress: client + '-STATUS', next_step: '复核' })
  }
  const read = async () => {
    const data = await mcpResult(call, 'recall', { query })
    for (const context of [hook('codex-hook', request), data.memories[0]]) {
      assert.match(context, /codex-TASK/)
      assert.doesNotMatch(context, /dsh-TASK/)
    }
  }
  await read()
  const path = dbFile(home, 'codex', 'ledger.sqlite3')
  renameSync(path, path + '.offline')
  const failure = hook('codex-hook', request)
  const response = await call('recall', { query, client: 'dsh' })
  assert.equal(response.isError, true)
  assert.match(failure, /本端项目记忆查询失败.*本端读取受限.*待核验/)
  assert.doesNotMatch(failure, /TASK|STATUS|复核|alpha|beta|ledger|sqlite|暂无可核验/)
  assert.equal(response.content[0].text, failure)
  assert.equal(hook('codex-sessionstart-hook', event), failure)
  for (const context of [injected(await step(query)), await specs.hindsight_recall.execute({ query }, exec)]) {
    assert.match(context, /dsh-TASK/)
    assert.doesNotMatch(context, /codex-TASK|查询失败/)
  }
  renameSync(path + '.offline', path)
  await read()
  report(t, 'M072', { failure, mcpError: response.isError, independentTask: 'dsh-TASK', restoredTask: 'codex-TASK' })
})

test('M093 real local gateway deadline suppresses a cached deployment date in copied hooks and tools', { skip: !upstream }, async t => {
  const { home, env, hook, event, step, ingest, checkpoint, specs, exec, mcp } = await isolated(t)
  const call = await mcp()
  const query = '部署任务最新一次正式部署时间是哪天？'
  const request = { ...event, prompt: query }
  const old = '2024-03-19'
  const cache = join(home, 'hindsight-codex')
  mkdirSync(cache)
  writeFileSync(join(cache, 'test.json'), JSON.stringify({ reflectAnswer: old, pages: { list: [{ title: '部署', body: old }] } }))
  const paths = []
  for (const client of ['codex', 'dsh']) {
    ingest(client, 'alpha', old, false, '', { claim: { subject: '部署', attribute: 'deployment', environment: '生产' },
      kind: 'runtime', effective: old + 'T12:00:00+00:00' })
    checkpoint(client, 'deploy', { goal: '部署', progress: '待复核' })
    paths.push(dbFile(home, client, 'tasks.sqlite3'))
  }
  const prior = await step(query)
  const priorPage = (await mcpResult(call, 'read_page', { page_id: 'memory-guard-current' })).body
  for (const context of [hook('codex-hook', request), injected(prior), priorPage]) assert.ok(context.includes(old))
  // Hold only the two synthetic task databases. Both the real context read
  // and its provenance check contend for the lock past the bridge deadline.
  const holder = spawn(env.MEMORY_GUARD_PYTHON || 'python', ['-c', [
    'import sqlite3, sys',
    'locks = [sqlite3.connect(p) for p in sys.argv[1:]]',
    'for db in locks: db.execute("BEGIN EXCLUSIVE")',
    'print("locked", flush=True)',
    'sys.stdin.readline()',
    'for db in locks: db.close()',
  ].join('\n'), ...paths], { env, cwd: root, timeout: 30000, windowsHide: true })
  const ended = once(holder, 'close')
  try {
    const status = await createInterface({ input: holder.stdout })[Symbol.asyncIterator]().next()
    assert.equal(status.value, 'locked')
    const failure = hook('codex-hook', request)
    assert.match(failure, /查询超时.*待核验.*请勿用旧记录/)
    assert.doesNotMatch(failure, /2024|部署|暂无可核验|sqlite|alpha/)
    const [dsh, error] = await Promise.all([
      step(query, [prior.messages.at(-1)]), call('reflect', { query }),
      assert.rejects(specs.hindsight_recall.execute({ query }, exec), cause => cause.message === failure),
    ])
    assert.equal(injected(dsh), failure)
    assert.equal(error.isError, true)
    assert.equal(error.content[0].text, failure)
    report(t, 'M093', { priorDate: old, timeoutNotice: failure, noDateIn: ['codex', 'dsh', 'mcp', 'native'] })
  } finally {
    holder.stdin.end()
    const [status] = await ended
    assert.equal(status, 0)
  }
  assert.match((await mcpResult(call, 'reflect', { query })).answer, /仅证明该环境在回执时间的状态/)
})

test('M078 copied entry points exclude child sessions from preferences, facts and return writes', { skip: !upstream }, async t => {
  const { home, env, event, hook, agent, step, specs, exec, ingest, mcp } = await isolated(t)
  const args = { query: '测试' }
  const before = new Map()
  for (const client of ['codex', 'dsh']) {
    ingest(client, 'alpha', 'PARENT_ONLY')
    const prefs = join(home, client, 'privacy.sqlite3')
    const prepared = spawnSync(env.MEMORY_GUARD_PYTHON || 'python', ['-c', [
      'import sys',
      'from memory_guard.privacy import PrivacyStore',
      'with PrivacyStore(sys.argv[1], sys.argv[2]) as store:',
      '    store.manual("format", "PRIVATE_PREF")',
    ].join('\n'), prefs, client], { env, cwd: root, encoding: 'utf8', windowsHide: true, timeout: 5000 })
    assert.equal(prepared.status, 0, prepared.stderr)
    for (const file of [prefs, dbFile(home, client, 'ledger.sqlite3')]) before.set(file, readFileSync(file))
  }
  const call = await mcp()
  const prior = await step()
  for (const context of [hook('codex-hook'), injected(prior), (await mcpResult(call, 'recall', args)).memories[0],
    await specs.hindsight_recall.execute(args, exec)]) {
    assert.match(context, /PARENT_ONLY/)
    assert.match(context, /PRIVATE_PREF/)
  }
  const markers = [{ source: { subagent: { thread_spawn: {} } } }, { parentThreadId: 'owner' }, { origin: 'subagent' }]
  const other = { source: { kind: 'plugin:other' }, content: [{ type: 'text', text: 'KEEP' }] }
  for (const meta of markers) {
    const child = { ...event, ...meta, prompt: 'CHILD_RESPONSE' }
    for (const name of ['codex-hook', 'codex-sessionstart-hook', 'codex-live-hook', 'codex-stop-hook']) {
      assert.equal(hook(name, child), '')
    }
    const result = await call('recall', args, meta)
    assert.equal(result.isError, true)
    assert.doesNotMatch(JSON.stringify(result), /PRIVATE_PREF|PARENT_ONLY|查询失败/)
    agent.session.header = { id: 'child', cwd: event.cwd, ...meta }
    const decision = await step(args.query, [prior.messages.at(-1), other])
    assert.deepEqual(decision.messages.map(item => item.source.kind), ['user', 'plugin:other', 'user'])
    assert.equal(decision.messages[1], other)
    await assert.rejects(specs.hindsight_recall.execute(args, exec), /unavailable/)
  }
  agent.session.header = { id: 'parent', cwd: event.cwd }
  for (const holder of [exec, agent, agent.session, agent.session.header]) {
    holder._meta = { parent_session_id: 'parent' }
    try {
      const result = await step(args.query, [prior.messages.at(-1), other])
      assert.deepEqual(result.messages.map(message => message.source.kind), ['user', 'plugin:other', 'user'])
      await assert.rejects(specs.hindsight_recall.execute(args, exec), /unavailable/)
    } finally { delete holder._meta }
  }
  const childVars = { MEMORY_GUARD_SUBAGENT: '1' }
  assert.equal(hook('codex-hook', event, childVars), '')
  const childCall = await mcp(childVars)
  assert.equal((await childCall('read_page', { page_id: 'memory-guard-current' })).isError, true)
  for (const [file, contents] of before) assert.deepEqual(readFileSync(file), contents)
  report(t, 'M078', { parentPreferenceVisible: true, deniedMarkers: markers.length, childProcessBlocked: true,
    unchangedDatabases: before.size, priorInjectionStripped: true })
})

test('M078 staged Codex hooks and MCP exclude native child identity fields', { skip: !upstream }, async t => {
  const {home,event,hook,ingest,mcp}=await isolated(t)
  ingest('codex','alpha','PARENT_NATIVE_ONLY')
  const file=dbFile(home,'codex','ledger.sqlite3'),before=readFileSync(file)
  const call=await mcp()
  assert.match(hook('codex-hook'),/PARENT_NATIVE_ONLY/)
  const markers=[{agent_id:'synthetic-native-child',agent_type:'explorer'},
    {agent_type:'worker'},{agent_id:null},{_meta:{agent_id:'synthetic-native-child',agent_type:'unknown'}}]
  for(const fields of markers){
    for(const name of ['codex-hook','codex-sessionstart-hook'])assert.equal(hook(name,{...event,...fields}),'')
    // The MCP transport already places its third argument in request _meta.
    const result=await call('recall',{query:'测试'},fields._meta??fields)
    assert.equal(result.isError,true,JSON.stringify(fields))
    assert.doesNotMatch(JSON.stringify(result),/PARENT_NATIVE_ONLY/)
  }
  assert.deepEqual(readFileSync(file),before)
  report(t,'M078',{nativeChildMarkers:markers.length,stagedHooks:true,mcp:true,unchangedLedger:true})
})

test('copied readers never use upstream or replay prior context when disabled', { skip: !upstream }, async t => {
  const { a, config, save, event, hook, step, agent, specs, exec, ingest, mcp } = await isolated(t)
  const args = { query: '测试' }
  for (const client of ['codex', 'dsh']) ingest(client, 'alpha', 'PRIVATE_VALUE')
  const prior = await step()
  assert.match(injected(prior), /PRIVATE_VALUE/)
  const call = await mcp()
  assert.match((await mcpResult(call, 'recall', args)).memories[0], /PRIVATE_VALUE/)
  for (const cwd of ['', '$' + '{workspaceFolder}', 'relative/path']) {
    const misconfigured = await mcp({ HINDSIGHT_MCP_PROJECT_CWD: cwd })
    assert.equal((await misconfigured('recall', args)).isError, true)
  }
  const implicit = await mcp({ HINDSIGHT_MCP_PROJECT_CWD: undefined })
  assert.match((await mcpResult(implicit, 'recall', args)).memories[0], /PRIVATE_VALUE/)
  async function skipDsh() {
    const decision = await step(args.query, [prior.messages.at(-1)])
    assert.deepEqual(decision.messages.map(item => item.source.kind), ['user', 'user'])
  }
  for (const enabled of [undefined, '0', 'typo']) {
    if (enabled === undefined) delete process.env.MEMORY_GUARD_ENABLED
    else process.env.MEMORY_GUARD_ENABLED = enabled
    const off = await mcp({ MEMORY_GUARD_ENABLED: enabled })
    assert.equal((await off('recall', args)).isError, true)
    await skipDsh()
    await assert.rejects(specs.hindsight_recall.execute(args, exec), /unavailable/)
  }
  process.env.MEMORY_GUARD_ENABLED = '1'
  process.env.HINDSIGHT_DISABLE_HOOKS = '1'
  await skipDsh()
  assert.equal(hook('codex-hook', event, { HINDSIGHT_DISABLE_HOOKS: '1' }), '')
  delete process.env.HINDSIGHT_DISABLE_HOOKS
  for (const local of Object.values(config.harnesses)) {
    local.paths = { [a]: { name: 'local' } }
    local.banks = { alpha: { name: 'local' } }
  }
  for (const key of ['paths', 'banks', 'disabled']) {
    config[key] = key === 'disabled' ? true : { [key === 'paths' ? a : 'alpha']: { disabled: true } }
    save()
    assert.equal(hook('codex-hook'), '')
    assert.equal(hook('codex-sessionstart-hook'), '')
    assert.equal((await call('recall', args)).isError, true)
    await skipDsh()
    await assert.rejects(specs.hindsight_recall.execute(args, exec), /unavailable/)
    delete config[key]
  }
  for (const key of ['paths', 'banks']) {
    config[key] = { [key === 'paths' ? a : 'alpha']: { autoInject: 'none', sessionContext: [] } }
    save()
    agent.session.header.id = 'disabled-' + key
    assert.equal(hook('codex-hook', event), '')
    assert.equal(hook('codex-sessionstart-hook', event), '')
    await skipDsh()
    assert.match((await mcpResult(call, 'recall', args)).memories[0], /PRIVATE_VALUE/)
    delete config[key]
  }
  // A separately enabled background is still available on the initial step.
  config.autoInject = 'none'
  save()
  agent.session.header.id = 'explicit-background'
  assert.equal(hook('codex-hook', event), '')
  assert.match(hook('codex-sessionstart-hook', event), /PRIVATE_VALUE/)
  assert.match(injected(await step('unrelated')), /PRIVATE_VALUE/)
  await skipDsh()
  await assert.rejects(specs.hindsight_recall.execute({}, exec), /unavailable/)
})
