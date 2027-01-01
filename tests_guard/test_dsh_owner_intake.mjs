import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bindDshOwnerIntake } from '../memory_guard/bridge/dsh_owner_intake.mjs'

const bounded = { timeout: 3000 }
const text = value => [{ type: 'text', text: value }]

class EventContext {
  listeners = new Map()
  captured = new Map()
  on(name, callback) {
    const rows = this.listeners.get(name) ?? new Set()
    rows.add(callback)
    this.listeners.set(name, rows)
    this.captured.set(name, callback)
    return () => rows.delete(callback)
  }
  emit(name, ...args) {
    for (const callback of [...(this.listeners.get(name) ?? [])]) callback(...args)
  }
  count() { return [...this.listeners.values()].reduce((total, rows) => total + rows.size, 0) }
}

function fixture(t, { store, binding = {}, autoBind = true } = {}) {
  const ctx = new EventContext()
  const ownerContext = { invocation: { peer: { principal: { kind: 'owner' } } } }
  const session = { header: { id: 'session-one', cwd: 'synthetic-cwd' } }
  const agent = { id: 'session-one', session }
  const calls = []
  let identityMode = 'valid'
  let authorized = true
  const identity = () => {
    if (identityMode === 'throws') throw new Error('synthetic-private-identity')
    return identityMode === 'valid' ? 'scope-stamp' : 'changed-stamp'
  }
  const receipt = payload => ({ stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version })
  const options = { ctx, ownerContext, agent, ownerPrimarySession: true, project: 'synthetic-project',
    cwd: 'synthetic-cwd', scopeStamp: 'scope-stamp', identity, isAuthorized: () => authorized,
    storeOriginal: async (payload, context) => {
      calls.push({ payload, context })
      return store ? store(payload, context) : receipt(payload)
    }, ...binding }
  const intake = autoBind ? bindDshOwnerIntake(options) : undefined
  if (intake) t.after(() => intake.dispose())
  function input(id = 'message-one', requestId = 'request-one') {
    const content = text('Always use metric units.')
    return { request: { sessionId: session.header.id, requestId, content },
      message: { id, role: 'user', source: { kind: 'user', rpcId: requestId, clientTimeZone: 'UTC' }, content: structuredClone(content) },
      approval: { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
        project_only: false, quoted: false, chunked: false, sensitive: [] },
        provenance: { version: 'v1', context: '', sources: [] }, topic: { key: 'units', value: 'metric' } } }
  }
  const admit = item => intake.admit(item.request, item.message, item.approval)
  const event = message => ctx.emit('session/event', session, { type: 'user/message', data: message, seq: 5 })
  return { ctx, ownerContext, session, agent, calls, options, intake, input, admit, event, receipt,
    changeIdentity: mode => { identityMode = mode }, changeAuthorization: value => { authorized = value } }
}

test('import alone installs no event listeners', bounded, () => {
  const ctx = new EventContext()
  assert.equal(typeof bindDshOwnerIntake, 'function')
  assert.equal(ctx.count(), 0)
})

test('wrapped SDK agent disposal unwraps original identity without matching only the id', bounded, async t => {
  const f = fixture(t)
  f.ctx.emit('agent/disposed', { agent: { ...f.agent } })
  assert.equal(f.intake.status().disposed, false)
  const item = f.input(); f.admit(item)
  const proxy = { [Symbol.for('cordis.original')]: f.agent }
  f.ctx.emit('agent/disposed', { agent: proxy })
  assert.equal(f.intake.status().disposed, true)
  assert.equal(f.ctx.count(), 0)
  assert.equal(f.intake.status().retainedPayloads, 0)
  await assert.rejects(f.intake.flush())
})

test('explicit primary session is required before registration', bounded, t => {
  for (const ownerPrimarySession of [undefined, false]) {
    const f = fixture(t, { autoBind: false })
    assert.throws(() => bindDshOwnerIntake({ ...f.options, ownerPrimarySession }), /trusted primary owner binding/)
    assert.equal(f.ctx.count(), 0)
  }
})

test('exact admission and actual event produce one immutable host original', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  const turn = f.admit(item)
  f.event(item.message)
  const state = await f.intake.flush()
  assert.equal(f.calls.length, 1)
  const { payload, context } = f.calls[0]
  assert.equal(payload.source.turn_id, turn)
  assert.deepEqual(payload.source.sources, [])
  assert.equal(payload.source.source_client, 'dsh')
  assert.equal(payload.source.text, item.request.content[0].text)
  assert.equal(payload.candidate.quote, payload.source.text)
  assert.equal(payload.admission.owner, true)
  assert.equal(context.signal.aborted, false)
  assert.ok(Object.isFrozen(payload) && Object.isFrozen(payload.source) && Object.isFrozen(payload.source.sensitive))
  assert.deepEqual([state.admitted, state.stored, state.pending, state.errors.length], [1, 1, 0, 0])
})

test('every admission reads the current owner invocation', bounded, async t => {
  const f = fixture(t)
  f.admit(f.input())
  f.ownerContext.invocation = { peer: { principal: { kind: 'guest' } } }
  assert.throws(() => f.admit(f.input('message-two', 'request-two')), /Admission rejected/)
  assert.equal(f.calls.length, 0)
  await assert.rejects(f.intake.flush(), AggregateError)
})

test('missing source policy and excluded child policies fail admission', bounded, async t => {
  for (const change of [p => { delete p.subagent }, p => { p.subagent = true }, p => { p.record = false }, p => { p.withdrawn = true }]) {
    const f = fixture(t)
    const item = f.input()
    change(item.approval.policy)
    assert.throws(() => f.admit(item), /Admission rejected/)
    assert.equal(f.calls.length, 0)
    await assert.rejects(f.intake.flush(), AggregateError)
  }
})

test('scope changes and throwing identity functions prevent admission without private details', bounded, async t => {
  for (const mode of ['changed', 'throws']) {
    const f = fixture(t)
    f.changeIdentity(mode)
    assert.throws(() => f.admit(f.input()), /Admission rejected/)
    assert.doesNotMatch(JSON.stringify(f.intake.status()), /synthetic-private/)
    await assert.rejects(f.intake.flush(), AggregateError)
    assert.equal(f.calls.length, 0)
  }
})

test('scope changes between the event and queued host callback prevent storage', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  f.changeIdentity('changed')
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
  assert.equal(f.intake.status().stored, 0)
})

test('admission rejects mismatched request content and message source', bounded, async t => {
  for (const change of [m => { m.content = text('different') }, m => { m.source.rpcId = 'other-request' }, m => { m.role = 'assistant' }]) {
    const f = fixture(t)
    const item = f.input()
    change(item.message)
    assert.throws(() => f.admit(item), /Admission rejected/)
    assert.equal(f.calls.length, 0)
    await assert.rejects(f.intake.flush(), AggregateError)
  }
})

test('an unattested user event never becomes an original', bounded, async t => {
  const f = fixture(t)
  f.event(f.input().message)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
  assert.equal(f.intake.status().rejected, 1)
})

test('duplicate identical events write once and tampering with a stored identity is rejected', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  f.event(structuredClone(item.message))
  await f.intake.flush()
  f.event(structuredClone(item.message))
  await f.intake.flush()
  assert.equal(f.calls.length, 1)
  assert.equal(f.intake.status().duplicate, 2)
  const tampered = structuredClone(item.message)
  tampered.content = text('synthetic-private-changed')
  f.event(tampered)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 1)
  assert.doesNotMatch(JSON.stringify(f.intake.status()), /synthetic-private/)
})

test('request IDs cannot register a second message within a binding', bounded, async t => {
  const f = fixture(t)
  f.admit(f.input())
  assert.throws(() => f.admit(f.input('message-two', 'request-one')), /Admission rejected/)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.intake.status().admitted, 1)
})

test('plugin, goal, assistant, tool and other session events are excluded', bounded, async t => {
  const f = fixture(t)
  for (const [role, kind] of [['user', 'plugin:hindsight'], ['user', 'goal'], ['assistant', 'user'], ['tool', 'user']]) {
    const message = f.input().message
    message.role = role
    message.source.kind = kind
    f.event(message)
  }
  f.ctx.emit('session/event', { header: { ...f.session.header } }, { type: 'user/message', data: f.input().message })
  f.ctx.emit('session/event', f.session, { type: 'assistant/message', data: f.input().message })
  const state = await f.intake.flush()
  assert.equal(state.filtered, 4)
  assert.equal(state.rejected, 0)
  assert.equal(f.calls.length, 0)
})

test('asynchronous storage failure remains visible without retaining exception details', bounded, async t => {
  const marker = 'synthetic-private-host-error'
  const f = fixture(t, { store: async () => { throw new Error(marker) } })
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  await assert.rejects(f.intake.flush(), error => {
    assert.ok(error instanceof AggregateError)
    assert.ok(error.errors.length > 0)
    assert.doesNotMatch(error.message + JSON.stringify(error.errors, Object.getOwnPropertyNames(Error.prototype)), /synthetic-private/)
    for (const detail of error.errors) assert.equal(detail.cause, undefined)
    return true
  })
  assert.doesNotMatch(JSON.stringify(f.intake.status()), /synthetic-private/)
  assert.equal(f.intake.status().stored, 0)
})

test('mismatched successful host receipts remain failures', bounded, async t => {
  const f = fixture(t, { store: async () => ({ stored: true, turn_id: 'other-turn', source_version: 'v1' }) })
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.intake.status().stored, 0)
})

test('cancelled admission cannot consume a later user event', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.admit(item)
  assert.equal(f.intake.status().retainedPayloads, 1)
  f.intake.cancel(item.message.id)
  assert.equal(f.intake.status().retainedPayloads, 0)
  f.event(item.message)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.intake.status().cancelled, 1)
  assert.equal(f.calls.length, 0)
})

test('disposal rejects queued work, unregisters listeners and refuses captured late events', bounded, async t => {
  const f = fixture(t)
  const late = f.ctx.captured.get('session/event')
  const first = f.input(), second = f.input('message-two', 'request-two')
  for (const item of [first, second]) { f.admit(item); f.event(item.message) }
  f.intake.dispose()
  assert.equal(f.ctx.count(), 0)
  late(f.session, { type: 'user/message', data: first.message })
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
  assert.equal(f.intake.status().stored, 0)
  assert.equal(f.intake.status().disposed, true)
  assert.throws(() => f.admit(f.input('late-message', 'late-request')), /Admission rejected/)
})

test('disposal aborts in-flight callbacks and never reports their late receipt as stored', bounded, async t => {
  let startedResolve, signalSeen, release
  const started = new Promise(resolve => { startedResolve = resolve })
  const pending = new Promise(resolve => { release = resolve })
  const f = fixture(t, { store: async (payload, { signal }) => {
    signalSeen = signal
    startedResolve()
    await pending
    return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
  } })
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  await started
  f.intake.dispose()
  assert.equal(signalSeen.aborted, true)
  release()
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 1)
  assert.equal(f.intake.status().stored, 0)
  assert.equal(f.ctx.count(), 0)
})

test('scope changes during storage prevent an acknowledged success from being reported as stored', bounded, async t => {
  let announce, release
  const started = new Promise(resolve => { announce = resolve })
  const waiting = new Promise(resolve => { release = resolve })
  const f = fixture(t, { store: async payload => {
    announce()
    await waiting
    return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
  } })
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  await started
  f.changeIdentity('throws')
  release()
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 1)
  assert.equal(f.intake.status().stored, 0)
  assert.doesNotMatch(JSON.stringify(f.intake.status()), /synthetic-private/)
})

test('agent disposal closes only its own bound lifetime', bounded, async t => {
  const f = fixture(t)
  f.ctx.emit('agent/disposed', { id: f.agent.id })
  assert.equal(f.intake.status().disposed, false)
  f.ctx.emit('agent/disposed', f.agent)
  assert.equal(f.intake.status().disposed, true)
  assert.equal(f.ctx.count(), 0)
  await assert.rejects(f.intake.flush(), /disposed/)
})

test('binding requires an explicit synchronous authorization callback', bounded, t => {
  const f = fixture(t, { autoBind: false })
  for (const isAuthorized of [undefined, null, true]) {
    assert.throws(() => bindDshOwnerIntake({ ...f.options, isAuthorized }))
    assert.equal(f.ctx.count(), 0)
  }
})

test('authorization callback receives immutable admission and is rechecked through storage', bounded, async t => {
  const admissions = []
  const f = fixture(t, { binding: { isAuthorized: admission => {
    admissions.push(admission)
    assert.equal(admission.owner, true)
    assert.ok(Object.isFrozen(admission))
    return true
  } } })
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  await f.intake.flush()
  assert.equal(f.calls.length, 1)
  assert.ok(admissions.length >= 3)
  assert.ok(admissions.every(admission => admission === admissions[0]))
})

test('false, asynchronous and throwing authorization fail admission with a fixed visible error', bounded, async t => {
  for (const isAuthorized of [() => false, () => Promise.resolve(true), () => Promise.reject(new Error('synthetic-private-rejected-authorization')), () => { throw new Error('synthetic-private-authorization') }]) {
    const f = fixture(t, { binding: { isAuthorized } })
    assert.throws(() => f.admit(f.input()), /^Error: Admission rejected$/)
    assert.deepEqual(f.intake.status().errors, ['Admission rejected'])
    await assert.rejects(f.intake.flush(), error => {
      assert.ok(error instanceof AggregateError)
      assert.equal(error.errors[0].message, 'Admission rejected')
      assert.equal(error.errors[0].cause, undefined)
      assert.doesNotMatch(error.message + JSON.stringify(error.errors), /synthetic-private/)
      return true
    })
    assert.equal(f.calls.length, 0)
  }
})

test('authorization revoked before the actual event prevents storage', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.admit(item)
  f.changeAuthorization(false)
  f.event(item.message)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
  assert.equal(f.intake.status().stored, 0)
  assert.ok(f.intake.status().errors.includes('User event rejected'))
})

test('authorization revoked while a host callback is queued prevents storage', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  f.changeAuthorization(false)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
  assert.equal(f.intake.status().stored, 0)
  assert.ok(f.intake.status().errors.includes('Host intake failed'))
})

test('authorization revoked during asynchronous storage prevents reporting a late receipt as stored', bounded, async t => {
  let announce, release
  const started = new Promise(resolve => { announce = resolve })
  const waiting = new Promise(resolve => { release = resolve })
  const f = fixture(t, { store: async payload => {
    announce()
    await waiting
    return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
  } })
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  await started
  f.changeAuthorization(false)
  release()
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 1)
  assert.equal(f.intake.status().stored, 0)
  assert.ok(f.intake.status().errors.includes('Host intake failed'))
})

test('cancelled queued admission releases retained payload before the callback runs', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  assert.equal(f.intake.status().pending, 1)
  f.intake.cancel(item.message.id)
  assert.equal(f.intake.status().retainedPayloads, 0)
  assert.equal(f.intake.status().cancelled, 1)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
  assert.equal(f.intake.status().stored, 0)
})

test('cancelled in-flight admission aborts its own signal and releases retained payload', bounded, async t => {
  let announce, release, signalSeen
  const started = new Promise(resolve => { announce = resolve })
  const waiting = new Promise(resolve => { release = resolve })
  const f = fixture(t, { store: async (payload, { signal }) => {
    signalSeen = signal
    announce()
    await waiting
    return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
  } })
  const item = f.input()
  f.admit(item)
  f.event(item.message)
  await started
  assert.equal(signalSeen.aborted, false)
  f.intake.cancel(item.message.id)
  assert.equal(signalSeen.aborted, true)
  assert.equal(f.intake.status().retainedPayloads, 0)
  assert.equal(f.intake.status().cancelled, 1)
  release()
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 1)
  assert.equal(f.intake.status().stored, 0)
})

test('each stored admission receives a separate abort signal', bounded, async t => {
  const f = fixture(t)
  const first = f.input(), second = f.input('message-two', 'request-two')
  f.admit(first)
  f.event(first.message)
  await f.intake.flush()
  f.admit(second)
  f.event(second.message)
  await f.intake.flush()
  assert.equal(f.calls.length, 2)
  assert.notEqual(f.calls[0].context.signal, f.calls[1].context.signal)
  assert.equal(f.calls[0].context.signal.aborted, false)
  assert.equal(f.calls[1].context.signal.aborted, false)
})

test('malformed admission exposes only fixed errors through status and flush', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  Object.defineProperty(item.approval, 'policy', { get() { throw new Error('synthetic-private-policy') } })
  assert.throws(() => f.admit(item), /^Error: Admission rejected$/)
  assert.deepEqual(f.intake.status().errors, ['Admission rejected'])
  assert.doesNotMatch(JSON.stringify(f.intake.status()), /synthetic-private/)
  await assert.rejects(f.intake.flush(), error => {
    assert.ok(error instanceof AggregateError)
    assert.deepEqual(error.errors.map(detail => detail.message), ['Admission rejected'])
    assert.ok(error.errors.every(detail => detail.cause === undefined))
    assert.doesNotMatch(error.message + JSON.stringify(error.errors, Object.getOwnPropertyNames(Error.prototype)), /synthetic-private/)
    return true
  })
  assert.equal(f.calls.length, 0)
})

test('flush exposes admitted originals whose actual event never arrived', bounded, async t => {
  const f = fixture(t)
  f.admit(f.input())
  assert.equal(f.intake.status().awaitingEvent, 1)
  await assert.rejects(f.intake.flush(), error => {
    assert.ok(error instanceof AggregateError)
    assert.ok(error.errors.some(detail => detail.message === 'Original event missing'))
    return true
  })
  assert.equal(f.calls.length, 0)
  assert.equal(f.intake.status().stored, 0)
  assert.ok(f.intake.status().errors.includes('Original event missing'))
})

test('null approval, undefined policy and empty request identity fail visibly through flush', bounded, async t => {
  for (const change of [
    item => { item.approval = null },
    item => { item.approval.policy = undefined },
    item => { item.request.requestId = '' },
  ]) {
    const f = fixture(t)
    const item = f.input()
    change(item)
    assert.throws(() => f.admit(item), /^Error: Admission rejected$/)
    assert.deepEqual(f.intake.status().errors, ['Admission rejected'])
    await assert.rejects(f.intake.flush(), error => {
      assert.ok(error instanceof AggregateError)
      assert.deepEqual(error.errors.map(detail => detail.message), ['Admission rejected'])
      return true
    })
    assert.equal(f.calls.length, 0)
    assert.equal(f.intake.status().retainedPayloads, 0)
  }
})
