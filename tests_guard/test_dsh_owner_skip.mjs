import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bindDshOwnerIntake } from '../memory_guard/bridge/dsh_owner_intake.mjs'

const bounded = { timeout: 3000 }
const text = value => [{ type: 'text', text: value }]

function fixture(t, { isAuthorized = () => true } = {}) {
  const listeners = new Map()
  const ctx = {
    on(name, callback) {
      const rows = listeners.get(name) ?? new Set()
      rows.add(callback)
      listeners.set(name, rows)
      return () => rows.delete(callback)
    },
    emit(name, ...args) {
      for (const callback of [...(listeners.get(name) ?? [])]) callback(...args)
    },
  }
  const ownerContext = { invocation: { peer: { principal: { kind: 'owner' } } } }
  const session = { header: { id: 'skip-session', cwd: 'synthetic-cwd' } }
  const agent = { id: session.header.id, session }
  let scopeMatches = true
  const calls = []
  const intake = bindDshOwnerIntake({
    ctx, ownerContext, agent, ownerPrimarySession: true, project: 'synthetic-project',
    cwd: 'synthetic-cwd', scopeStamp: 'synthetic-stamp',
    identity: () => scopeMatches ? 'synthetic-stamp' : 'changed-stamp',
    isAuthorized,
    async storeOriginal(payload, context) {
      calls.push({ payload, context })
      return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
    },
  })
  t.after(() => intake.dispose())
  function input(id = 'skip-message', requestId = 'skip-request') {
    const content = text('synthetic-private-excluded-owner-input')
    return {
      request: { sessionId: session.header.id, requestId, content },
      message: { id, role: 'user', source: { kind: 'user', rpcId: requestId }, content: structuredClone(content) },
      approval: {
        policy: { record: true, withdrawn: false, subagent: false, temporary: false, project_only: false, quoted: false, chunked: false, sensitive: [] },
        provenance: { version: 'synthetic-v1', context: '', sources: [] }, topic: null,
      },
    }
  }
  // The trusted host has already completed its exclusion/withdrawal handling
  // before invoking skip. This fixture covers the event intake boundary only.
  const skip = item => intake.skip(item.request, item.message)
  const admit = item => intake.admit(item.request, item.message, item.approval)
  const event = message => ctx.emit('session/event', session, { type: 'user/message', data: message })
  return { intake, input, skip, admit, event, calls, ctx, session, agent, ownerContext,
    changeScope: () => { scopeMatches = false } }
}

test('skip matches an excluded owner event without storing or poisoning flush', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  assert.equal(f.skip(item), JSON.stringify([f.session.header.id, item.message.id]))
  f.event(item.message)
  const state = await f.intake.flush()
  assert.deepEqual([state.skipped, state.admitted, state.stored, state.filtered, state.rejected], [1, 0, 0, 1, 0])
  assert.equal(f.calls.length, 0)
  assert.deepEqual(state.errors, [])
})

test('skipped entries retain no payload and never expose excluded text', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.skip(item)
  const before = f.intake.status()
  assert.equal(before.retainedPayloads, 0)
  assert.equal(before.awaitingEvent, 0)
  assert.equal(before.pending, 0)
  assert.doesNotMatch(JSON.stringify(before), /synthetic-private-excluded-owner-input/)
  f.event(item.message)
  const after = await f.intake.flush()
  assert.equal(after.retainedPayloads, 0)
  assert.equal(f.calls.length, 0)
})

test('skip and skipped events need no storage grant lookup', bounded, async t => {
  for (const isAuthorized of [() => false, () => { throw new Error('synthetic-private-grant') }]) {
    let grantCalls = 0
    const f = fixture(t, { isAuthorized: admission => { grantCalls++; return isAuthorized(admission) } })
    const item = f.input()
    f.skip(item)
    f.event(item.message)
    await f.intake.flush()
    assert.equal(grantCalls, 0)
    assert.equal(f.calls.length, 0)
  }
})

test('skip rereads live owner invocation', bounded, async t => {
  const f = fixture(t)
  f.ownerContext.invocation = { peer: { principal: { kind: 'guest' } } }
  assert.throws(() => f.skip(f.input()))
  assert.equal(f.intake.status().skipped, 0)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
})

test('skip verifies source ownership, request identity and complete content', bounded, async t => {
  const changes = [
    item => { item.request.sessionId = 'other-session' },
    item => { item.request.requestId = '' },
    item => { item.message.id = '' },
    item => { item.message.role = 'assistant' },
    item => { item.message.source.kind = 'plugin:hindsight' },
    item => { item.message.source.principal = { kind: 'owner' } },
    item => { item.message.source.rpcId = 'other-request' },
    item => { item.message.content = text('different synthetic input') },
    item => { item.request.content = [] },
  ]
  for (const change of changes) {
    const f = fixture(t)
    const item = f.input()
    change(item)
    assert.throws(() => f.skip(item))
    assert.equal(f.intake.status().skipped, 0)
    assert.equal(f.intake.status().retainedPayloads, 0)
    await assert.rejects(f.intake.flush(), AggregateError)
    assert.equal(f.calls.length, 0)
  }
})

test('skip rejects a changed scope before registration', bounded, async t => {
  const f = fixture(t)
  f.changeScope()
  assert.throws(() => f.skip(f.input()))
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
})

test('skip rejects a replaced session object before registration', bounded, async t => {
  const f = fixture(t)
  f.agent.session = { header: { ...f.session.header } }
  assert.throws(() => f.skip(f.input()))
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
})

test('a changed scope after skip still rejects its actual event', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.skip(item)
  f.changeScope()
  f.event(item.message)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.calls.length, 0)
})

test('duplicate skipped events remain excluded and preserve clean flush', bounded, async t => {
  const f = fixture(t)
  const item = f.input()
  f.skip(item)
  f.event(item.message)
  f.event(structuredClone(item.message))
  await f.intake.flush()
  f.event(structuredClone(item.message))
  const state = await f.intake.flush()
  assert.equal(state.skipped, 1)
  assert.equal(state.stored, 0)
  assert.equal(state.rejected, 0)
  assert.equal(f.calls.length, 0)
})

test('a conflicting event cannot use a skipped message identity', bounded, async t => {
  for (const change of [
    message => { message.content = text('synthetic-private-tampered-skip') },
    message => { message.source.rpcId = 'other-request' },
  ]) {
    const f = fixture(t)
    const item = f.input()
    f.skip(item)
    const changed = structuredClone(item.message)
    change(changed)
    f.event(changed)
    await assert.rejects(f.intake.flush(), AggregateError)
    assert.equal(f.calls.length, 0)
    assert.doesNotMatch(JSON.stringify(f.intake.status()), /synthetic-private/)
  }
})

test('skipped message and request identities cannot later be admitted for learning', bounded, async t => {
  for (const secondInput of [f => f.input(), f => f.input('new-message', 'skip-request'), f => f.input('skip-message', 'new-request')]) {
    const f = fixture(t)
    const item = f.input()
    f.skip(item)
    f.event(item.message)
    assert.throws(() => f.admit(secondInput(f)))
    await assert.rejects(f.intake.flush(), AggregateError)
    assert.equal(f.intake.status().admitted, 0)
    assert.equal(f.calls.length, 0)
  }
})

test('skip cannot reuse a registered message or request identity', bounded, async t => {
  for (const registration of ['skip', 'admit']) {
    for (const secondInput of [f => f.input(), f => f.input('new-message', 'skip-request'), f => f.input('skip-message', 'new-request')]) {
      const f = fixture(t)
      const item = f.input()
      f[registration](item)
      assert.throws(() => f.skip(secondInput(f)))
      await assert.rejects(f.intake.flush(), AggregateError)
      assert.equal(f.calls.length, 0)
    }
  }
})

test('normal allowed input following a skipped input still stores exactly once', bounded, async t => {
  const f = fixture(t)
  const excluded = f.input()
  f.skip(excluded)
  f.event(excluded.message)
  const first = await f.intake.flush()
  assert.equal(first.skipped, 1)
  const allowed = f.input('allowed-message', 'allowed-request')
  allowed.request.content = text('Always use synthetic metric units.')
  allowed.message.content = structuredClone(allowed.request.content)
  const turn = f.admit(allowed)
  f.event(allowed.message)
  const state = await f.intake.flush()
  assert.deepEqual([state.skipped, state.admitted, state.stored, state.rejected], [1, 1, 1, 0])
  assert.equal(f.calls.length, 1)
  assert.equal(f.calls[0].payload.source.turn_id, turn)
  assert.doesNotMatch(JSON.stringify(f.calls[0].payload), /synthetic-private-excluded-owner-input/)
})

test('unregistered events remain errors even after another input was skipped', bounded, async t => {
  const f = fixture(t)
  const excluded = f.input()
  f.skip(excluded)
  f.event(excluded.message)
  f.event(f.input('unregistered-message', 'unregistered-request').message)
  await assert.rejects(f.intake.flush(), AggregateError)
  assert.equal(f.intake.status().rejected, 1)
  assert.equal(f.calls.length, 0)
})

test('skip refuses calls after binding disposal', bounded, async t => {
  const f = fixture(t)
  f.intake.dispose()
  assert.throws(() => f.skip(f.input()))
  assert.equal(f.intake.status().retainedPayloads, 0)
  await assert.rejects(f.intake.flush())
  assert.equal(f.calls.length, 0)
})
