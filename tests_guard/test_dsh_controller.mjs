import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { bindDshControllerIntake, registerStagedController, enterPrompt, admitPrompt } from '../memory_guard/bridge/dsh_controller.mjs'
import { stageDshController } from '../memory_guard/bridge/dsh_controller_stage.mjs'

const bounded = { timeout: 5000 }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
class Context {
  listeners = new Map()
  on(name, callback) {
    if (!this.listeners.has(name)) this.listeners.set(name, new Set())
    this.listeners.get(name).add(callback)
    return () => this.listeners.get(name).delete(callback)
  }
  emit(name, ...args) { for (const callback of [...(this.listeners.get(name) ?? [])]) callback(...args) }
  count() { return [...this.listeners.values()].reduce((sum, values) => sum + values.size, 0) }
}
function fixture(t, changes = {}) {
  const ctx = new Context(), session = { header: { id: 'session', cwd: 'synthetic' } }
  const agent = { id: 'session', session }, controller = { ctx: { invocation: { peer: { principal: { kind: 'owner' } } } }, commands: {} }
  const calls = [], failures = [], dispatches = [], reviews = [], accepted = new Set()
  let active = true, serial = 0
  const approval = { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
    project_only: false, quoted: false, chunked: false, sensitive: [] },
    provenance: { version: '1', context: '', sources: [] }, topic: null }
  const options = { controller, ctx, agent, ownerPrimarySession: true, project: 'synthetic-project',
    cwd: 'synthetic', scopeStamp: 'stamp', identity: () => 'stamp', isAuthorized: () => active,
    reviewOriginal(request) { reviews.push(request.requestId); return structuredClone(approval) },
    async applyExcludedOriginal() {}, onMemoryFailure: code => failures.push(code),
    async storeOriginal(payload, options) {
      calls.push({ payload, options })
      return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
    }, ...changes }
  registerStagedController(controller)
  const binding = bindDshControllerIntake(options)
  t.after(() => binding.dispose())
  const event = message => ctx.emit('session/event', session, { type: 'user/message', data: message })
  function input(requestId = 'request') {
    const request = { sessionId: agent.id, requestId, mode: 'queue', content: [{ type: 'text', text: 'Synthetic original ' + requestId }] }
    const source = { kind: 'user', rpcId: requestId }
    const message = { id: 'message-' + ++serial, role: 'user', content: structuredClone(request.content), source: structuredClone(source) }
    return { request, source, message }
  }
  function send(item, { signal = new AbortController().signal, emit = true, before = async () => {} } = {}) {
    return enterPrompt(controller, item.request, signal, async () => {
      await before()
      if (accepted.has(item.request.requestId)) return { accepted: true }
      let ticket = admitPrompt(controller.commands, item.request, item.source, agent, item.message)
      if (ticket && typeof ticket.then === 'function') ticket = await ticket
      if (accepted.has(item.request.requestId)) return { accepted: true }
      accepted.add(item.request.requestId)
      dispatches.push(item.request.requestId)
      if (emit) event(item.message)
      return { accepted: true }
    })
  }
  return { ctx, controller, agent, binding, calls, failures, dispatches, reviews, approval, options, input, send, event,
    revoke() { active = false } }
}

test('controller binding requires the staged constructor handshake', bounded, t => {
  const f = fixture(t)
  assert.throws(() => bindDshControllerIntake({ ...f.options, controller: { ctx: {}, commands: {} } }), /staged public controller/)
  assert.throws(() => bindDshControllerIntake(f.options), /unbound staged/)
})

test('ordinary controller admission stays synchronous before actual dispatch', bounded, async t => {
  const f = fixture(t), item = f.input()
  await enterPrompt(f.controller, item.request, new AbortController().signal, () => {
    const ticket = admitPrompt(f.controller.commands, item.request, item.source, f.agent, item.message)
    assert.equal(typeof ticket?.then, 'undefined')
    assert.equal(ticket.tracked, true)
    assert.equal(f.calls.length, 0)
    f.event(item.message)
  })
  const state = await f.binding.flush()
  assert.equal(state.stored, 1)
  assert.equal(f.calls[0].payload.source.text, item.request.content[0].text)
  assert.ok(Object.isFrozen(f.calls[0].payload))
})

test('controller hook without its owner call context cannot create admission', bounded, async t => {
  const f = fixture(t), item = f.input()
  assert.equal(admitPrompt(f.controller.commands, item.request, item.source, f.agent, item.message), null)
  assert.equal(f.reviews.length, 0)
  assert.equal((await f.binding.flush()).stored, 0)
})

test('explicit nonowner messages stay outside intake and later owner input works', bounded, async t => {
  const f = fixture(t), foreign = f.input('guest')
  f.controller.ctx.invocation = { peer: { principal: { kind: 'guest' } } }
  foreign.source.principal = { kind: 'guest' }
  foreign.message.source = structuredClone(foreign.source)
  await f.send(foreign)
  assert.equal(f.calls.length, 0)
  f.controller.ctx.invocation = { peer: { principal: { kind: 'owner' } } }
  await f.send(f.input('owner'))
  const state = await f.binding.flush()
  assert.equal(state.stored, 1)
  assert.equal(f.binding.status().nonOwnerFiltered, 1)
  assert.deepEqual(f.reviews, ['owner'])
})

test('concurrent identical controller requests share one asynchronous exclusion', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = fixture(t, { async applyExcludedOriginal() { entered.resolve(); await release.promise } })
  f.approval.policy.record = false
  const first = f.send(f.input('same'))
  await entered.promise
  const second = f.send(f.input('same'))
  release.resolve()
  await Promise.all([first, second])
  const state = await f.binding.flush()
  assert.deepEqual(f.dispatches, ['same'])
  assert.deepEqual(f.reviews, ['same'])
  assert.equal(state.skipped, 1)
  assert.equal(state.stored, 0)
  assert.equal(f.calls.length, 0)
})

test('concurrent distinct controller requests retain their own ambient bindings', bounded, async t => {
  const gate = deferred(), f = fixture(t)
  const first = f.send(f.input('one'), { before: () => gate.promise })
  await f.send(f.input('two'))
  gate.resolve()
  await first
  const state = await f.binding.flush()
  assert.equal(state.stored, 2)
  assert.deepEqual(f.calls.map(row => row.payload.admission.request_id), ['two', 'one'])
  assert.deepEqual(f.reviews, ['two', 'one'])
})

test('controller cancellation before consumption never becomes stored', bounded, async t => {
  const f = fixture(t), item = f.input(), abort = new AbortController()
  await f.send(item, { signal: abort.signal, emit: false })
  abort.abort()
  f.event(item.message)
  await assert.rejects(f.binding.flush())
  assert.equal(f.calls.length, 0)
  assert.equal(f.binding.status().stored, 0)
})

test('revocation during controller storage rejects its successful callback receipt', bounded, async t => {
  const entered = deferred(), release = deferred()
  const f = fixture(t, { async storeOriginal(payload) {
    entered.resolve(); await release.promise
    return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
  } })
  await f.send(f.input())
  await entered.promise
  f.revoke()
  release.resolve()
  await assert.rejects(f.binding.flush())
  assert.equal(f.binding.status().stored, 0)
})

test('controller unload removes listeners and leaves ordinary dispatch available', bounded, async t => {
  const f = fixture(t)
  assert.ok(f.ctx.count() > 0)
  f.binding.dispose()
  assert.equal(f.ctx.count(), 0)
  await f.send(f.input('after-dispose'))
  assert.deepEqual(f.dispatches, ['after-dispose'])
  assert.equal(f.calls.length, 0)
  assert.equal(f.binding.status().controllerBound, false)
})

test('controller stage rejects an unreviewed package before publishing a copy', bounded, t => {
  const root = mkdtempSync(join(tmpdir(), 'controller-stage-unit-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const source = join(root, 'installation', 'node_modules', 'package'), destination = join(root, 'output')
  mkdirSync(source, { recursive: true }); mkdirSync(destination)
  writeFileSync(join(source, 'package.json'), JSON.stringify({ name: '@deepseek-ai/dsh-api-session-controller', version: 'unknown', license: 'MIT' }))
  assert.throws(() => stageDshController(source, join(destination, 'controller.mjs')), /reviewed/)
  assert.throws(() => stageDshController(source, join(source, 'controller.mjs')), /external/)
})
