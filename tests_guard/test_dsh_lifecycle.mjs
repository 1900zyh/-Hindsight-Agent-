import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createDshLifecycle } from '../memory_guard/bridge/dsh_lifecycle.mjs'
import { registerStagedController, enterPrompt, admitPrompt, completePrompt } from '../memory_guard/bridge/dsh_controller.mjs'
import { preparedMessageDigest } from '../memory_guard/bridge/dsh_recovery.mjs'

const bounded = { timeout: 5000 }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
const original = (session = 'old', id = 'message', request = 'request') => ({ id, role: 'user',
  content: [{ type: 'text', text: 'Synthetic original' }], source: { kind: 'user', rpcId: request } })
const descriptor = (message = original(), session = 'old') => ({ sequence: 1,
  turn_id: JSON.stringify([session, message.id]), source_version: 'v1', message_digest: preparedMessageDigest(message),
  admission: { session_id: session, message_id: message.id, request_id: message.source.rpcId,
    owner: true, primary_session: true, scope_identity: 'scope' } })
const row = (seq, type, data) => ({ seq, type, data })
function logFor(kind = 'consumed', message = original(), session = 'old') {
  const events = [row(0, 'agent/inbox/spliced', { target: 'next-turn', start: 0, inserted: [message] })]
  if (kind !== 'queued') events.push(row(1, 'agent/inbox/spliced', { target: 'next-turn', start: 0,
    removedCount: 1, inserted: [], ...(kind === 'removed' ? { outcome: 'canceled' } : {}) }))
  if (kind === 'consumed' || kind === 'changed') {
    const consumed = structuredClone(message)
    if (kind === 'changed') consumed.content[0].text = 'Edited body'
    events.push(row(2, 'user/message', consumed))
  }
  return { header: { id: session, cwd: 'synthetic' }, inheritedEventCount: 0, events }
}
function fixture(t, options = {}) {
  const listeners = new Map(), calls = [], opened = [], closed = [], failures = []
  let allowed = true, stamp = 'scope', items = options.items ?? [descriptor()]
  const logs = new Map([['old', logFor(options.kind ?? 'consumed')]])
  const session = { header: { id: 'session', cwd: 'synthetic' } }, agent = { id: 'session', session }
  const ctx = {
    on(name, callback) {
      if (!listeners.has(name)) listeners.set(name, new Set())
      listeners.get(name).add(callback)
      return () => listeners.get(name).delete(callback)
    },
    sessions: { async flush() { return true } },
    sessionPersistence: { async open(id, mode) {
      opened.push({ id, mode })
      if (options.open) await options.open(id)
      const log = logs.get(id)
      if (!log) throw new Error('Missing synthetic log')
      return { header: log.header, inheritedEventCount: log.inheritedEventCount,
        async read() { if (options.read) await options.read(); return { events: log.events } },
        async close() { closed.push(id); if (options.close) await options.close() } }
    } },
  }
  let unloadController
  const controller = { ctx: { invocation: { peer: { principal: { kind: 'owner' } } },
    effect(callback) { unloadController = callback() } }, commands: {} }
  registerStagedController(controller)
  const approval = { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
    project_only: false, quoted: false, chunked: false, sensitive: [] },
    provenance: { version: 'v1', context: '', sources: [] }, topic: null }
  async function request(op, payload, { signal }) {
    calls.push({ op, payload, signal })
    if (options.request) {
      const overridden = await options.request(op, payload, { signal })
      if (overridden !== undefined) return overridden
    }
    signal.throwIfAborted()
    if (op === 'pending') return { status: 'ok', items }
    if (op === 'prepare') return { status: 'prepared', sequence: 2, turn_id: payload.source.turn_id, source_version: payload.source.version }
    if (op === 'qualify') return { qualified: true, turn_id: payload.turn_id, source_version: payload.source_version }
    if (op === 'observe') return { stored: true, turn_id: payload.turn_id, source_version: payload.source_version }
    if (op === 'excluded') return { excluded: true }
    throw new Error('Unexpected operation')
  }
  const lifecycleOptions = { ctx, controller, agent, ownerPrimarySession: true, project: 'project', cwd: 'synthetic',
    scopeStamp: 'scope', identity: () => stamp, request, isAuthorized: () => allowed,
    reviewOriginal: () => structuredClone(approval), onMemoryFailure: code => failures.push(code) }
  const lifecycle = createDshLifecycle({ ...lifecycleOptions, ...options.lifecycle })
  t.after(() => lifecycle.shutdown())
  const actual = original('session', 'new-message', 'new-request')
  const input = { sessionId: 'session', requestId: 'new-request', mode: 'queue', content: actual.content }
  async function send({ consume = true, signal = new AbortController().signal } = {}) {
    return enterPrompt(controller, input, signal, async () => {
      let ticket = admitPrompt(controller.commands, input, actual.source, agent, actual)
      if (ticket && typeof ticket.then === 'function') ticket = await ticket
      logs.set('session', logFor(consume ? 'consumed' : 'queued', actual, 'session'))
      if (consume) for (const callback of listeners.get('session/event') ?? []) callback(session, { type: 'user/message', data: actual })
      const completion = completePrompt(ticket, agent)
      if (completion && typeof completion.then === 'function') await completion
      return { accepted: true }
    })
  }
  return { lifecycle, calls, opened, closed, logs, approval, failures, listeners, agent, session, actual, input, send, ctx,
    revokeGrant() { allowed = false }, changeScope() { stamp = 'other' }, setItems(value) { items = value },
    lifecycleOptions, unloadController: () => unloadController() }
}

test('host startup automatically discovers reads folds and delivers consumed history', bounded, async t => {
  const f = fixture(t)
  const result = await f.lifecycle.start()
  assert.equal(result[0].stored, true)
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'observe'])
  assert.deepEqual(f.opened, [{ id: 'old', mode: 'read' }])
  assert.deepEqual(f.closed, ['old'])
  const observation = f.calls[1].payload
  assert.equal(observation.sequence, 1)
  assert.equal(observation.observed_sequence, 2)
  assert.equal(observation.eventCount, 3)
  assert.equal(observation.publicRead, true)
  assert.equal(observation.durable, true)
  assert.equal(f.lifecycle.status().state, 'running')
})

for (const kind of ['queued', 'changed', 'removed', 'review']) {
  test('startup keeps ' + kind + ' history away from original delivery', bounded, async t => {
    const f = fixture(t, { kind })
    const result = await f.lifecycle.start()
    assert.equal(result[0].status, kind)
    assert.deepEqual(f.calls.map(item => item.op), ['pending'])
    assert.equal(f.lifecycle.status().stored, 0)
  })
}

test('past admissions do not restore a fresh grant or open private logs', bounded, async t => {
  const f = fixture(t); f.revokeGrant()
  assert.equal((await f.lifecycle.start())[0].status, 'unauthorized')
  assert.deepEqual(f.opened, [])
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('async authorization is rejected without opening a log', bounded, async t => {
  const f = fixture(t, { lifecycle: { isAuthorized: async () => true } })
  assert.equal((await f.lifecycle.start())[0].status, 'unauthorized')
  assert.deepEqual(f.opened, [])
})

test('authorization revoked during public read prevents observe and closes handle', bounded, async t => {
  let f
  f = fixture(t, { read: async () => f.revokeGrant() })
  assert.equal((await f.lifecycle.start())[0].status, 'unauthorized')
  assert.deepEqual(f.closed, ['old'])
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('scope changed while closing public read prevents observe', bounded, async t => {
  let f
  f = fixture(t, { close: async () => f.changeScope() })
  await assert.rejects(f.lifecycle.start(), /scope unavailable/)
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('primary session object replacement during read prevents observe', bounded, async t => {
  let f
  f = fixture(t, { read: async () => { f.agent.session = { header: f.session.header } } })
  await assert.rejects(f.lifecycle.start(), /scope unavailable/)
  assert.deepEqual(f.closed, ['old'])
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('foreign persisted checkout is rejected before original release', bounded, async t => {
  const f = fixture(t, { lifecycle: { identity: (_client, _project, cwd) => cwd === 'synthetic' ? 'scope' : 'other' } })
  f.logs.get('old').header.cwd = 'foreign'
  assert.equal((await f.lifecycle.start())[0].status, 'review')
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('inherited input never produces an original observation', bounded, async t => {
  const f = fixture(t); f.logs.get('old').inheritedEventCount = 1
  assert.equal((await f.lifecycle.start())[0].status, 'review')
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('duplicate or malformed discovery aborts startup before log access', bounded, async t => {
  const f = fixture(t, { items: [descriptor(), descriptor()] })
  await assert.rejects(f.lifecycle.start(), /Duplicate preparation descriptor/)
  assert.deepEqual(f.opened, [])
})

test('unknown observation receipt stops without retrying the engine handoff', bounded, async t => {
  const f = fixture(t, { request: async op => op === 'observe' ? { stored: false, status: 'review' } : undefined })
  assert.equal((await f.lifecycle.start())[0].status, 'review')
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'observe'])
  assert.equal(f.lifecycle.status().state, 'running')
})

test('startup is idempotent and concurrent recover cannot share or cancel another caller', bounded, async t => {
  const f = fixture(t)
  const first = f.lifecycle.start(), second = f.lifecycle.start()
  assert.equal(first, second)
  await first
  assert.equal(f.calls.filter(item => item.op === 'pending').length, 1)
  const a = f.lifecycle.recover(), b = f.lifecycle.recover()
  await assert.rejects(b, /recovery busy/)
  await a
  assert.equal(f.calls.filter(item => item.op === 'pending').length, 2)
})

test('shutdown aborts in-flight transport and waits for its actual settlement', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = fixture(t, { request: async (op, payload, { signal }) => {
    if (op === 'observe') { entered.resolve(signal); await release.promise; signal.throwIfAborted() }
  } })
  const work = f.lifecycle.start(); work.catch(() => {})
  const signal = await entered.promise
  let finished = false
  const closing = f.lifecycle.shutdown().then(result => { finished = true; return result })
  await Promise.resolve()
  assert.equal(signal.aborted, true)
  assert.equal(finished, false)
  release.resolve()
  await assert.rejects(work)
  const status = await closing
  assert.equal(status.state, 'closed')
  assert.equal(status.pending, 0)
  assert.equal(status.stored, 0)
  assert.ok([...f.listeners.values()].every(set => set.size === 0))
})

test('new actual owner input is prepared before storage with an independent durable log read', bounded, async t => {
  const f = fixture(t, { items: [] })
  await f.lifecycle.start()
  assert.deepEqual(await f.send(), { accepted: true })
  await f.lifecycle.flush()
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'prepare', 'observe'])
  assert.equal(f.calls[1].payload.source.text, f.actual.content[0].text)
  assert.equal(f.calls[1].payload.message_digest, preparedMessageDigest(f.actual))
  assert.deepEqual(f.opened, [{ id: 'session', mode: 'read' }])
  assert.equal(f.lifecycle.acceptance('new-request').state, 'durable')
  assert.equal(f.lifecycle.status().intake.stored, 1)
})

test('queued new owner input remains prepared and shutdown does not report it saved', bounded, async t => {
  const f = fixture(t, { items: [] })
  await f.lifecycle.start(); await f.send({ consume: false })
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'prepare'])
  assert.equal(f.lifecycle.status().intake.awaitingEvent, 1)
  const status = await f.lifecycle.shutdown()
  assert.equal(status.stored, 0)
  assert.equal(status.intake.stored, 0)
  assert.deepEqual(f.failures, [])
})

test('excluded owner input persists its privacy restriction without preparation or delivery', bounded, async t => {
  const f = fixture(t, { items: [] })
  f.approval.policy.record = false
  await f.lifecycle.start(); await f.send(); await f.lifecycle.flush()
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'excluded'])
  assert.equal(f.calls[1].payload.source.record, false)
  assert.equal(f.lifecycle.status().intake.skipped, 1)
})

test('agent disposal immediately revokes the lifecycle and detaches listeners', bounded, async t => {
  const f = fixture(t, { items: [] }); await f.lifecycle.start()
  for (const listener of [...f.listeners.get('agent/disposed')]) listener(f.agent)
  assert.equal(f.lifecycle.status().state, 'revoked')
  await assert.rejects(f.lifecycle.recover())
  assert.ok([...f.listeners.values()].every(set => set.size === 0))
})

test('SDK wrapped disposal uses original agent identity and leaves same-id impostors untouched', bounded, async t => {
  const f = fixture(t, { items: [] }); await f.lifecycle.start()
  for (const listener of [...f.listeners.get('agent/disposed')]) listener({ agent: { ...f.agent } })
  assert.equal(f.lifecycle.status().state, 'running')
  const proxy = { [Symbol.for('cordis.original')]: f.agent }
  for (const listener of [...f.listeners.get('agent/disposed')]) listener({ agent: proxy })
  assert.equal(f.lifecycle.status().state, 'revoked')
  const count = f.calls.length
  await assert.rejects(f.lifecycle.beforeRead())
  await assert.rejects(f.lifecycle.recover())
  assert.equal(f.calls.length, count)
  assert.ok([...f.listeners.values()].every(set => set.size === 0))
})

test('controller unload immediately revokes lifecycle reads and recovery without more RPCs', bounded, async t => {
  const f = fixture(t, { items: [] }); await f.lifecycle.start()
  f.unloadController()
  assert.equal(f.lifecycle.status().state, 'revoked')
  const count = f.calls.length
  await assert.rejects(f.lifecycle.beforeRead())
  await assert.rejects(f.lifecycle.recover())
  assert.equal(f.calls.length, count)
})

test('controller unload aborts an in-flight historical recovery immediately', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async (op, payload, { signal }) => {
      if (op === 'qualify') { entered.resolve(signal); await release.promise }
    } })
  await f.lifecycle.start(); f.setItems([descriptor()])
  const recovering = f.lifecycle.recover(); recovering.catch(() => {})
  try {
    const signal = await entered.promise
    f.unloadController()
    assert.equal(signal.aborted, true)
    assert.equal(f.lifecycle.status().state, 'revoked')
    release.resolve()
    await assert.rejects(recovering)
    assert.equal(f.calls.some(row => row.op === 'observe'), false)
  } finally { release.resolve() }
})

test('record grant revocation still permits current owner to persist a restrictive exclusion', bounded, async t => {
  const f = fixture(t, { items: [] }); await f.lifecycle.start()
  f.approval.policy.record = false; f.revokeGrant()
  await f.send(); await f.lifecycle.flush()
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'excluded'])
  assert.equal(f.lifecycle.status().intake.skipped, 1)
})

test('session persistence service replacement during read prevents delivery', bounded, async t => {
  let f
  f = fixture(t, { read: async () => { f.ctx.sessionPersistence = { open() {} } } })
  await assert.rejects(f.lifecycle.start(), /scope unavailable/)
  assert.deepEqual(f.closed, ['old'])
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('one prompt cancellation prevents observe from returning a saved receipt', bounded, async t => {
  const entered = deferred(), release = deferred(), abort = new AbortController()
  const f = fixture(t, { items: [], request: async (op, payload, { signal }) => {
    if (op === 'observe') { entered.resolve(signal); await release.promise; signal.throwIfAborted() }
  } })
  await f.lifecycle.start(); await f.send({ signal: abort.signal })
  const signal = await entered.promise
  abort.abort()
  assert.equal(signal.aborted, true)
  release.resolve()
  await assert.rejects(f.lifecycle.flush())
  assert.equal(f.lifecycle.status().stored, 0)
  assert.equal(f.lifecycle.status().intake.stored, 0)
})

test('malformed topic is rejected before preparing a new original', bounded, async t => {
  const f = fixture(t, { items: [] }); f.approval.topic = { key: 'driver', value: 7 }
  await f.lifecycle.start(); await f.send()
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
  assert.equal(f.lifecycle.acceptance('new-request').state, 'review')
})

test('one uncertain engine handoff remains review while other startup originals continue', bounded, async t => {
  const second = original('other', 'message-two', 'request-two')
  const f = fixture(t, { items: [descriptor(), descriptor(second, 'other')],
    request: async (op, payload) => op === 'observe' && payload.admission.session_id === 'old'
      ? { stored: false, status: 'review' } : undefined })
  f.logs.set('other', logFor('consumed', second, 'other'))
  const outcomes = await f.lifecycle.start()
  assert.deepEqual(outcomes.map(item => item.stored), [false, true])
  assert.equal(outcomes[0].status, 'review')
  assert.equal(f.calls.filter(item => item.op === 'observe').length, 2)
  assert.equal(f.lifecycle.status().state, 'running')
  assert.equal(f.lifecycle.status().stored, 1)
})

test('one unavailable historical log remains review while another original is recovered', bounded, async t => {
  const second = original('other', 'message-two', 'request-two')
  const f = fixture(t, { items: [descriptor(), descriptor(second, 'other')] })
  f.logs.delete('old'); f.logs.set('other', logFor('consumed', second, 'other'))
  const outcomes = await f.lifecycle.start()
  assert.equal(outcomes[0].status, 'review')
  assert.equal(outcomes[1].stored, true)
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'observe'])
})

test('explicit recovery cancellation aborts its own observe and leaves the host usable', bounded, async t => {
  const entered = deferred(), release = deferred(), abort = new AbortController()
  const f = fixture(t, { items: [], request: async (op, payload, { signal }) => {
    if (op === 'observe') { entered.resolve(signal); await release.promise; signal.throwIfAborted() }
  } })
  await f.lifecycle.start(); f.setItems([descriptor()])
  const work = f.lifecycle.recover({ signal: abort.signal }); work.catch(() => {})
  const transportSignal = await entered.promise
  abort.abort()
  assert.equal(transportSignal.aborted, true)
  release.resolve()
  await assert.rejects(work)
  assert.equal(f.lifecycle.status().state, 'running')
  assert.equal(f.lifecycle.status().stored, 0)
  f.setItems([])
  assert.deepEqual(await f.lifecycle.recover(), [])
})

test('a rejected concurrent recovery cannot cancel the active recovery owner', bounded, async t => {
  const entered = deferred(), release = deferred(), other = new AbortController()
  const f = fixture(t, { items: [], request: async (op, payload, { signal }) => {
    if (op === 'observe') { entered.resolve(signal); await release.promise }
  } })
  await f.lifecycle.start(); f.setItems([descriptor()])
  const first = f.lifecycle.recover(), signal = await entered.promise
  await assert.rejects(f.lifecycle.recover({ signal: other.signal }), /recovery busy/)
  other.abort()
  assert.equal(signal.aborted, false)
  release.resolve()
  assert.equal((await first)[0].stored, true)
})

test('uncertain delivery of a new owner original cannot produce intake storage success', bounded, async t => {
  const f = fixture(t, { items: [], request: async op => op === 'observe' ? { stored: false, status: 'review' } : undefined })
  await f.lifecycle.start(); await f.send()
  await assert.rejects(f.lifecycle.flush())
  assert.equal(f.lifecycle.status().stored, 0)
  assert.equal(f.lifecycle.status().intake.stored, 0)
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'prepare', 'observe'])
})

test('next read waits for locally qualified consumed input before remote delivery', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async (op, payload, { signal }) => {
      if (op === 'qualify') { entered.resolve(signal); await release.promise }
    } })
  await f.lifecycle.start()
  try {
    await f.send()
    await entered.promise
    let readFinished = false
    const reading = f.lifecycle.beforeRead().then(() => { readFinished = true })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(readFinished, false)
    assert.equal(f.calls.some(item => item.op === 'observe'), false)
    release.resolve()
    await reading
    await f.lifecycle.flush()
    assert.deepEqual(f.calls.map(item => item.op), ['pending', 'prepare', 'qualify', 'observe'])
    assert.equal(f.lifecycle.status().intake.stored, 1)
  } finally { release.resolve() }
})

test('remote original delivery does not delay the local next read barrier', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async op => { if (op === 'observe') { entered.resolve(); await release.promise } } })
  await f.lifecycle.start()
  try {
    await f.send()
    await entered.promise
    assert.equal(f.lifecycle.status().stored, 0)
    await f.lifecycle.beforeRead()
    assert.equal(f.lifecycle.status().stored, 0)
    assert.equal(f.calls.filter(item => item.op === 'qualify').length, 1)
  } finally { release.resolve() }
  await f.lifecycle.flush()
  assert.equal(f.lifecycle.status().stored, 1)
})

test('cancelled owner during consumption flush cannot qualify or unblock a read', bounded, async t => {
  const entered = deferred(), release = deferred(), abort = new AbortController()
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true } })
  await f.lifecycle.start()
  f.ctx.sessions.flush = async () => { entered.resolve(); await release.promise; return true }
  const sending = f.send({ signal: abort.signal })
  sending.catch(() => {})
  try {
    await entered.promise
    abort.abort()
    release.resolve()
    await sending
    await assert.rejects(f.lifecycle.beforeRead())
    await assert.rejects(f.lifecycle.flush())
    assert.equal(f.calls.some(item => item.op === 'qualify'), false)
    assert.equal(f.calls.some(item => item.op === 'observe'), false)
    assert.equal(f.lifecycle.status().stored, 0)
  } finally { release.resolve() }
})

test('owner cancellation while qualifying invalidates its successful local receipt', bounded, async t => {
  const entered = deferred(), release = deferred(), abort = new AbortController()
  let confirmed = 0
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async (op, payload, { signal }) => {
      if (op === 'qualify') {
        entered.resolve(signal); await release.promise
        if (!signal.aborted) confirmed++
        return { qualified: true, turn_id: payload.turn_id, source_version: payload.source_version }
      }
    } })
  await f.lifecycle.start()
  try {
    await f.send({ signal: abort.signal })
    const signal = await entered.promise
    const reading = f.lifecycle.beforeRead()
    reading.catch(() => {})
    abort.abort()
    assert.equal(signal.aborted, true)
    release.resolve()
    await assert.rejects(reading)
    await assert.rejects(f.lifecycle.flush())
    assert.equal(confirmed, 0)
    assert.equal(f.calls.some(item => item.op === 'observe'), false)
  } finally { release.resolve() }
})

test('queued owner inputs never add a local qualification barrier', bounded, async t => {
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true } })
  await f.lifecycle.start()
  await f.send({ consume: false })
  await f.lifecycle.beforeRead()
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'prepare'])
  assert.equal(f.lifecycle.status().intake.awaitingEvent, 1)
  assert.equal(f.lifecycle.status().publicReads, 0)
})

test('cancelling one read wait leaves the consumed original qualification active', bounded, async t => {
  const entered = deferred(), release = deferred(), abort = new AbortController()
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async (op, payload, { signal }) => {
      if (op === 'qualify') { entered.resolve(signal); await release.promise }
    } })
  await f.lifecycle.start()
  try {
    await f.send()
    const signal = await entered.promise
    const cancelledRead = f.lifecycle.beforeRead({ signal: abort.signal })
    abort.abort()
    await assert.rejects(cancelledRead, /cancelled/)
    assert.equal(signal.aborted, false)
    release.resolve()
    await f.lifecycle.beforeRead()
    await f.lifecycle.flush()
    assert.equal(f.lifecycle.status().stored, 1)
  } finally { release.resolve() }
})

test('grant revocation during local qualification prevents remote delivery and reads', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async op => { if (op === 'qualify') { entered.resolve(); await release.promise } } })
  await f.lifecycle.start()
  try {
    await f.send(); await entered.promise
    f.revokeGrant(); release.resolve()
    await assert.rejects(f.lifecycle.beforeRead())
    await assert.rejects(f.lifecycle.flush())
    assert.equal(f.calls.some(item => item.op === 'observe'), false)
    assert.equal(f.lifecycle.status().stored, 0)
  } finally { release.resolve() }
})

test('local qualification rejects a foreign turn receipt before read or delivery', bounded, async t => {
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async (op, payload) => op === 'qualify' ?
      { qualified: true, turn_id: 'foreign-turn', source_version: payload.source_version } : undefined })
  await f.lifecycle.start(); await f.send()
  await assert.rejects(f.lifecycle.beforeRead(), /unconfirmed/)
  await assert.rejects(f.lifecycle.flush())
  assert.equal(f.calls.some(item => item.op === 'observe'), false)
})

test('startup consumed originals qualify locally before independent remote delivery', bounded, async t => {
  const f = fixture(t, { lifecycle: { qualifyOriginals: true } })
  const outcomes = await f.lifecycle.start()
  assert.equal(outcomes[0].stored, true)
  assert.deepEqual(f.calls.map(item => item.op), ['pending', 'qualify', 'observe'])
  assert.deepEqual(f.opened, [{ id: 'old', mode: 'read' }, { id: 'old', mode: 'read' }])
  await f.lifecycle.beforeRead()
})

test('startup queued originals remain outside local qualification and read barriers', bounded, async t => {
  const f = fixture(t, { kind: 'queued', lifecycle: { qualifyOriginals: true } })
  const outcomes = await f.lifecycle.start()
  assert.equal(outcomes[0].status, 'queued')
  await f.lifecycle.beforeRead()
  assert.deepEqual(f.calls.map(item => item.op), ['pending'])
})

test('read barrier also waits for another consumed input registered while waiting', bounded, async t => {
  const firstEntered = deferred(), firstRelease = deferred(), secondEntered = deferred(), secondRelease = deferred()
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async (op, payload) => {
      if (op !== 'qualify') return
      if (payload.admission.request_id === 'new-request') { firstEntered.resolve(); await firstRelease.promise }
      else { secondEntered.resolve(); await secondRelease.promise }
    } })
  await f.lifecycle.start()
  try {
    await f.send(); await firstEntered.promise
    let readFinished = false
    const reading = f.lifecycle.beforeRead().then(() => { readFinished = true })
    f.actual.id = 'second-message'; f.actual.source.rpcId = 'second-request'; f.input.requestId = 'second-request'
    await f.send(); await secondEntered.promise
    firstRelease.resolve()
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(readFinished, false)
    secondRelease.resolve()
    await reading
  } finally { firstRelease.resolve(); secondRelease.resolve() }
})

test('consumed owner input with failed preparation cannot read the old snapshot', bounded, async t => {
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true },
    request: async op => op === 'prepare' ? { status: 'blocked', reason: 'protection' } : undefined })
  await f.lifecycle.start()
  assert.deepEqual(await f.send(), { accepted: true })
  assert.equal(f.lifecycle.acceptance('new-request').state, 'review')
  await assert.rejects(f.lifecycle.beforeRead(), /review|unconfirmed|unavailable/i)
  assert.equal(f.calls.some(row => ['qualify', 'observe'].includes(row.op)), false)
  assert.equal(f.lifecycle.status().stored, 0)
})

test('consumed owner input with unresolved review cannot read the old snapshot', bounded, async t => {
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true,
    reviewOriginal() { throw new Error('Synthetic unresolved meaning') } } })
  await f.lifecycle.start()
  assert.deepEqual(await f.send(), { accepted: true })
  await assert.rejects(f.lifecycle.beforeRead(), /review|unconfirmed|unavailable/i)
  assert.deepEqual(f.calls.map(row => row.op), ['pending'])
  assert.equal(f.lifecycle.status().stored, 0)
})

test('consumed explicitly excluded input remains readable after privacy persistence', bounded, async t => {
  const f = fixture(t, { items: [], lifecycle: { qualifyOriginals: true } })
  f.approval.policy.record = false
  await f.lifecycle.start()
  assert.deepEqual(await f.send(), { accepted: true })
  await f.lifecycle.beforeRead()
  assert.deepEqual(f.calls.map(row => row.op), ['pending', 'excluded'])
  assert.equal(f.lifecycle.status().intake.skipped, 1)
  assert.equal(f.lifecycle.status().stored, 0)
})
