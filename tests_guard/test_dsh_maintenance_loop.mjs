import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createDshMaintenanceLoop } from '../memory_guard/bridge/dsh_maintenance_loop.mjs'
const pause = ms => new Promise(resolve => setTimeout(resolve,ms))
async function until(predicate) { const end=Date.now()+3000; while (!predicate()) { if (Date.now()>end) throw Error('Test checkpoint timed out'); await pause(2) } }

test('maintenance scheduler stays disabled until explicit start and polls idle steps',async () => {
 const abort=new AbortController(),call={},seen=[]
 const loop=createDshMaintenanceLoop({call,signal:abort.signal,intervalMs:10,step:async args=>{seen.push(args);return{status:'idle'}}})
 assert.deepEqual(loop.status(),{running:false,closed:false,steps:0,lastStatus:null})
 await pause(20);assert.equal(seen.length,0);assert.equal(loop.notify(),false)
 loop.start();await until(()=>seen.length>=3);await loop.close()
 assert.ok(seen.every(args=>args.call===call&&args.signal!==abort.signal))
 assert.equal(loop.status().running,false);assert.equal(loop.status().closed,true)
 const count=seen.length;await pause(25);assert.equal(seen.length,count)
})
test('maintenance scheduler coalesces notifications while one step is running',async () => {
 const abort=new AbortController();let release,calls=0,active=0,maximum=0
 const loop=createDshMaintenanceLoop({call:{},signal:abort.signal,intervalMs:60000,step:async()=>{
  calls++;active++;maximum=Math.max(maximum,active)
  if(calls===1)await new Promise(resolve=>{release=resolve})
  active--;return{status:'idle'}
 }})
 loop.start();await until(()=>release)
 for(let i=0;i<100;i++)assert.equal(loop.notify(),true)
 release();await until(()=>calls===2);await pause(25)
 assert.equal(calls,2);assert.equal(maximum,1);await loop.close()
})
test('maintenance scheduler drains verified pages then waits for the next wake',async () => {
 let calls=0
 const loop=createDshMaintenanceLoop({call:{},signal:new AbortController().signal,intervalMs:60000,
  step:async()=>({status:++calls<4?'verified':'deferred'})})
 loop.start();await until(()=>calls===4);await pause(20);assert.equal(calls,4)
 await loop.close();assert.equal(loop.status().steps,4)
})
test('maintenance scheduler cancels and joins its own in-flight step',async () => {
 let entered=false,cleaned=false
 const abort=new AbortController()
 const loop=createDshMaintenanceLoop({call:{},signal:abort.signal,intervalMs:10,step:async({signal})=>{
  entered=true
  await new Promise(resolve=>signal.addEventListener('abort',resolve,{once:true}))
  await pause(15);cleaned=true;throw Error('Cancelled')
 }})
 loop.start();await until(()=>entered);await loop.close();assert.equal(cleaned,true)
 assert.equal(loop.status().steps,0)
})
test('maintenance scheduler stops after authorization loss without automatic retry',async()=>{
 let calls=0;const failures=[]
 const loop=createDshMaintenanceLoop({call:{},signal:new AbortController().signal,intervalMs:10,
  onFailure:code=>failures.push(code),step:async()=>{calls++;throw Error('Permission lost')}})
 await loop.start();await pause(30)
 assert.equal(calls,1);assert.deepEqual(failures,['maintenance_scheduler_stopped'])
 assert.equal(loop.notify(),false);assert.throws(()=>loop.start());await loop.close()
})
test('maintenance scheduler rejects missing and invalid startup arguments',()=>{
 const valid={call:{},signal:new AbortController().signal,step:async()=>({status:'idle'})}
 for(const patch of [{intervalMs:0},{intervalMs:60001},{intervalMs:1.5},{signal:null},{call:null},{step:null}])
  assert.throws(()=>createDshMaintenanceLoop({...valid,...patch}))
 const abort=new AbortController();abort.abort()
 assert.throws(()=>createDshMaintenanceLoop({...valid,signal:abort.signal}))
})
