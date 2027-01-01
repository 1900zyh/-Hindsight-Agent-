import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createCodexOriginalHost } from '../memory_guard/bridge/codex_original_host.mjs'
const bounded={timeout:3000}
const uuid='12345678-1234-1234-1234-123456789012',turn='22345678-1234-1234-1234-123456789012'
const deferred=()=>{let resolve;const promise=new Promise(done=>resolve=done);return{promise,resolve}}
function fixture(t,changes={}){
  const rpc=[],reviews=[],transcripts=[]
  let allowed=true,primary=true
  const binding={client:'codex',project:'synthetic',bank:'synthetic',scopeStamp:'a'.repeat(64),cwd:process.cwd()}
  const options={binding,isCurrent:()=>allowed,approveSession:()=>primary,
    readTranscript:async(path,details)=>{transcripts.push({path,details});return[{synthetic:true}]},
    foldTranscript:async(rows,expected)=>({state:'consumed',message_id:'32345678-1234-1234-1234-123456789012',
      text:'synthetic actual prompt',prompt_digest:expected.prompt_digest}),
    reviewOriginal(prompt,admission){reviews.push({prompt,admission});return{record:true}},
    async request(operation,payload,details){rpc.push({operation,payload,details});return{
      status:operation==='prepare'?'prepared':'retained',submission_id:payload.submission_id,
      native_turn_id:payload.native_turn_id,prompt_digest:payload.prompt_digest,qualified:true,stored:true}},...changes}
  const host=createCodexOriginalHost(options)
  t.after(()=>host.close())
  const event={hook_event_name:'UserPromptSubmit',session_id:uuid,turn_id:turn,cwd:binding.cwd,
    prompt:'synthetic actual prompt',transcript_path:import.meta.filename}
  return{host,event,rpc,reviews,transcripts,revoke(){allowed=false},denyPrimary(){primary=false}}
}

test('actual supervisor submission prepares then independently qualifies before handoff',bounded,async t=>{
  const f=fixture(t),token=f.host.begin(f.event.prompt)
  await f.host.acceptHook(token,f.event)
  await assert.rejects(f.host.beforeRead(),/pending/)
  await f.host.observe(token)
  await f.host.beforeRead()
  assert.deepEqual(f.rpc.map(row=>row.operation),['prepare','qualify','observe'])
  assert.equal(f.transcripts.length,1)
  assert.equal(f.host.status().submissions[0].state,'stored')
})

test('primary grant cannot be inferred from ordinary hook field absence',bounded,async t=>{
  const f=fixture(t),token=f.host.begin(f.event.prompt)
  f.denyPrimary()
  assert.throws(()=>f.host.acceptHook(token,f.event),/primary/)
  assert.equal(f.rpc.length,0)
})

test('explicit child or changed prompt metadata never prepares',bounded,async t=>{
  for(const change of [{agent_id:'child'},{agent_type:'explorer'},{prompt:'foreign'},{cwd:'foreign'}]){
    const f=fixture(t),token=f.host.begin(f.event.prompt)
    assert.throws(()=>f.host.acceptHook(token,{...f.event,...change}),/source/)
    assert.equal(f.rpc.length,0)
  }
})

test('same turn cannot bind two independent submissions',bounded,async t=>{
  const f=fixture(t),first=f.host.begin(f.event.prompt),second=f.host.begin(f.event.prompt)
  await f.host.acceptHook(first,f.event)
  assert.throws(()=>f.host.acceptHook(second,f.event),/already bound/)
  assert.equal(f.rpc.length,1)
})

test('hook duplicate and observe duplicate share original work',bounded,async t=>{
  const f=fixture(t),token=f.host.begin(f.event.prompt)
  const first=f.host.acceptHook(token,f.event),second=f.host.acceptHook(token,structuredClone(f.event))
  assert.equal(first,second);await first
  const observed=f.host.observe(token),joined=f.host.observe(token)
  assert.equal(observed,joined);await observed
  assert.equal(f.rpc.filter(row=>row.operation==='prepare').length,1)
  assert.equal(f.rpc.filter(row=>row.operation==='observe').length,1)
})

test('revocation while independent log read waits prevents local qualification',bounded,async t=>{
  const entered=deferred(),release=deferred()
  const f=fixture(t,{readTranscript:async()=>{entered.resolve();await release.promise;return[]}})
  const token=f.host.begin(f.event.prompt)
  await f.host.acceptHook(token,f.event)
  const work=f.host.observe(token),rejected=assert.rejects(work)
  await entered.promise;f.revoke();release.resolve();await rejected
  assert.deepEqual(f.rpc.map(row=>row.operation),['prepare'])
})

test('local qualification barrier permits reads while remote handoff remains pending',bounded,async t=>{
  const remote=deferred(),entered=deferred(),operations=[]
  const f=fixture(t,{async request(operation,payload){operations.push(operation)
    if(operation==='observe'){entered.resolve();await remote.promise}
    return{status:'prepared',submission_id:payload.submission_id,native_turn_id:payload.native_turn_id,
      prompt_digest:payload.prompt_digest,qualified:true,stored:true}}})
  const token=f.host.begin(f.event.prompt);await f.host.acceptHook(token,f.event)
  const work=f.host.observe(token);await entered.promise
  await f.host.beforeRead()
  assert.deepEqual(operations,['prepare','qualify','observe'])
  assert.equal(f.host.status().submissions[0].state,'qualified')
  remote.resolve();await work
})

test('cancelled submission cannot consume or obtain an original read grant',bounded,async t=>{
  const f=fixture(t),token=f.host.begin(f.event.prompt)
  await f.host.acceptHook(token,f.event)
  f.host.cancel(token)
  assert.throws(()=>f.host.observe(token))
  assert.deepEqual(f.rpc.map(row=>row.operation),['prepare'])
  await assert.rejects(f.host.beforeRead(),/permission/)
})

test('cancelling after confirmed stored state preserves local qualification for later reads',bounded,async t=>{
  const f=fixture(t),token=f.host.begin(f.event.prompt)
  await f.host.acceptHook(token,f.event);await f.host.observe(token)
  f.host.cancel(token);await f.host.beforeRead()
  assert.equal(f.host.status().submissions[0].state,'stored')
})

test('policy reentrant host close cannot release a preparation receipt',bounded,async t=>{
  let host,closeNext=false
  const f=fixture(t,{isCurrent(){if(closeNext)void host.close();return true},async request(operation,payload){
    closeNext=true
    return{status:'prepared',submission_id:payload.submission_id,native_turn_id:payload.native_turn_id,prompt_digest:payload.prompt_digest}}})
  host=f.host
  const token=host.begin(f.event.prompt)
  await assert.rejects(host.acceptHook(token,f.event),/permission/)
  assert.equal(host.status().closed,true)
  assert.notEqual(host.status().submissions[0].state,'prepared')
})

test('approveSession reentrant cancel prevents preparation',bounded,async t=>{
  let host,token
  const f=fixture(t,{approveSession(){host.cancel(token);return true}});host=f.host;token=host.begin(f.event.prompt)
  assert.throws(()=>host.acceptHook(token,f.event),/permission/)
  assert.equal(f.rpc.length,0)
})

test('restrictive excluded receipts must match all native preparation bindings',bounded,async t=>{
  const f=fixture(t,{reviewOriginal:()=>({policy:{record:false}}),async request(){return{
    status:'excluded',submission_id:'foreign',native_turn_id:turn,prompt_digest:'a'.repeat(64)}}})
  const token=f.host.begin(f.event.prompt)
  await assert.rejects(f.host.acceptHook(token,f.event),/binding/)
  await assert.rejects(f.host.beforeRead(),/pending/)
})

test('restrictive matching exclusion does not claim storage and permits current read',bounded,async t=>{
  const calls=[]
  const f=fixture(t,{reviewOriginal:()=>({policy:{record:false}}),async request(operation,payload){calls.push(operation);return{
    status:'excluded',submission_id:payload.submission_id,native_turn_id:payload.native_turn_id,prompt_digest:payload.prompt_digest}}})
  const token=f.host.begin(f.event.prompt)
  assert.equal((await f.host.acceptHook(token,f.event)).status,'excluded')
  assert.equal((await f.host.observe(token)).stored,false)
  await f.host.beforeRead()
  assert.deepEqual(calls,['excluded'])
})
