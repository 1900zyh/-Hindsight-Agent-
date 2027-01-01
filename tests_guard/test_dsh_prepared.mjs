import assert from 'node:assert/strict'
import { test } from 'node:test'
import { preparedMessageDigest, foldPreparedMessage } from '../memory_guard/bridge/dsh_recovery.mjs'
import { bindDshControllerIntake, registerStagedController, enterPrompt, admitPrompt, completePrompt } from '../memory_guard/bridge/dsh_controller.mjs'

const bounded = { timeout: 5000 }
const message = () => ({ id: 'prepared-message', role: 'user', content: [{ type: 'text', text: 'Synthetic original' }],
  source: { kind: 'user', rpcId: 'request', clientTimeZone: 'UTC' } })
const row = (seq, type, data) => ({ seq, type, data })
const splice = (seq, inserted, rest = {}) => row(seq, 'agent/inbox/spliced', { target: 'next-turn', start: 0, inserted, ...rest })
function fixture() {
  const source = message()
  const prepared = { session_id: 'session', message_id: source.id, request_id: 'request',
    source_version: 'v1', message_digest: preparedMessageDigest(source) }
  const log = { header: { id: 'session' }, inheritedEventCount: 0, events: [] }
  return { source, prepared, log, fold: () => foldPreparedMessage(log, prepared) }
}

test('prepared digest binds complete message fields with stable object order', bounded, () => {
  const value = message(), digest = preparedMessageDigest(value)
  const reordered = { source: { clientTimeZone: 'UTC', rpcId: 'request', kind: 'user' },
    content: [{ text: 'Synthetic original', type: 'text' }], role: 'user', id: value.id }
  assert.equal(preparedMessageDigest(reordered), digest)
  for (const change of [v => { v.id = 'other' }, v => { v.content[0].text += ' edited' },
    v => { v.source.clientTimeZone = 'Asia/Shanghai' }, v => { v.source.rpcId = 'other' },
    v => { v.role = 'assistant' }]) {
    const changed = structuredClone(value); change(changed)
    try { assert.notEqual(preparedMessageDigest(changed), digest) } catch (error) {
      if (error.code === 'ERR_ASSERTION') throw error
    }
  }
})

test('prepared identity without durable acceptance remains review', bounded, () => {
  const f = fixture()
  assert.deepEqual(f.fold(), { state: 'review', sequence: null })
})

test('durable inbox acceptance stays queued without a consumed message', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]))
  const result = f.fold()
  assert.equal(result.state, 'queued')
  assert.equal(result.sequence, 0)
  assert.equal(result.message, undefined)
})

test('durable exact consumption exposes only the matched original', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]), splice(1, [], { removedCount: 1 }),
    row(2, 'user/message', structuredClone(f.source)))
  const result = f.fold()
  assert.equal(result.state, 'consumed')
  assert.equal(result.sequence, 2)
  assert.deepEqual(result.message, f.source)
  result.message.content[0].text = 'caller mutated copy'
  assert.equal(f.log.events[2].data.content[0].text, 'Synthetic original')
})

test('removed queued input never returns an original for delivery', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]), splice(1, [], { removedCount: 1, outcome: 'canceled' }))
  const result = f.fold()
  assert.equal(result.state, 'removed')
  assert.equal(result.message, undefined)
})

test('claimed input without a consumed event remains review', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]), splice(1, [], { removedCount: 1 }))
  assert.equal(f.fold().state, 'review')
})

test('steer removal followed by exact reinsertion remains queued', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]), splice(1, [], { removedCount: 1, outcome: 'canceled' }),
    splice(2, [structuredClone(f.source)], { target: 'next-step' }))
  assert.equal(f.fold().state, 'queued')
})

test('edited body with the same message identity cannot reuse old preparation', bounded, () => {
  const f = fixture(), changed = structuredClone(f.source); changed.content[0].text = 'Edited full original'
  f.log.events.push(splice(0, [f.source]), splice(1, [changed], { removedCount: 1, outcome: 'canceled' }),
    splice(2, [], { removedCount: 1 }), row(3, 'user/message', changed))
  assert.equal(f.fold().state, 'changed')
  assert.equal(f.fold().message, undefined)
})

test('changed source on a same-id consumed message invalidates preparation', bounded, () => {
  const f = fixture(), changed = structuredClone(f.source); changed.source.clientTimeZone = 'Asia/Shanghai'
  f.log.events.push(splice(0, [f.source]), splice(1, [], { removedCount: 1 }), row(2, 'user/message', changed))
  assert.equal(f.fold().state, 'changed')
  assert.equal(f.fold().message, undefined)
})

test('inherited consumption cannot establish a new owner original', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]), row(1, 'user/message', f.source))
  f.log.inheritedEventCount = 2
  assert.equal(f.fold().state, 'review')
  assert.equal(f.fold().message, undefined)
})

test('foreign and malformed session logs fail without returning bodies', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]))
  for (const change of [v => { v.header.id = 'other' }, v => { v.events[0].seq = 1 },
    v => { v.inheritedEventCount = -1 }, v => { v.inheritedEventCount = 2 },
    v => { v.events[0].data.start = -1 }, v => { v.events[0].data.removedCount = 2 },
    v => { v.events[0].data.target = 'unrecognized' }]) {
    const log = structuredClone(f.log); change(log)
    const result = foldPreparedMessage(log, f.prepared)
    assert.equal(result.state, 'review')
    assert.equal(result.message, undefined)
  }
})

test('unrelated inbox entries preserve prepared-message splice positions', bounded, () => {
  const f = fixture(), other = { ...message(), id: 'unrelated', source: { kind: 'goal' } }
  f.log.events.push(splice(0, [other, f.source]), splice(1, [], { removedCount: 1, outcome: 'canceled' }))
  assert.equal(f.fold().state, 'queued')
})

test('contradictory duplicate or queued consumption cannot release an original', bounded, () => {
  for (const kind of ['queued', 'duplicate', 'reinsert', 'canceled']) {
    const f = fixture(); f.log.events.push(splice(0, [f.source]))
    if (kind !== 'queued') f.log.events.push(splice(1, [], { removedCount: 1,
      ...(kind === 'canceled' ? { outcome: 'canceled' } : {}) }))
    f.log.events.push(row(f.log.events.length, 'user/message', f.source))
    if (kind === 'duplicate') f.log.events.push(row(f.log.events.length, 'user/message', f.source))
    if (kind === 'reinsert') f.log.events.push(splice(f.log.events.length, [f.source]))
    assert.equal(f.fold().state, 'review')
    assert.equal(f.fold().message, undefined)
  }
})

test('an inherited input reinserted in the owned suffix remains ineligible', bounded, () => {
  const f = fixture(); f.log.events.push(splice(0, [f.source]),
    splice(1, [], { removedCount: 1, outcome: 'canceled' }), splice(2, [f.source]),
    splice(3, [], { removedCount: 1 }), row(4, 'user/message', f.source))
  f.log.inheritedEventCount = 1
  assert.equal(f.fold().state, 'review')
})

const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
function controllerFixture(t, overrides = {}) {
  const listeners = new Map(), order = [], calls = [], failures = []
  const session = { header: { id: 'session', cwd: 'synthetic' } }, agent = { id: 'session', session }
  let allowed = true
  const ctx = {
    on(name, callback) {
      if (!listeners.has(name)) listeners.set(name, new Set())
      listeners.get(name).add(callback)
      return () => listeners.get(name).delete(callback)
    },
    sessions: { async flush() { order.push('durable'); return true } },
  }
  const controller = { ctx: { invocation: { peer: { principal: { kind: 'owner' } } } }, commands: {} }
  const approval = { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
    project_only: false, quoted: false, chunked: false, sensitive: [] },
    provenance: { version: 'v1', context: '', sources: [] }, topic: null }
  const options = { controller, ctx, agent, ownerPrimarySession: true, project: 'project', cwd: 'synthetic',
    scopeStamp: 'scope', identity: () => 'scope', isAuthorized: () => allowed, reviewOriginal: () => structuredClone(approval),
    applyExcludedOriginal: async () => {}, onMemoryFailure: code => failures.push(code),
    async prepareOriginal(request, source, reviewed) {
      order.push('prepare')
      return { prepared: true, session_id: request.sessionId, message_id: source.id,
        request_id: request.requestId, source_version: reviewed.provenance.version }
    },
    async storeOriginal(payload) {
      order.push('store'); calls.push(payload)
      return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
    }, ...overrides }
  registerStagedController(controller)
  const binding = bindDshControllerIntake(options)
  t.after(() => binding.dispose())
  const request = { sessionId: agent.id, requestId: 'request', mode: 'queue', content: message().content }
  const source = { kind: 'user', rpcId: 'request' }, actual = { ...message(), source }
  const event = () => {
    for (const callback of listeners.get('session/event') ?? []) callback(session, { type: 'user/message', data: actual })
  }
  async function send({ signal = new AbortController().signal, consume = true } = {}) {
    return enterPrompt(controller, request, signal, async () => {
      let ticket = admitPrompt(controller.commands, request, source, agent, actual)
      if (ticket && typeof ticket.then === 'function') ticket = await ticket
      order.push('dispatch')
      if (consume) event()
      const work = completePrompt(ticket, agent)
      if (work && typeof work.then === 'function') await work
      return { accepted: true }
    })
  }
  return { ctx, controller, agent, binding, order, calls, failures, request, actual, event, send,
    revoke() { allowed = false } }
}

test('prepared controller waits for local preparation before actual dispatch', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = controllerFixture(t, { async prepareOriginal(request, source, approval) {
    entered.resolve(); await release.promise
    return { prepared: true, session_id: request.sessionId, message_id: source.id, request_id: request.requestId,
      source_version: approval.provenance.version }
  } })
  const work = f.send({ consume: false }); await entered.promise
  assert.equal(f.order.includes('dispatch'), false)
  release.resolve(); assert.deepEqual(await work, { accepted: true })
  assert.deepEqual(f.binding.acceptance('request'), { state: 'durable' })
  assert.equal(f.binding.status().prepared, 1)
  assert.equal(f.calls.length, 0)
})

test('prepared controller makes consumption durable before storing the original', bounded, async t => {
  const f = controllerFixture(t)
  await f.send(); await f.binding.flush()
  assert.equal(f.calls.length, 1)
  assert.ok(f.order.indexOf('prepare') < f.order.indexOf('dispatch'))
  assert.ok(f.order.indexOf('durable') < f.order.indexOf('store'))
  assert.equal(f.binding.status().consumptionDurable, 1)
  assert.equal(f.binding.status().stored, 1)
})

test('failed preparation preserves ordinary acceptance and cannot claim durability', bounded, async t => {
  const f = controllerFixture(t, { async prepareOriginal() { throw new Error('PRIVATE-ERROR') } })
  assert.deepEqual(await f.send(), { accepted: true })
  assert.equal(f.order.includes('dispatch'), true)
  assert.equal(f.calls.length, 0)
  assert.equal(f.binding.acceptance('request').state, 'review')
  await assert.rejects(f.binding.flush())
  assert.doesNotMatch(JSON.stringify(f.failures), /PRIVATE-ERROR/)
})

test('failed durable barrier prevents consumption storage and records acceptance review', bounded, async t => {
  const f = controllerFixture(t)
  f.ctx.sessions.flush = async () => { throw new Error('PRIVATE-FLUSH') }
  assert.deepEqual(await f.send(), { accepted: true })
  await assert.rejects(f.binding.flush())
  assert.equal(f.calls.length, 0)
  assert.equal(f.binding.acceptance('request').state, 'review')
  assert.doesNotMatch(JSON.stringify(f.failures), /PRIVATE-FLUSH/)
})

test('a flush without a registered persistence callback cannot report durable', bounded, async t => {
  const f = controllerFixture(t)
  f.ctx.sessions.flush = async () => false
  assert.deepEqual(await f.send(), { accepted: true })
  await assert.rejects(f.binding.flush())
  assert.equal(f.calls.length, 0)
  assert.equal(f.binding.acceptance('request').state, 'review')
  assert.equal(f.binding.status().consumptionDurable, 0)
})

test('revocation while preparation waits stops original admission after it resolves', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = controllerFixture(t, { async prepareOriginal(request, source, approval) {
    entered.resolve(); await release.promise
    return { prepared: true, session_id: request.sessionId, message_id: source.id, request_id: request.requestId,
      source_version: approval.provenance.version }
  } })
  const work = f.send(); await entered.promise; f.revoke(); release.resolve()
  assert.deepEqual(await work, { accepted: true })
  await assert.rejects(f.binding.flush())
  assert.equal(f.calls.length, 0)
  assert.equal(f.binding.acceptance('request').state, 'review')
})

test('scope changes during durable acceptance cannot produce a durable receipt', bounded, async t => {
  const f = controllerFixture(t)
  f.ctx.sessions.flush = async () => { f.controller.commands = {}; return true }
  await f.send({ consume: false })
  assert.equal(f.binding.acceptance('request').state, 'review')
  assert.equal(f.binding.status().durableAccepted, 0)
})

test('session replacement during consumption persistence stops the host storage callback', bounded, async t => {
  const f = controllerFixture(t)
  let flushes = 0
  f.ctx.sessions.flush = async () => {
    if (++flushes === 2) f.agent.session = structuredClone(f.agent.session)
    return true
  }
  await f.send()
  await assert.rejects(f.binding.flush())
  assert.equal(flushes, 2)
  assert.equal(f.calls.length, 0)
  assert.equal(f.binding.status().stored, 0)
  assert.equal(f.binding.status().consumptionDurable, 0)
})
