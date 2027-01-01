import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { dsh } from '../memory_guard/bridge/adapters.mjs'
import { QueryFailure, readContext } from '../memory_guard/bridge/gateway.mjs'
import { identity } from '../memory_guard/bridge/identity.mjs'

const message = (kind, text, form) => ({ role: 'user', source: { kind, form }, content: [{ type: 'text', text }] })
const recall = text => message('plugin:hindsight', text, 'recall')
const user = text => message('user', text)
const retired = item => item.source?.kind === 'plugin:hindsight' && item.source.form === 'retired-recall'
function retirementNotices(messages, count) {
  const notices = messages.filter(retired)
  assert.equal(notices.length, count)
  for (const notice of notices) {
    assert.equal(notice.role, 'user')
    assert.deepEqual(notice.source, { kind: 'plugin:hindsight', form: 'retired-recall' })
    assert.deepEqual(notice.content, [{ type: 'text', text: '此前召回上下文已停用。' }])
  }
}

function fixture(read = async () => ({ context: 'ok' }), { cwd = 'project', realScope = false } = {}) {
  const events = [], nodes = [], ranges = [], queries = []
  function add(data, type = 'user/message') {
    const seq = events.length
    nodes.push(seq)
    events.push({ seq, type, data })
  }
  const session = {
    header: { id: 'one', cwd }, surface: { nodes }, get seq() { return events.length },
    deriveMessages: () => nodes.flatMap(seq => events[seq].type === 'developer/message' ? [] : [events[seq].data]),
    async readEvents(start, end) {
      ranges.push([start, end])
      return events.slice(start, end)
    },
    append(batch) {
      for (const [type, data, metadata] of batch) {
        const { surfaceOp } = metadata
        const seq = events.length
        const i = nodes.indexOf(surfaceOp.startSeq)
        assert.ok(i >= 0)
        nodes[i] = seq
        events.push({ type, data, seq, ...metadata })
      }
    },
  }
  const agent = { session }, controller = new AbortController()
  let hook
  dsh({ on(name, fn) { if (name === 'agent/pre-step') hook = fn }, inject() {} }, {
    injectionMessage: recall, promptOf: ([item]) => item.content[0].text,
  }, async (client, directory, mode, query, _, binding) => {
    queries.push([client, directory, mode, query])
    if (realScope) return readContext(client, directory, mode, query, read, binding)
    binding.verified = 'fixture-binding'
    return read(queries.length)
  })
  function run(step, messages = [], overrides = {}, next = () => ({ kind: 'enter', messages })) {
    return hook({ agent, step, turn: 1, signal: controller.signal, ...overrides }, next)
  }
  return { session, agent, controller, run, add, ranges, queries, events }
}

test('M017 DSH tool steps refresh the same query after correction, timeout and recovery', async () => {
  const f = fixture(async n => {
    if (n === 3) throw new QueryFailure(true)
    return { context: n === 1 ? 'version-6' : 'version-7' }
  })
  const request = user('version?')
  const first = await f.run(1, [request])
  assert.deepEqual(first.messages, [request, recall('version-6')])
  for (const item of first.messages) f.add(item)
  f.add({ role: 'assistant', content: [{ type: 'tool-call' }] }, 'assistant/message')
  f.add({ role: 'tool', content: [{ type: 'text', text: 'tool output' }] }, 'tool/result')
  const original = f.session.deriveMessages().filter(m => m.source?.kind !== 'plugin:hindsight')
  for (const step of [2, 3, 4]) {
    const result = await f.run(step)
    const active = f.session.deriveMessages()
    assert.deepEqual(active.filter(item => !retired(item)), original)
    retirementNotices(active, step - 1)
    assert.deepEqual(result.messages, [recall(step === 3 ? new QueryFailure(true).notice : 'version-7')])
    f.add(result.messages[0])
  }
  assert.deepEqual(f.queries, ['firstPrompt', 'prompt', 'prompt', 'prompt'].map(mode =>
    ['dsh', 'project', mode, 'version?']))
})

test('M017 DSH retires recall before downstream compaction and reads only the active tail', async () => {
  const f = fixture()
  f.add(user('keep this'))
  f.events.length = 100000
  f.add(recall('retired'))
  f.add({ role: 'assistant', content: [] }, 'assistant/message')
  const result = await f.run(1, [], {}, () => {
    const active = f.session.deriveMessages()
    assert.deepEqual(active.filter(item => !retired(item)), [user('keep this'), { role: 'assistant', content: [] }])
    retirementNotices(active, 1)
    return { kind: 'enter', messages: [user('new question')] }
  })
  assert.deepEqual(f.ranges, [[100001, 100002], [100000, 100001]])
  assert.deepEqual(result.messages, [user('new question'), recall('ok')])
  assert.deepEqual(f.events[100000].data, recall('retired'))
  const failed = await f.run(2, [], {}, () => {
    f.add(recall('unexpected'))
    return { kind: 'enter', messages: [] }
  })
  assert.equal(failed.kind, 'reject')
  assert.equal(f.queries.length, 1)
})

test('M017 DSH pre-step retirement uses a producer-owned user replacement without unopened step coordinates', async () => {
  const f = fixture()
  const old = recall('OLD-PRIVATE-RECALL-53')
  f.add(user('unchanged input'))
  f.add(old)
  const result = await f.run(1, [], {}, () => {
    const events = f.events.filter(event => event.seq > 1)
    assert.equal(events.length, 1)
    const [replacement] = events
    assert.equal(replacement.type, 'user/message')
    assert.deepEqual(replacement.surfaceOp, { op: 'replace', startSeq: 1, endSeq: 1 })
    assert.deepEqual(replacement.sourceEventSeqs, [1])
    assert.equal('turn' in replacement.data, false)
    assert.equal('step' in replacement.data, false)
    retirementNotices([replacement.data], 1)
    assert.equal(JSON.stringify(f.session.deriveMessages()).includes('OLD-PRIVATE-RECALL-53'), false)
    assert.deepEqual(f.events[1].data, old)
    assert.deepEqual(f.session.deriveMessages().filter(item => !retired(item)), [user('unchanged input')])
    return { kind: 'enter', messages: [user('next question')] }
  })
  assert.equal(result.kind, 'enter')
})

test('M017 DSH continuation never crosses a scope change, cancellation or step gap', async () => {
  for (const change of [
    () => ({ turn: 2 }), () => ({ step: 3 }), () => ({ signal: new AbortController().signal }),
    f => ({ agent: { session: f.session } }),
    f => { f.agent.session = { ...f.session }; return {} },
    f => { f.session.header.id = 'other'; return {} },
    f => { f.session.header.cwd = 'other'; return {} },
    f => { f.controller.abort(); return {} },
    () => ({ parentThreadId: 'parent' }),
  ]) {
    const f = fixture()
    await f.run(1, [user('private')])
    assert.deepEqual((await f.run(2, [], change(f))).messages, [])
    assert.deepEqual((await f.run(3)).messages, [])
    assert.equal(f.queries.length, 1)
  }
})

test('M017 DSH replaces the question on steering and drops it on blank input or lost eligibility', async () => {
  const f = fixture(async n => {
    if (n === 4) throw new Error('disabled scope')
    return { context: 'verified' }
  })
  await f.run(1, [user('first')])
  await f.run(2, [message('goal', 'updated')])
  await f.run(3, [message('runtime-context', 'ignore')])
  await f.run(4, [user('')])
  await f.run(5)
  await f.run(6, [user('last')])
  await f.run(7)
  assert.deepEqual(f.queries.map(args => args[3]), ['first', 'updated', 'updated', 'last'])
})

test('M017 DSH gateway blocks continuation before transport when the same checkout changes project or branch', async t => {
  const home = realpathSync(mkdtempSync(join(tmpdir(), 'guard-dsh-scope-')))
  t.after(() => rmSync(home, { recursive: true, maxRetries: 4 }))
  const cwd = join(home, 'checkout'), config = join(home, 'config.json')
  mkdirSync(cwd)
  const git = (...args) => execFileSync('git', ['-C', cwd, ...args], { cwd: home, stdio: 'ignore' })
  git('init', '-b', 'primary')
  const prior = process.env
  process.env = { ...prior, MEMORY_GUARD_ENABLED: '1', MEMORY_GUARD_HOME: home, HINDSIGHT_CONFIG: config }
  delete process.env.MEMORY_GUARD_SUBAGENT
  delete process.env.HINDSIGHT_DISABLE_HOOKS
  t.after(() => { process.env = prior })
  function configure(project, branch) {
    writeFileSync(config, JSON.stringify({ autoInject: 'recall', memoryGuardBranch: branch,
      mapPathToBank: { [cwd]: project }, memoryGuardIdentities: { [project]: identity('dsh', project, cwd) } }))
  }
  for (const change of ['project', 'branch']) {
    git('symbolic-ref', 'HEAD', 'refs/heads/primary')
    configure('first', 'primary')
    const dispatched = []
    const f = fixture(async (target, action, query) => {
      dispatched.push([target.project, target.branch, action, query])
      return { revision: 1, context: 'data from ' + target.project, method: 'context' }
    }, { cwd, realScope: true })
    const old = await f.run(1, [user('original question')])
    assert.deepEqual(old.messages, [user('original question'), recall('data from first')])
    f.add(old.messages[1])
    const after = await f.run(2, [], {}, async () => {
      await Promise.resolve()
      if (change === 'project') configure('second', 'primary')
      else {
        git('symbolic-ref', 'HEAD', 'refs/heads/secondary')
        configure('first', 'secondary')
      }
      return { kind: 'enter', messages: [] }
    })
    assert.deepEqual(after.messages, [])
    retirementNotices(f.session.deriveMessages(), 1)
    assert.equal(f.session.deriveMessages().length, 1)
    assert.deepEqual(dispatched, [
      ['first', 'primary', 'context', 'original question'], ['first', 'primary', 'revision', undefined],
    ])
    assert.equal((await f.run(3, [user('new question')])).messages.length, 2)
    assert.deepEqual(dispatched[2], change === 'project' ? ['second', 'primary', 'context', 'new question']
      : ['first', 'secondary', 'context', 'new question'])
  }
})
