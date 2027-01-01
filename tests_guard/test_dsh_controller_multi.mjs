// Synthetic controller sessions with real intake and AsyncLocalStorage hooks.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { bindDshControllerIntake, registerStagedController, bindDshSessionFactory, ensurePromptBinding, enterPrompt, admitPrompt, completePrompt } from '../memory_guard/bridge/dsh_controller.mjs'

const bounded = { timeout: 5000 }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
class Context {
  listeners = new Map()
  cleanups = []
  invocation = { peer: { principal: { kind: 'owner' } } }
  sessions = { async flush() { return true } }
  on(name, callback) {
    if (!this.listeners.has(name)) this.listeners.set(name, new Set())
    this.listeners.get(name).add(callback)
    return () => this.listeners.get(name).delete(callback)
  }
  emit(name, ...args) { for (const callback of [...(this.listeners.get(name) ?? [])]) callback(...args) }
  effect(callback) { this.cleanups.push(callback()) }
  unload() { for (const callback of this.cleanups.splice(0)) callback() }
  count() { return [...this.listeners.values()].reduce((sum, set) => sum + set.size, 0) }
}
function fixture(t) {
  const ctx = new Context(), accepted = new Set(), stored = [], controls = []
  const controller = { ctx, commands: { hasPromptRequest(session, id) { return accepted.has(JSON.stringify([session.header.id, id])) } } }
  registerStagedController(controller)
  t.after(() => ctx.unload())
  function add(id, changes = {}) {
    const session = { header: { id, cwd: 'synthetic' } }, agent = { id, session }
    const failures = [], reviews = [], preparations = []
    let allowed = true
    const options = { controller, ctx, agent, ownerPrimarySession: true, project: 'project-' + id,
      cwd: 'synthetic', scopeStamp: 'scope-' + id, identity: (_, project) => 'scope-' + project.slice('project-'.length),
      isAuthorized(admission) { return allowed && admission.session_id === id },
      reviewOriginal(request) {
        reviews.push(request.requestId)
        return { policy: { record: true, withdrawn: false, subagent: false, temporary: false,
          project_only: false, quoted: false, chunked: false, sensitive: [] },
          provenance: { version: 'v1', context: '', sources: [] }, topic: null }
      },
      async prepareOriginal(request, message) {
        preparations.push(request.requestId)
        return { prepared: true, session_id: id, message_id: message.id, request_id: request.requestId, source_version: 'v1' }
      },
      async applyExcludedOriginal() {},
      async storeOriginal(payload, options) {
        stored.push({ id, payload, signal: options.signal })
        return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version }
      },
      onMemoryFailure(code) { failures.push(code) }, ...changes }
    const binding = bindDshControllerIntake(options)
    const input = requestId => {
      const request = { sessionId: id, requestId, mode: 'queue', content: [{ type: 'text', text: 'Original ' + id }] }
      const source = { kind: 'user', rpcId: requestId }
      return { request, source, message: { id: 'same-message-' + requestId, role: 'user', content: structuredClone(request.content), source: structuredClone(source) } }
    }
    async function send(value = input('same-request'), { signal = new AbortController().signal, emit = true, before = async () => {} } = {}) {
      return enterPrompt(controller, value.request, signal, async () => {
        await before()
        const key = JSON.stringify([id, value.request.requestId])
        if (accepted.has(key)) return { accepted: true }
        const ticket = await admitPrompt(controller.commands, value.request, value.source, agent, value.message)
        if (accepted.has(key)) return { accepted: true }
        accepted.add(key)
        if (emit) ctx.emit('session/event', session, { type: 'user/message', data: value.message })
        await completePrompt(ticket, agent)
        return { accepted: true }
      })
    }
    const control = { agent, session, options, binding, input, send, failures, reviews, preparations, revoke() { allowed = false } }
    controls.push(control)
    return control
  }
  return { ctx, controller, add, stored, controls }
}

function coldFixture(t) {
  const f=fixture(t),gate=deferred(),entered=deferred()
  let enrollments=0,executions=0,preparations=0,enrolled=false
  const control=f.add('cold')
  control.binding.dispose()
  const off=bindDshSessionFactory(f.controller,async()=>{
    enrollments++;entered.resolve();await gate.promise
    if(!enrolled){control.binding=bindDshControllerIntake({...control.options,async prepareOriginal(request,message){
      preparations++
      return {prepared:true,session_id:'cold',message_id:message.id,request_id:request.requestId,source_version:'v1'}
    }});enrolled=true}
  })
  t.after(off)
  function send({signal=new AbortController().signal,requestId='shared',sourceKind='user',mutate=()=>{},requestChange={}}={}){
    const request={sessionId:'cold',requestId,mode:'queue',content:[{type:'text',text:'cold synthetic'}],...requestChange}
    return enterPrompt(f.controller,request,signal,async()=>{
      executions++
      mutate(request)
      const source={kind:sourceKind,rpcId:requestId}
      const agent=control.agent
      await ensurePromptBinding(f.controller.commands,request,source,agent)
      if(enrolled){
        const ticket=await admitPrompt(f.controller.commands,request,source,control.agent,
          {id:'cold-message',role:'user',content:request.content,source})
        await completePrompt(ticket,control.agent)
      }
      return {accepted:true}
    })
  }
  return {...f,send,gate,entered,off,counts:()=>({enrollments,executions,preparations})}
}

test('cold owner duplicate flights share preparation before enrollment exists',bounded,async t=>{
  const f=coldFixture(t),first=f.send()
  await f.entered.promise
  const second=f.send()
  assert.equal(first,second)
  f.gate.resolve()
  assert.deepEqual(await Promise.all([first,second]),[{accepted:true},{accepted:true}])
  assert.deepEqual(f.counts(),{enrollments:1,executions:1,preparations:1})
})

test('cold duplicate caller cancellation cannot cancel the first owner flight',bounded,async t=>{
  const f=coldFixture(t),first=f.send(),secondAbort=new AbortController()
  await f.entered.promise
  const second=f.send({signal:secondAbort.signal})
  secondAbort.abort();f.gate.resolve()
  assert.deepEqual(await Promise.all([first,second]),[{accepted:true},{accepted:true}])
  assert.equal(f.counts().preparations,1)
})

test('cold first owner cancellation rejects every joined caller and clears flight',bounded,async t=>{
  const f=coldFixture(t),abort=new AbortController(),first=f.send({signal:abort.signal})
  await f.entered.promise
  const second=f.send(),rejections=Promise.all([assert.rejects(first),assert.rejects(second)])
  abort.abort();f.gate.resolve();await rejections
  assert.equal(f.counts().preparations,0)
  assert.deepEqual(await f.send({requestId:'fresh'}),{accepted:true})
  assert.equal(f.counts().preparations,1)
})

test('cold nonowner and retry sources cannot invoke the startup owner factory',bounded,async t=>{
  const f=coldFixture(t)
  f.ctx.invocation={peer:{principal:{kind:'guest'}}}
  assert.deepEqual(await f.send(),{accepted:true})
  f.ctx.invocation={peer:{principal:{kind:'owner'}}}
  assert.deepEqual(await f.send({sourceKind:'retry'}),{accepted:true})
  assert.deepEqual(f.counts(),{enrollments:0,executions:2,preparations:0})
})

test('cold owner envelope detects changed requests and factory unload',bounded,async t=>{
  const f=coldFixture(t)
  await assert.rejects(f.send({mutate(request){request.content[0].text='changed'}}),/owner binding/)
  const pending=f.send(),rejection=assert.rejects(pending)
  await f.entered.promise
  f.ctx.unload();f.gate.resolve()
  await rejection
  assert.equal(f.counts().preparations,0)
})

test('cold snapshot failure keeps ordinary SDK behavior without owner enrollment',bounded,async t=>{
  const f=coldFixture(t)
  assert.deepEqual(await f.send({requestChange:{uncloneable(){}}}),{accepted:true})
  assert.equal(f.counts().enrollments,0)
})

test('one staged controller binds distinct sessions and rejects the same session twice', bounded, t => {
  const f = fixture(t), a = f.add('a'), b = f.add('b')
  assert.equal(a.binding.status().controllerBound, true)
  assert.equal(b.binding.status().controllerBound, true)
  assert.throws(() => bindDshControllerIntake(a.options), /unbound staged/)
  assert.throws(() => bindDshControllerIntake({ ...a.options, agent: { ...a.agent, session: { header: { ...a.session.header } } } }), /unbound staged/)
})

test('same request and message identities across sessions have independent flights and durable acceptance', bounded, async t => {
  const gate = deferred(), f = fixture(t), a = f.add('a'), b = f.add('b')
  const first = a.send(a.input('shared'), { before: () => gate.promise })
  await b.send(b.input('shared'))
  gate.resolve(); await first
  await Promise.all([a.binding.flush(), b.binding.flush()])
  assert.deepEqual(f.stored.map(row => row.id), ['b', 'a'])
  assert.deepEqual(a.preparations, ['shared'])
  assert.deepEqual(b.preparations, ['shared'])
  assert.deepEqual(a.binding.acceptance('shared'), { state: 'durable' })
  assert.deepEqual(b.binding.acceptance('shared'), { state: 'durable' })
  for (const row of f.stored) {
    assert.equal(row.payload.admission.session_id, row.id)
    assert.equal(row.payload.source.project, 'project-' + row.id)
    assert.equal(row.payload.source.text, 'Original ' + row.id)
  }
})

test('cancelling one same-request prompt only aborts its session storage', bounded, async t => {
  const entered = deferred(), release = deferred(), abort = new AbortController(), f = fixture(t)
  let aSignal
  const a = f.add('a', { async storeOriginal(payload, { signal }) { aSignal = signal; entered.resolve(); await release.promise; return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version } } })
  const b = f.add('b')
  await a.send(a.input('shared'), { signal: abort.signal }); await entered.promise
  await b.send(b.input('shared')); await b.binding.flush()
  abort.abort(); release.resolve()
  await assert.rejects(a.binding.flush())
  assert.equal(aSignal.aborted, true)
  assert.equal(a.binding.status().stored, 0)
  assert.equal(b.binding.status().stored, 1)
  assert.equal(f.stored.find(row => row.id === 'b').signal.aborted, false)
})

test('revoking one session while storage waits leaves another session authorized', bounded, async t => {
  const entered = deferred(), release = deferred(), f = fixture(t)
  const a = f.add('a', { async storeOriginal(payload) { entered.resolve(); await release.promise; return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version } } })
  const b = f.add('b')
  await a.send(); await entered.promise; a.revoke()
  await b.send(); await b.binding.flush(); release.resolve()
  await assert.rejects(a.binding.flush())
  assert.equal(a.binding.status().stored, 0)
  assert.equal(b.binding.status().stored, 1)
  assert.deepEqual(b.failures, [])
})

test('agent disposal removes only that session and preserves sibling dispatch', bounded, async t => {
  const f = fixture(t), a = f.add('a'), b = f.add('b')
  f.ctx.emit('agent/disposed', a.agent)
  assert.equal(a.binding.status().controllerBound, false)
  assert.equal(b.binding.status().controllerBound, true)
  await b.send(); await b.binding.flush()
  assert.equal(b.binding.status().stored, 1)
  assert.deepEqual(b.failures, [])
  const replacement = f.add('a')
  assert.equal(replacement.binding.status().controllerBound, true)
})

test('controller context unload disposes every session and aborts their work', bounded, async t => {
  const enteredA = deferred(), enteredB = deferred(), release = deferred(), signals = [], f = fixture(t)
  const callback = entered => async (payload, { signal }) => { signals.push(signal); entered.resolve(); await release.promise; return { stored: true, turn_id: payload.source.turn_id, source_version: payload.source.version } }
  const a = f.add('a', { storeOriginal: callback(enteredA) }), b = f.add('b', { storeOriginal: callback(enteredB) })
  await Promise.all([a.send(), b.send()]); await Promise.all([enteredA.promise, enteredB.promise])
  f.ctx.unload(); release.resolve()
  assert.equal(a.binding.status().controllerBound, false)
  assert.equal(b.binding.status().controllerBound, false)
  assert.ok(signals.every(signal => signal.aborted))
  assert.equal(f.ctx.count(), 0)
  await Promise.allSettled([a.binding.flush(), b.binding.flush()])
  assert.throws(() => f.add('later'), /staged public controller/)
})

test('disposing an older binding cannot remove a rebound session', bounded, async t => {
  const f = fixture(t), original = f.add('a')
  original.binding.dispose()
  const replacement = f.add('a')
  original.binding.dispose()
  await replacement.send(); await replacement.binding.flush()
  assert.equal(replacement.binding.status().stored, 1)
})

test('unknown session remains ordinary dispatch without borrowing a sibling memory binding', bounded, async t => {
  const f = fixture(t), a = f.add('a')
  let dispatched = 0
  const result = await enterPrompt(f.controller, { sessionId: 'unknown', requestId: 'same-request' },
    new AbortController().signal, () => { dispatched++; return { accepted: true } })
  assert.deepEqual(result, { accepted: true })
  assert.equal(dispatched, 1)
  assert.deepEqual(a.reviews, [])
  assert.equal(f.stored.length, 0)
})

test('cancelled preparation for one shared request leaves the other session durable', bounded, async t => {
  const entered = deferred(), release = deferred(), abort = new AbortController(), f = fixture(t)
  const a = f.add('a', { async prepareOriginal(request, message) {
    entered.resolve(); await release.promise
    return { prepared: true, session_id: 'a', message_id: message.id, request_id: request.requestId, source_version: 'v1' }
  } }), b = f.add('b')
  const preparing = a.send(a.input('shared'), { signal: abort.signal })
  await entered.promise
  await b.send(b.input('shared')); await b.binding.flush()
  abort.abort(); release.resolve(); await preparing
  await assert.rejects(a.binding.flush())
  assert.equal(a.binding.status().stored, 0)
  assert.equal(b.binding.status().stored, 1)
  assert.deepEqual(b.binding.acceptance('shared'), { state: 'durable' })
  assert.deepEqual(f.stored.map(row => row.id), ['b'])
})

test('unloading a controller while both sessions prepare rejects both late admissions', bounded, async t => {
  const enteredA = deferred(), enteredB = deferred(), release = deferred(), f = fixture(t)
  const prepare = (id, entered) => async (request, message) => {
    entered.resolve(); await release.promise
    return { prepared: true, session_id: id, message_id: message.id, request_id: request.requestId, source_version: 'v1' }
  }
  const a = f.add('a', { prepareOriginal: prepare('a', enteredA) }), b = f.add('b', { prepareOriginal: prepare('b', enteredB) })
  const pending = [a.send(), b.send()]
  await Promise.all([enteredA.promise, enteredB.promise])
  f.ctx.unload(); release.resolve(); await Promise.all(pending)
  assert.equal(a.binding.status().controllerBound, false)
  assert.equal(b.binding.status().controllerBound, false)
  assert.equal(f.stored.length, 0)
  assert.equal(f.ctx.count(), 0)
})

test('in-place session identity mutation during one durable barrier cannot report durable', bounded, async t => {
  const f = fixture(t), a = f.add('a'), b = f.add('b')
  f.ctx.sessions.flush = async session => {
    if (session === a.session) session.header.id = 'foreign-session'
    return true
  }
  await a.send(a.input('shared'), { emit: false })
  await b.send(b.input('shared')); await b.binding.flush()
  assert.deepEqual(a.binding.acceptance('shared'), { state: 'review' })
  assert.equal(a.binding.status().durableAccepted, 0)
  assert.equal(b.binding.status().stored, 1)
  assert.deepEqual(b.binding.acceptance('shared'), { state: 'durable' })
})

test('consumption signal is bound to the admitted session identity and current permission', bounded, async t => {
  const f = fixture(t), a = f.add('a', { isAuthorized: () => true }), b = f.add('b')
  const item = a.input('shared')
  await a.send(item, { emit: false })
  const admission = { session_id: 'a', message_id: item.message.id, request_id: 'shared',
    owner: true, primary_session: true, scope_identity: 'scope-a' }
  assert.equal(a.binding.consumptionSignal(admission).aborted, false)
  for (const change of [{ session_id: 'b' }, { scope_identity: 'scope-b' }, { owner: false }, { primary_session: false }]) {
    assert.throws(() => a.binding.consumptionSignal({ ...admission, ...change }), /unavailable/)
  }
  a.session.header.id = 'b'
  assert.throws(() => a.binding.consumptionSignal({ ...admission, session_id: 'b' }), /unavailable/)
  assert.throws(() => a.binding.consumptionSignal(admission), /unavailable/)
  await b.send(); await b.binding.flush()
  assert.equal(b.binding.status().stored, 1)
})

test('two invocation proxies of one controller cannot bypass duplicate-session binding', bounded, t => {
  const f = fixture(t), a = f.add('a'), b = f.add('b')
  const proxy = { ...f.controller, [Symbol.for('cordis.original')]: f.controller }
  assert.throws(() => bindDshControllerIntake({ ...a.options, controller: proxy }), /unbound staged/)
  assert.throws(() => bindDshControllerIntake({ ...b.options, controller: proxy }), /unbound staged/)
  assert.equal(a.binding.status().controllerBound, true)
  assert.equal(b.binding.status().controllerBound, true)
})

test('revoked consumption permission cannot expose its signal while sibling stays active', bounded, async t => {
  const f = fixture(t), a = f.add('a'), b = f.add('b'), item = a.input('shared')
  await a.send(item, { emit: false })
  const admission = { session_id: 'a', message_id: item.message.id, request_id: 'shared',
    owner: true, primary_session: true, scope_identity: 'scope-a' }
  assert.equal(a.binding.consumptionSignal(admission).aborted, false)
  a.revoke()
  assert.throws(() => a.binding.consumptionSignal(admission), /unavailable/)
  await b.send(); await b.binding.flush()
  assert.equal(b.binding.status().stored, 1)
  assert.deepEqual(b.failures, [])
})

test('wrapped SDK disposal identifies only the original bound agent among sibling sessions', bounded, async t => {
  const f = fixture(t), a = f.add('a'), b = f.add('b')
  f.ctx.emit('agent/disposed', { agent: { ...a.agent } })
  assert.equal(a.binding.status().controllerBound, true)
  f.ctx.emit('agent/disposed', { agent: { [Symbol.for('cordis.original')]: a.agent } })
  assert.equal(a.binding.status().controllerBound, false)
  assert.equal(b.binding.status().controllerBound, true)
  await b.send(); await b.binding.flush()
  assert.equal(b.binding.status().stored, 1)
  assert.deepEqual(b.failures, [])
})

test('controller disposal callbacks run once per session and are synchronous', bounded, t => {
  const f = fixture(t), calls = []
  const a = f.add('a', { onDisposed() { calls.push('a') } })
  f.add('b', { onDisposed() { calls.push('b') } })
  a.binding.dispose(); a.binding.dispose()
  assert.deepEqual(calls, ['a'])
  f.ctx.unload()
  assert.deepEqual(calls, ['a', 'b'])
})
