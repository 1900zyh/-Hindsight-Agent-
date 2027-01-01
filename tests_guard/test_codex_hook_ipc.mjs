import assert from 'node:assert/strict'
import {test} from 'node:test'
import {createCodexHookSupervisor,sendCodexOriginalHook} from '../memory_guard/bridge/codex_hook_ipc.mjs'
const bounded={timeout:3000}
const session='12345678-1234-1234-1234-123456789012',turn='22345678-1234-1234-1234-123456789012'
async function fixture(t,changes={}){
  const trace=[]
  let allowed=true
  const host={begin(prompt){return Object.freeze({prompt})},async beforeRead(){trace.push('read')},async acceptHook(){trace.push('prepare');return{status:'prepared'}},async observe(){trace.push('observe');return{stored:true}},cancel(){trace.push('cancel')},...changes}
  const supervisor=await createCodexHookSupervisor({host,isCurrent:()=>allowed,
    onSessionStart(){trace.push('register');return true},onHook(event,result){trace.push(event.hook_event_name+':'+result.status)}})
  t.after(()=>supervisor.close())
  const invocation=supervisor.begin('prompt'),event=name=>({hook_event_name:name,session_id:session,turn_id:turn,
    prompt:'prompt',cwd:process.cwd(),transcript_path:import.meta.filename,...(name==='Stop'?{stop_hook_active:false}:{})})
  const send=value=>sendCodexOriginalHook(value,{env:invocation.env})
  return {trace,supervisor,invocation,event,send,revoke(){allowed=false}}
}
test('actual private IPC binds startup submission and stop to one invocation',bounded,async t=>{
  const f=await fixture(t)
  assert.deepEqual(await f.send(f.event('SessionStart')),{status:'registered'})
  assert.deepEqual(await f.send(f.event('UserPromptSubmit')),{status:'prepared'})
  assert.deepEqual(await f.send(f.event('Stop')),{status:'stored'})
  assert.deepEqual(f.trace,['register','SessionStart:registered','prepare','UserPromptSubmit:prepared','observe','Stop:stored'])
  f.invocation.finish();assert.equal(f.supervisor.status().invocations,0)
})
test('unregistered nonce and child metadata cannot register or prepare',bounded,async t=>{
  const f=await fixture(t)
  await assert.rejects(sendCodexOriginalHook(f.event('SessionStart'),{env:{...f.invocation.env,MEMORY_GUARD_CODEX_INVOCATION:'b'.repeat(64)}}))
  await assert.rejects(f.send({...f.event('SessionStart'),agent_id:'child',agent_type:'explorer'}))
  assert.deepEqual(f.trace,[])
})
test('submit before startup and replay after prepare are rejected',bounded,async t=>{
  const f=await fixture(t)
  await assert.rejects(f.send(f.event('UserPromptSubmit')))
  await f.send(f.event('SessionStart'));await f.send(f.event('UserPromptSubmit'))
  await assert.rejects(f.send(f.event('UserPromptSubmit')))
  assert.equal(f.trace.filter(value=>value==='prepare').length,1)
})
test('revocation closes existing invocation authority',bounded,async t=>{
  const f=await fixture(t);await f.send(f.event('SessionStart'));f.revoke()
  await assert.rejects(f.send(f.event('UserPromptSubmit')))
  assert.equal(f.trace.includes('prepare'),false)
})
test('stop uncertain consumption remains review and explicit supervisor recovery runs',bounded,async t=>{
  let count=0
  const f=await fixture(t,{async observe(){if(++count===1)throw new Error('Incomplete log')}})
  await f.send(f.event('SessionStart'));await f.send(f.event('UserPromptSubmit'))
  assert.deepEqual(await f.send(f.event('Stop')),{status:'review'})
  await f.invocation.recover();assert.equal(count,2)
})

test('full-input boundary binds actual current prompt and every native turn header',bounded,async t=>{
  const f=await fixture(t)
  assert.throws(()=>f.invocation.beforeRead(),/unconfirmed/)
  await f.send(f.event('SessionStart'));await f.send(f.event('UserPromptSubmit'))
  const request={store:false,input:[{type:'message',role:'user',content:[{type:'input_text',text:'prompt'}]}]}
  const headers=[['thread-id',session],['session-id',session],['x-codex-turn-metadata',JSON.stringify({
    thread_id:session,session_id:session,turn_id:turn,root_turn_id:turn})]]
  assert.equal(f.invocation.verifyModelRequest(request,headers),true)
  await f.invocation.beforeRead()
  for(const changed of [[...headers,['thread-id',session]],headers.filter(row=>row[0]!=='thread-id'),
    headers.map(row=>row[0]==='session-id'?[row[0],turn]:row)])assert.throws(()=>f.invocation.verifyModelRequest(request,changed))
  assert.throws(()=>f.invocation.verifyModelRequest({...request,store:true},headers))
  assert.throws(()=>f.invocation.verifyModelRequest({...request,previous_response_id:'remote'},headers))
  const changed=structuredClone(request);changed.input[0].content[0].text='foreign'
  assert.throws(()=>f.invocation.verifyModelRequest(changed,headers))
  for(const item of [{type:'item_reference',id:'remote'},{type:'compaction',encrypted_content:'opaque'},
    {type:'message',role:'user',content:'raw'},{type:'function_call',role:'developer'}]){
    assert.throws(()=>f.invocation.verifyModelRequest({...request,input:[item,...request.input]},headers))
  }
  const duplicate=headers.map(row=>row[0]==='x-codex-turn-metadata'?[row[0],row[1].replace('{','{"thread_id":"foreign",')]:row)
  assert.throws(()=>f.invocation.verifyModelRequest(request,duplicate),/Duplicate/)
})

test('excluded lifecycle stays excluded through both IPC hook responses',bounded,async t=>{
  const f=await fixture(t,{async acceptHook(){return{status:'excluded'}},async observe(){return{status:'excluded',stored:false}}})
  await f.send(f.event('SessionStart'))
  assert.deepEqual(await f.send(f.event('UserPromptSubmit')),{status:'excluded'})
  assert.deepEqual(await f.send(f.event('Stop')),{status:'excluded'})
})

test('missing preparation receipt cannot open a model request boundary',bounded,async t=>{
  const f=await fixture(t,{async acceptHook(){}})
  await f.send(f.event('SessionStart'))
  await assert.rejects(f.send(f.event('UserPromptSubmit')))
  assert.throws(()=>f.invocation.beforeRead(),/unconfirmed/)
})
