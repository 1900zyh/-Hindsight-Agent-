import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { identity } from '../memory_guard/bridge/identity.mjs'
const bounded = { timeout: 7000 }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
let serial = 0
async function fixture(t) {
 const root=mkdtempSync(join(tmpdir(),'guard-multi-read-proposal-')),cwd=join(root,'work');mkdirSync(cwd)
 const config=join(root,'synthetic.json')
 writeFileSync(config,JSON.stringify({autoInject:'recall',mapPathToBank:{[cwd]:'project'},memoryGuardIdentities:{project:identity('dsh','project',cwd)}}))
 const previous=process.env;process.env={...previous,MEMORY_GUARD_ENABLED:'1',MEMORY_GUARD_HOME:root,HINDSIGHT_CONFIG:config}
 const host=await import('../memory_guard/bridge/host.mjs?multi-proposal-'+ ++serial)
 t.after(()=>{host.close();process.env=previous;rmSync(root,{recursive:true,maxRetries:4})})
 const reflect=host.readTools({string:()=>({})},'dsh',exec=>exec?.agent?.session?.header?.cwd??cwd).find(t=>t.name==='hindsight_reflect')
 const agent=id=>({id,session:{header:{id,cwd}}})
 const a=agent('a'),b=agent('b')
 const execution=agent=>({agent,signal:new AbortController().signal})
 const execA=execution(a),execB=execution(b)
 const invoke=(exec,extra={})=>reflect.handler({query:'synthetic question',...extra},exec)
 return {host,root,cwd,config,a,b,execA,execB,invoke}
}
function callback(value,{gate,entered,malformed=false}={}) {
 let pending=false
 const calls=[]
 const read=async(scope,operation,query,options)=>{
  calls.push({scope,operation,query,options})
  if(operation==='context'){assert.equal(pending,false);pending=true;entered?.resolve();if(gate)await gate.promise;return {revision:7,context:value,answer:value,method:'record'}}
  assert.equal(operation,'revision');assert.equal(pending,true);pending=false;return malformed?{revision:'7',context:''}:{revision:7,context:''}
 }
 return {read,calls}
}
const answer=result=>JSON.parse(result.content[0].text).answer
const rejected=result=>assert.equal(result.isError,true,JSON.stringify(result))
test('same-project sessions complete independent context/revision pairs concurrently',bounded,async t=>{
 const f=await fixture(t),releaseA=deferred(),enteredA=deferred()
 const ca=callback('A-current',{gate:releaseA,entered:enteredA}),cb=callback('B-current')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 const ra=f.invoke(f.execA);await enteredA.promise
 const rb=await f.invoke(f.execB,{channel:'a',sessionId:'a',project:'foreign'})
 assert.equal(answer(rb),'B-current');releaseA.resolve();assert.equal(answer(await ra),'A-current')
 assert.deepEqual(ca.calls.map(c=>c.operation),['context','revision']);assert.deepEqual(cb.calls.map(c=>c.operation),['context','revision'])
 assert.ok(ca.calls.every(c=>c.options.call===f.execA));assert.ok(cb.calls.every(c=>c.options.call===f.execB))
 assert.equal(ca.calls[0].scope.project,cb.calls[0].scope.project)
})
test('unregistered same-id agent cannot borrow a registered read channel',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true})
 const foreign={agent:{...f.a},signal:new AbortController().signal}
 rejected(await f.invoke(foreign));rejected(await f.invoke(undefined,{sessionId:'a'}));assert.equal(ca.calls.length,0)
})
test('duplicate original agent registration is rejected even through an invocation proxy',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current');f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true})
 assert.throws(()=>f.host.bindDshSession({...f.a,[Symbol.for('cordis.original')]:f.a},ca.read,{isAuthorized:()=>true}))
})
test('one session close aborts its outstanding read and leaves sibling usable',bounded,async t=>{
 const f=await fixture(t),gate=deferred(),entered=deferred(),ca=callback('A-current',{gate,entered}),cb=callback('B-current')
 const a=f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 const work=f.invoke(f.execA);await entered.promise;a.close();rejected(await work)
 assert.equal(ca.calls[0].options.signal.aborted,true);assert.equal(answer(await f.invoke(f.execB)),'B-current')
 gate.resolve();rejected(await f.invoke(f.execA))
})
test('execution cancellation aborts only its own session read',bounded,async t=>{
 const f=await fixture(t),gate=deferred(),entered=deferred(),ca=callback('A-current',{gate,entered}),cb=callback('B-current'),abort=new AbortController()
 f.execA.signal=abort.signal;f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 const work=f.invoke(f.execA);await entered.promise;abort.abort();rejected(await work)
 assert.equal(ca.calls[0].options.signal.aborted,true);assert.equal(answer(await f.invoke(f.execB)),'B-current');gate.resolve()
})
test('malformed receipt closes one channel without discarding a sibling pair',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current',{malformed:true}),cb=callback('B-current')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 rejected(await f.invoke(f.execA));assert.equal(answer(await f.invoke(f.execB)),'B-current')
})
test('scope identity mutation after context blocks revision and sibling stays usable',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current'),cb=callback('B-current')
 f.host.bindDshSession(f.a,async(...args)=>{const v=await ca.read(...args);if(args[1]==='context')f.a.session.header={...f.a.session.header};return v},{isAuthorized:()=>true})
 f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true});rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,1);assert.equal(answer(await f.invoke(f.execB)),'B-current')
})
test('read authorization is rechecked between context and revision',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current');let allowed=true
 f.host.bindDshSession(f.a,async(...args)=>{const v=await ca.read(...args);if(args[1]==='context')allowed=false;return v},{isAuthorized:()=>allowed})
 rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,1)
})
test('strict synchronous permission is required before a callback receives a query',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:async()=>true});rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,0)
})
test('concurrent same-session caller is rejected without cancelling the owning pair',bounded,async t=>{
 const f=await fixture(t),gate=deferred(),entered=deferred(),ca=callback('A-current',{gate,entered})
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});const work=f.invoke(f.execA);await entered.promise
 rejected(await f.invoke({...f.execA}));assert.equal(ca.calls[0].options.signal.aborted,false);gate.resolve();assert.equal(answer(await work),'A-current')
})
test('late old response cannot replace a newly registered channel for the same agent',bounded,async t=>{
 const f=await fixture(t),gate=deferred(),entered=deferred(),old=callback('OLD',{gate,entered}),fresh=callback('NEW')
 const control=f.host.bindDshSession(f.a,old.read,{isAuthorized:()=>true});const work=f.invoke(f.execA);await entered.promise;control.close();rejected(await work)
 f.host.bindDshSession(f.a,fresh.read,{isAuthorized:()=>true});assert.equal(answer(await f.invoke(f.execA)),'NEW');gate.resolve()
})
test('explicit host close aborts every registered channel and prevents fallback',bounded,async t=>{
 const f=await fixture(t),gate=deferred(),entered=deferred(),ca=callback('A-current',{gate,entered}),cb=callback('B-current')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 const work=f.invoke(f.execA);await entered.promise;f.host.close();rejected(await work);rejected(await f.invoke(f.execB));assert.equal(cb.calls.length,0);gate.resolve()
})
test('different-project sessions route from actual execution cwd and retain separate pairs',bounded,async t=>{
 const f=await fixture(t),cwdB=join(f.root,'second-project');mkdirSync(cwdB);f.b.session.header.cwd=cwdB
 writeFileSync(f.config,JSON.stringify({autoInject:'recall',mapPathToBank:{[f.cwd]:'project-a',[cwdB]:'project-b'},memoryGuardIdentities:{'project-a':identity('dsh','project-a',f.cwd),'project-b':identity('dsh','project-b',cwdB)}}))
 const gate=deferred(),entered=deferred(),ca=callback('PROJECT-A',{gate,entered}),cb=callback('PROJECT-B')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 const a=f.invoke(f.execA);await entered.promise;assert.equal(answer(await f.invoke(f.execB,{project:'project-a'})),'PROJECT-B');gate.resolve();assert.equal(answer(await a),'PROJECT-A')
 assert.ok(ca.calls.every(c=>c.scope.project==='project-a'));assert.ok(cb.calls.every(c=>c.scope.project==='project-b'))
})
test('automatic DSH pre-step sends the actual hook context to its registered session',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-AUTOMATIC'),cb=callback('B-AUTOMATIC'),hooks=[]
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 f.host.dsh({on(name,fn){if(name==='agent/pre-step')hooks.push(fn)},inject(){}},{
  promptOf:rows=>rows[0].content[0].text,injectionMessage:text=>({role:'user',content:[{type:'text',text}],source:{kind:'plugin:hindsight',form:'recall'}})})
 const stepA={agent:f.a,signal:f.execA.signal,turn:1,step:1},stepB={agent:f.b,signal:f.execB.signal,turn:1,step:1}
 const user=()=>({role:'user',source:{kind:'user'},content:[{type:'text',text:'synthetic question'}]})
 const [a,b]=await Promise.all([hooks[0](stepA,async()=>({kind:'enter',messages:[user()]})),hooks[0](stepB,async()=>({kind:'enter',messages:[user()]}))])
 assert.equal(a.messages.at(-1).content[0].text,'A-AUTOMATIC');assert.equal(b.messages.at(-1).content[0].text,'B-AUTOMATIC')
 assert.ok(ca.calls.every(c=>c.options.call===stepA));assert.ok(cb.calls.every(c=>c.options.call===stepB))
})
test('synchronous authorization changing execution identity cannot expose a query',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current');let checks=0
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>{if(++checks===3)f.execA.agent={...f.a};return true}})
 rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,0)
 f.execA.agent=f.a;const fresh=callback('RECOVERED');f.host.bindDshSession(f.a,fresh.read,{isAuthorized:()=>true});assert.equal(answer(await f.invoke(f.execA)),'RECOVERED')
})
test('turn identity changes during context prevent a paired revision callback',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current');f.execA.turn=1;f.execA.step=1
 f.host.bindDshSession(f.a,async(...args)=>{const v=await ca.read(...args);if(args[1]==='context')f.execA.turn=2;return v},{isAuthorized:()=>true})
 rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,1)
})
test('closing plugin-owned handles allows clean reload in the same module',bounded,async t=>{
 const f=await fixture(t),a1=callback('A-first'),b1=callback('B-first')
 const handles=[f.host.bindDshSession(f.a,a1.read,{isAuthorized:()=>true}),f.host.bindDshSession(f.b,b1.read,{isAuthorized:()=>true})]
 assert.equal(answer(await f.invoke(f.execA)),'A-first');for(const h of handles)h.close()
 const a2=callback('A-reloaded'),b2=callback('B-reloaded')
 f.host.bindDshSession(f.a,a2.read,{isAuthorized:()=>true});f.host.bindDshSession(f.b,b2.read,{isAuthorized:()=>true})
 for(const h of handles)h.close()
 const values=await Promise.all([f.invoke(f.execA),f.invoke(f.execB)])
 assert.deepEqual(values.map(answer),['A-reloaded','B-reloaded'])
 assert.equal(a1.calls.length,2);assert.equal(b1.calls.length,0)
})
test('owned handle exposes only its own immutable closure status across reload',bounded,async t=>{
 const f=await fixture(t),ca=callback('A-current'),cb=callback('B-current')
 const a=f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true})
 const b=f.host.bindDshSession(f.b,cb.read,{isAuthorized:()=>true})
 const before=a.status();assert.deepEqual(before,{closed:false});assert.equal(Object.isFrozen(before),true)
 a.close();assert.deepEqual(a.status(),{closed:true});assert.deepEqual(b.status(),{closed:false})
 assert.deepEqual(before,{closed:false})
 const newer=f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true})
 a.close();assert.deepEqual(newer.status(),{closed:false});assert.equal(answer(await f.invoke(f.execA)),'A-current')
})
test('cancelled channel can rebind the same actual agent with new execution signal',bounded,async t=>{
 const f=await fixture(t),gate=deferred(),entered=deferred(),old=callback('OLD',{gate,entered}),abort=new AbortController()
 f.execA.signal=abort.signal
 f.host.bindDshSession(f.a,old.read,{isAuthorized:()=>true});const work=f.invoke(f.execA);await entered.promise;abort.abort();rejected(await work)
 f.execA.signal=new AbortController().signal;const fresh=callback('FRESH')
 f.host.bindDshSession(f.a,fresh.read,{isAuthorized:()=>true});assert.equal(answer(await f.invoke(f.execA)),'FRESH');gate.resolve()
})
test('same pair object spans both callbacks and exactly one completed closure removes its pool entry',bounded,async t=>{
 const f=await fixture(t),pool=new Map(),closed=[],seen=[]
 f.host.bindDshSession(f.a,async(scope,op,q,{pair})=>{
  seen.push(pair);assert.equal(Object.isFrozen(pair),true)
  if(op==='context'){pool.set(pair,{pending:true});return {revision:7,context:'CURRENT',answer:'CURRENT',method:'record'}}
  assert.ok(pool.has(pair));pool.get(pair).pending=false;return {revision:7,context:''}
 },{isAuthorized:()=>true,onPairClosed:entry=>{closed.push(entry);pool.delete(entry.pair)}})
 assert.equal(answer(await f.invoke(f.execA)),'CURRENT')
 assert.equal(seen.length,2);assert.equal(seen[0],seen[1]);assert.equal(closed.length,1);assert.equal(closed[0].completed,true);assert.equal(closed[0].call,f.execA);assert.equal(pool.size,0)
})
test('revision callback exception discards only failed pair and next call remains recoverable',bounded,async t=>{
 const f=await fixture(t),pool=new Map(),ended=[];let fail=true
 f.host.bindDshSession(f.a,async(scope,op,q,{pair})=>{
  if(op==='context'){pool.set(pair,{pending:true});return {revision:7,context:'CURRENT',answer:'CURRENT',method:'record'}}
  assert.ok(pool.has(pair));if(fail){fail=false;throw Error('Synthetic revision failure')}
  return {revision:7,context:''}
 },{isAuthorized:()=>true,onPairClosed:entry=>{ended.push(entry);pool.delete(entry.pair)}})
 rejected(await f.invoke(f.execA));assert.equal(pool.size,0);assert.equal(ended[0].completed,false)
 assert.equal(answer(await f.invoke(f.execA)),'CURRENT');assert.equal(pool.size,0);assert.equal(ended.length,2);assert.equal(ended[1].completed,true);assert.notEqual(ended[0].pair,ended[1].pair)
})
test('context response followed by execution cancellation notifies incomplete pair for pool discard',bounded,async t=>{
 const f=await fixture(t),pool=new Map(),ended=[],abort=new AbortController();f.execA.signal=abort.signal
 f.host.bindDshSession(f.a,async(scope,op,q,{pair})=>{assert.equal(op,'context');pool.set(pair,'pending');abort.abort();return {revision:7,context:'OLD',answer:'OLD',method:'record'}},
 {isAuthorized:()=>true,onPairClosed:entry=>{ended.push(entry);pool.delete(entry.pair)}})
 rejected(await f.invoke(f.execA));assert.equal(pool.size,0);assert.equal(ended.length,1);assert.equal(ended[0].completed,false)
})
test('asynchronous or failed pair cleanup cannot leave a successful answer or reusable channel',bounded,async t=>{
 const f=await fixture(t),ca=callback('CURRENT')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true,onPairClosed:async()=>{}})
 rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,2);rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,2)
 const cb=callback('RECOVERED');f.host.bindDshSession(f.a,cb.read,{isAuthorized:()=>true});assert.equal(answer(await f.invoke(f.execA)),'RECOVERED')
})
test('synchronous permission callback replacing header is rejected before query dispatch',bounded,async t=>{
 const f=await fixture(t),ca=callback('OLD');let checks=0
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>{if(++checks===3)f.a.session.header={...f.a.session.header};return true}})
 rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,0)
 const fresh=callback('RECOVERED');f.host.bindDshSession(f.a,fresh.read,{isAuthorized:()=>true});assert.equal(answer(await f.invoke(f.execA)),'RECOVERED')
})
test('existing four-second timeout retires only its pair and permits trusted same-agent rebind',bounded,async t=>{
 const f=await fixture(t),gate=deferred(),entered=deferred(),pool=new Map(),ended=[]
 f.host.bindDshSession(f.a,async(scope,op,q,{pair,signal})=>{
  assert.equal(op,'context');pool.set(pair,'pending');entered.resolve(signal);await gate.promise
  if(signal.aborted)throw Error('Synthetic cancelled old response')
  return {revision:7,context:'OLD',answer:'OLD',method:'record'}
 },{isAuthorized:()=>true,onPairClosed:entry=>{ended.push(entry);pool.delete(entry.pair)}})
 const work=f.invoke(f.execA),signal=await entered.promise;rejected(await work)
 assert.equal(signal.aborted,true);assert.equal(pool.size,0);assert.equal(ended.length,1);assert.equal(ended[0].completed,false)
 const fresh=callback('AFTER-TIMEOUT');f.host.bindDshSession(f.a,fresh.read,{isAuthorized:()=>true})
 assert.equal(answer(await f.invoke(f.execA)),'AFTER-TIMEOUT');gate.resolve();await new Promise(resolve=>setImmediate(resolve));assert.equal(pool.size,0)
})
test('pair cleanup replacing the session header prevents a previously successful return',bounded,async t=>{
 const f=await fixture(t),ca=callback('CURRENT')
 f.host.bindDshSession(f.a,ca.read,{isAuthorized:()=>true,onPairClosed:()=>{f.a.session.header={...f.a.session.header}}})
 rejected(await f.invoke(f.execA));assert.equal(ca.calls.length,2)
 const fresh=callback('RECOVERED');f.host.bindDshSession(f.a,fresh.read,{isAuthorized:()=>true});assert.equal(answer(await f.invoke(f.execA)),'RECOVERED')
})
