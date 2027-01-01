import assert from 'node:assert/strict'
import { test } from 'node:test'
import { registerDshRecallRetirementGuard } from '../memory_guard/bridge/dsh_recall_retirement.mjs'
const bounded={timeout:3000}
const deferred=()=>{let resolve;const promise=new Promise(done=>{resolve=done});return {promise,resolve}}
const tick=()=>new Promise(resolve=>setTimeout(resolve,0))
function fixture(t,{busy=false,read,flush,maintenance}={}){
  const listeners=new Map(),lifetime=new Set(),failures=[],trace=[],registrations=[]
  const recall={id:'recall',role:'user',source:{kind:'plugin:hindsight',form:'recall'},content:[{type:'text',text:'stale6'}]}
  let messages=[recall],seq=1
  const session={header:{id:'a',cwd:'fixed'},surface:{nodes:[0]},get seq(){return seq},
    deriveMessages(){return messages},async readEvents(){trace.push('read');if(read)await read();return [{seq:0,type:'user/message',data:recall}]},
    append(changes){trace.push('retire');messages=changes.map(row=>row[1]);seq++},}
  const agent={id:'a',session,runMaintenance(callback){trace.push('maintenance');if(maintenance)return maintenance(callback);if(busy)throw new Error('agent busy');return callback()}}
  const ctx={on(name,callback,options){registrations.push({name,options});if(!listeners.has(name))listeners.set(name,new Set());listeners.get(name).add(callback);return()=>listeners.get(name).delete(callback)},
    effect(factory){const cleanup=factory();lifetime.add(cleanup);return()=>{if(lifetime.delete(cleanup))cleanup()}}}
  const guard=registerDshRecallRetirementGuard({ctx,agent,timeoutMs:35,onFailure:code=>failures.push(code),
    async flushSession(value,{signal}){assert.equal(value,session);trace.push('flush');return flush?await flush(signal):true}})
  t.after(()=>guard.close())
  async function step(value=agent){let next=0;const callback=[...listeners.get('agent/pre-step')??[]][0];
    const result=callback?await callback({agent:value,signal:new AbortController().signal},async()=>{trace.push('next');next++;return{kind:'enter'}}):{kind:'enter'};return{result,next}}
  const disposed=value=>{for(const callback of [...listeners.get('agent/disposed')??[]])callback({agent:value})}
  return {guard,agent,session,ctx,trace,failures,step,disposed,lifetime,listeners,registrations,messages:()=>messages,listenerCount:()=>[...listeners.values()].reduce((sum,rows)=>sum+rows.size,0)}
}

test('successful idle maintenance durably retires recall and removes every listener',bounded,async t=>{
  const f=fixture(t)
  assert.equal(await f.guard.attemptMaintenance(),true)
  assert.deepEqual(f.trace,['maintenance','read','retire','flush'])
  assert.equal(f.guard.status().retired,true)
  assert.equal(f.listenerCount(),0);assert.equal(f.lifetime.size,0)
})
test('realistic busy maintenance leaves a guard that retires before next step',bounded,async t=>{
  const f=fixture(t,{busy:true})
  assert.equal(await f.guard.attemptMaintenance(),false)
  assert.equal(f.guard.status().closed,false)
  const {result,next}=await f.step()
  assert.deepEqual(result,{kind:'enter'});assert.equal(next,1)
  assert.deepEqual(f.trace,['maintenance','read','retire','flush','next'])
  assert.equal(f.listenerCount(),0)
})
test('failed durable flush rejects target pre-step and preserves retry listener',bounded,async t=>{
  let allowed=false
  const f=fixture(t,{flush:async()=>allowed})
  const rejected=await f.step()
  assert.deepEqual(rejected.result,{kind:'reject'});assert.equal(rejected.next,0)
  assert.equal(f.guard.status().closed,false);assert.equal(f.listenerCount(),2)
  allowed=true;assert.equal((await f.step()).next,1)
  assert.equal(f.guard.status().retired,true)
})
test('sibling agent and same-id impostor are unchanged by residual guard',bounded,async t=>{
  const f=fixture(t),sibling={id:'b',session:{header:{id:'b',cwd:'fixed'}}}
  assert.equal((await f.step(sibling)).next,1)
  assert.equal((await f.step({...f.agent})).next,1)
  assert.equal(f.guard.status().attempts,0)
  assert.equal(f.messages()[0].source.form,'recall')
})
test('original wrapped agent disposal removes only the target guard',bounded,async t=>{
  const f=fixture(t)
  f.disposed({...f.agent});assert.equal(f.guard.status().closed,false)
  f.disposed({[Symbol.for('cordis.original')]:f.agent})
  assert.equal(f.guard.status().closed,true);assert.equal(f.listenerCount(),0);assert.equal(f.lifetime.size,0)
})
test('controller lifetime cleanup removes all residual listeners',bounded,async t=>{
  const f=fixture(t)
  for(const stop of [...f.lifetime])stop()
  assert.equal(f.guard.status().closed,true);assert.equal(f.listenerCount(),0)
})
test('retirement timeout never invokes next or later appends after blocked read resumes',bounded,async t=>{
  const blocked=deferred(),f=fixture(t,{read:()=>blocked.promise})
  const result=await f.step()
  assert.deepEqual(result.result,{kind:'reject'});assert.equal(result.next,0)
  blocked.resolve();await tick()
  assert.equal(f.trace.includes('retire'),false);assert.equal(f.trace.includes('flush'),false)
  assert.equal(f.guard.status().closed,false)
})
test('bounded queued maintenance callback cannot mutate after timeout',bounded,async t=>{
  let callback
  const f=fixture(t,{maintenance:value=>{callback=value;return new Promise(()=>{})}})
  assert.equal(await f.guard.attemptMaintenance(),false)
  await assert.rejects(callback())
  assert.deepEqual(f.trace,['maintenance'])
  assert.equal(f.guard.status().closed,false)
})
test('closing while retire awaits aborts late mutation and removes listeners',bounded,async t=>{
  const blocked=deferred(),f=fixture(t,{read:()=>blocked.promise}),attempt=f.guard.attempt()
  await tick();f.guard.close();blocked.resolve()
  assert.equal(await attempt,false);assert.equal(f.trace.includes('retire'),false)
  assert.equal(f.listenerCount(),0)
})
test('header replacement blocks target pre-step without retiring foreign scope',bounded,async t=>{
  const f=fixture(t);f.session.header={...f.session.header}
  assert.deepEqual((await f.step()).result,{kind:'reject'})
  assert.equal(f.guard.status().attempts,0);assert.equal(f.trace.length,0)
})
test('target agent session replacement rejects instead of skipping residual protection',bounded,async t=>{
  const f=fixture(t);f.agent.session={header:{id:'a',cwd:'different'}}
  assert.deepEqual((await f.step()).result,{kind:'reject'})
  assert.equal(f.trace.length,0)
})
test('pre-step registration is prepended before downstream summary middleware',bounded,t=>{
  const f=fixture(t)
  assert.deepEqual(f.registrations.find(value=>value.name==='agent/pre-step').options,{prepend:true})
})
test('maintenance cancellation signal aborts pending retirement before late read resumes',bounded,async t=>{
  const read=deferred(),abort=new AbortController()
  const f=fixture(t,{maintenance:callback=>callback(abort.signal),read:()=>read.promise})
  const attempt=f.guard.attemptMaintenance();await tick();abort.abort();read.resolve()
  assert.equal(await attempt,false)
  assert.equal(f.trace.includes('retire'),false);assert.equal(f.trace.includes('flush'),false)
})
