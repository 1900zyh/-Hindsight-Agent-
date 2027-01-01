import assert from 'node:assert/strict'
import {test} from 'node:test'
import {registerTaskExecutionTools} from '../memory_guard/bridge/task_execution_tools.mjs'
const bounded={timeout:3000}
const deferred=()=>{let resolve;const promise=new Promise(done=>{resolve=done});return{promise,resolve}}
function fixture(t,overrides={}) {
  const tools=new Map(),listeners=new Map(),effects=new Set(),calls=[]
  const agent={id:'actual-session',session:{header:{id:'actual-session',cwd:'fixed-directory'}}}
  const call={agent,turn:1,step:1,signal:new AbortController().signal}
  const ctx={tools:{register(spec){if(tools.has(spec.name))throw Error('duplicate');tools.set(spec.name,spec);return()=>tools.delete(spec.name)}},
    on(name,callback){listeners.set(name,callback);return()=>listeners.delete(name)},
    effect(factory){const cleanup=factory();effects.add(cleanup);return()=>{effects.delete(cleanup);cleanup()}}}
  let allowed=true
  const options={ctx,agent,project:'project',cwd:'fixed-directory',scopeStamp:'identity',identity:()=> 'identity',
    isAuthorized:()=>allowed,request:async(operation,details)=>{calls.push({operation,details});return{status:'read_result',executed:false}},...overrides}
  const host=registerTaskExecutionTools(options)
  t.after(()=>host.close())
  return{host,ctx,agent,call,tools,listeners,effects,calls,options,revoke(){allowed=false},
    invoke:(operation='start',args={},execution=call)=>tools.get(operation==='start'?'task_run':'task_continue').execute(args,execution)}
}
test('M007 M030 registered SDK task tools route only fixed operations with live boundary check',bounded,async t=>{
  const f=fixture(t)
  assert.equal(JSON.parse(await f.invoke()).status,'read_result')
  assert.equal(JSON.parse(await f.invoke('continue')).executed,false)
  assert.deepEqual(f.calls.map(row=>row.operation),['start','continue'])
  assert.ok(f.calls.every(row=>row.details.call===f.call&&row.details.signal.aborted))
  assert.equal(f.host.status().pending,0)
})
test('M012 task arguments cannot select another command, project or execution',bounded,async t=>{
  const f=fixture(t)
  for(const value of [{command:'publish'},{task:'other'},{project:'other'},null,[],''])await assert.rejects(f.invoke('start',value))
  assert.equal(f.calls.length,0)
})
test('M078 exact primary agent identity excludes siblings and same-id impostors',bounded,async t=>{
  const f=fixture(t)
  for(const agent of [{...f.agent},{id:'other',session:f.agent.session}])await assert.rejects(f.invoke('start',{}, {...f.call,agent}))
  assert.equal(f.calls.length,0)
})
test('M012 async or revoked policy cannot call the execution host',bounded,async t=>{
  const f=fixture(t);f.revoke();await assert.rejects(f.invoke());assert.equal(f.calls.length,0)
  const g=fixture(t,{isAuthorized:async()=>true});await assert.rejects(g.invoke());assert.equal(g.calls.length,0)
})
test('M012 policy changing execution identity is rejected before dispatch',bounded,async t=>{
  let f
  f=fixture(t,{isAuthorized:()=>{f.call.agent={...f.agent};return true}})
  await assert.rejects(f.invoke());assert.equal(f.calls.length,0)
})
test('M012 cancellation during an owned request invalidates the final return',bounded,async t=>{
  const gate=deferred(),entered=deferred();let seen
  const f=fixture(t,{request:async(_operation,details)=>{seen=details;entered.resolve();await gate.promise;return{status:'passed'}}})
  const abort=new AbortController();f.call.signal=abort.signal
  const pending=assert.rejects(f.invoke());await entered.promise;abort.abort()
  assert.equal(seen.signal.aborted,true);assert.equal(seen.recheck(),false)
  assert.equal(f.host.status().pending,1);gate.resolve();await pending;assert.equal(f.host.status().pending,0)
})
test('M012 late revocation or turn mutation cannot report an operation receipt',bounded,async t=>{
  const a=fixture(t,{request:async()=>{a.revoke();return{status:'passed'}}})
  await assert.rejects(a.invoke())
  const b=fixture(t,{request:async()=>{b.call.turn=2;return{status:'passed'}}})
  await assert.rejects(b.invoke())
})
test('M012 concurrent tool execution preserves the first owning operation',bounded,async t=>{
  const gate=deferred(),entered=deferred()
  const f=fixture(t,{request:async()=>{entered.resolve();await gate.promise;return{status:'read_result'}}})
  const first=f.invoke();await entered.promise
  await assert.rejects(f.invoke('continue'));assert.equal(f.host.status().pending,1)
  gate.resolve();assert.equal(JSON.parse(await first).status,'read_result')
})
test('M012 synchronous policy reentry cannot reserve a second task operation',bounded,async t=>{
  let f,reentered=false,second
  f=fixture(t,{isAuthorized:()=>{
    if(!reentered){reentered=true;second=assert.rejects(f.invoke('continue'))}
    return true
  }})
  assert.equal(JSON.parse(await f.invoke()).status,'read_result')
  await second
  assert.deepEqual(f.calls.map(row=>row.operation),['start'])
})
test('M030 tool result formatter cannot close a binding and still deliver',bounded,async t=>{
  const f=fixture(t,{formatResult:()=>{f.host.close();return'late result'}})
  await assert.rejects(f.invoke());assert.equal(f.tools.size,0);assert.equal(f.listeners.size,0)
})
test('M078 only original agent disposal removes task registration',bounded,async t=>{
  const f=fixture(t),dispose=f.listeners.get('agent/disposed')
  dispose({agent:{...f.agent}});assert.equal(f.host.status().closed,false)
  dispose({agent:{[Symbol.for('cordis.original')]:f.agent}})
  assert.equal(f.host.status().closed,true);assert.equal(f.tools.size,0);assert.equal(f.effects.size,0)
})
test('M012 closing binding immediately invalidates in-flight rechecks and removes tools',bounded,async t=>{
  const gate=deferred(),entered=deferred();let checked
  const f=fixture(t,{request:async(_op,options)=>{checked=options.recheck;entered.resolve();await gate.promise;return{status:'passed'}}})
  const work=assert.rejects(f.invoke());await entered.promise;f.host.close()
  assert.equal(checked(),false);assert.equal(f.tools.size,0);assert.equal(f.host.status().pending,1)
  gate.resolve();await work;await f.host.whenIdle();assert.equal(f.host.status().pending,0)
})
