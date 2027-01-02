import { testSocketEnv, testWorkerFile } from './windows_test_sockets.mjs'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync, mkdirSync, rmSync, existsSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
const repository = process.env.MEMORY_GUARD_TEST_REPOSITORY || dirname(dirname(fileURLToPath(import.meta.url)))
const python = process.env.MEMORY_GUARD_PYTHON
if (!python) throw new Error('Select isolated test interpreter')
const { createDshProjectHost } = await import(pathToFileURL(process.env.MEMORY_GUARD_PROJECT_HOST_FILE || join(repository, 'memory_guard/bridge/dsh_project_host.mjs')).href)
const { preparedMessageDigest } = await import(pathToFileURL(join(repository, 'memory_guard/bridge/dsh_recovery.mjs')).href)
const bounded = { timeout: 15000 }
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
async function until(callback) { const end = Date.now() + 5000; while (!callback()) { if (Date.now() > end) throw new Error('Checkpoint timeout'); await wait(5) } }
function fixture(t, options = {}, overrides = {}) {
  const root = mkdtempSync(join(tmpdir(), 'guard-project-host-')), cwd = join(root, 'checkout')
  mkdirSync(cwd)
  const env=testSocketEnv({})
  for (const key of ['SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC']) if (process.env[key]) env[key] = process.env[key]
  for (const key of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP']) env[key] = root
  const controller = {}, agents = new Map(), denied = new Set(), writeDenied = new Set()
  const project = { project:'synthetic-project',bank:'synthetic-bank',scopeStamp:'synthetic-scope',cwd,worker:{
    pythonExecutable:python,workerFile:testWorkerFile(repository,join(repository,'memory_guard/dsh_worker.py')),
    bootstrap:join(repository,'tests_guard/dsh_worker_factory.py'),cwd:root,env,options:{root,repository,...options},timeoutMs:5000 } }
  const config = { projects:[project],readPlugin:{name:'trusted-reader'},
    identity:(_client,projectId,path)=>projectId==='synthetic-project'&&path===cwd?'synthetic-scope':'different',
    isPrimary:agent=>agents.get(agent.id)===agent&&!denied.has(agent.id),
    isCurrent:binding=>agents.get(binding.sessionId)===binding.agent&&binding.controller===controller,
    isAuthorized:admission=>!writeDenied.has(admission.session_id)&&!denied.has(admission.session_id),
    isReadAuthorized:execution=>!denied.has(execution.agent.id),
    reviewOriginal:value=>({text:value}),...overrides }
  const host = createDshProjectHost(config)
  t.after(async()=>{await host.close();rmSync(root,{recursive:true,force:true,maxRetries:10,retryDelay:50})})
  function agent(id) { const value={id,session:{header:{id,cwd}}};agents.set(id,value);return value }
  const a=agent('a'),b=agent('b')
  const open=(value=a,signal)=>host.openSession({agent:value,controller,source:'existing',signal})
  const scope={client:'dsh',project:'synthetic-project',home:join(root,'gateway'),branch:'',zone:''}
  const pair=(value=a)=>({pair:Object.freeze({}),call:{agent:value},signal:new AbortController().signal})
  const admission=(value=a)=>({session_id:value.id,message_id:'message',request_id:'request',owner:true,primary_session:true,scope_identity:'synthetic-scope'})
  return {host,root,cwd,agents,denied,writeDenied,a,b,open,scope,pair,admission,config,agent}
}

test('startup host shares one actual child between two independent channels',bounded,async t=>{
  const f=fixture(t),[a,b]=await Promise.all([f.open(),f.open(f.b)])
  assert.equal(f.host.status().workers.length,1)
  assert.equal(f.host.status().sessions,2)
  assert.notEqual(f.host.status().workers[0].pid,process.pid)
  const pa=f.pair(),pb=f.pair(f.b)
  const [ra,rb]=await Promise.all([a.read(f.scope,'context','driver',pa),b.read(f.scope,'context','driver',pb)])
  assert.equal(ra.context,rb.context)
  a.close()
  assert.equal((await b.read(f.scope,'revision','',pb)).revision,rb.revision)
  b.onPairClosed(pb)
  assert.equal(f.host.status().pendingReadPairs,0)
  assert.equal((await b.request('status',{})).status,'ok')
  assert.equal(f.host.status().workers[0].state,'running')
})

test('synchronous read policy changing execution identity cannot dispatch a question',bounded,async t=>{
 const f=fixture(t,{}, {isReadAuthorized:execution=>{execution.call.agent={...execution.agent};return true}})
 const a=await f.open(),p=f.pair()
 await assert.rejects(a.read(f.scope,'context','driver',p))
 assert.equal(f.host.status().pendingReadPairs,0)
})

test('synchronous recording policy changing admission cannot confirm authorization',bounded,async t=>{
 const f=fixture(t,{}, {isAuthorized:admission=>{admission.session_id='foreign';return true}})
 const a=await f.open(),admission=f.admission()
 assert.equal(a.isAuthorized(admission),false)
 assert.equal(admission.session_id,'foreign')
})

test('opaque pairs cannot be borrowed by a sibling and old cleanup preserves a newer pair',bounded,async t=>{
  const f=fixture(t),a=await f.open(),b=await f.open(f.b),p=f.pair()
  await a.read(f.scope,'context','driver',p)
  await assert.rejects(b.read(f.scope,'revision','',{...p,call:{agent:f.b}}))
  a.onPairClosed(p)
  const next=f.pair();await a.read(f.scope,'context','driver',next)
  a.onPairClosed(p)
  assert.equal(typeof(await a.read(f.scope,'revision','',next)).revision,'number')
  a.onPairClosed(next)
})

test('read callback and call identity are independently enforced',bounded,async t=>{
  const f=fixture(t),a=await f.open(),p=f.pair(f.b)
  await assert.rejects(a.read(f.scope,'context','driver',p))
  assert.equal(f.host.status().pendingReadPairs,0)
  const good=f.pair();await a.read(f.scope,'context','driver',good)
  await assert.rejects(a.read(f.scope,'revision','',{...good,call:{agent:f.a}}))
  a.onPairClosed(good)
})

test('early pair retirement and completed pairs cannot restart with a new token',bounded,async t=>{
  const f=fixture(t),a=await f.open(),early=f.pair()
  a.onPairClosed(early)
  await assert.rejects(a.read(f.scope,'context','driver',early))
  const done=f.pair();await a.read(f.scope,'context','driver',done)
  await a.read(f.scope,'revision','',done);a.onPairClosed(done)
  await assert.rejects(a.read(f.scope,'context','driver',done))
  assert.equal(f.host.status().pendingReadPairs,0)
})

test('project scope and admission identity cannot be selected by request data',bounded,async t=>{
  const f=fixture(t),a=await f.open()
  await assert.rejects(a.read({...f.scope,project:'other'},'context','driver',f.pair()))
  await assert.rejects(a.request('read',{scope:f.scope,operation:'context'}))
  await assert.rejects(a.request('prepare',{admission:f.admission(f.b)}))
  assert.equal(a.isAuthorized({...f.admission(),scope_identity:'other'}),false)
  assert.equal(a.isAuthorized({...f.admission(),owner:false}),false)
  assert.equal(a.isAuthorized(f.admission()),true)
})

test('late host registry revocation rejects an actual in-flight result',bounded,async t=>{
  const f=fixture(t,{status_delay:0.08}),a=await f.open()
  const pending=a.request('status',{}),rejected=assert.rejects(pending)
  await until(()=>existsSync(join(f.root,'status-entered')))
  f.agents.delete(f.a.id)
  await rejected
  assert.equal(a.isAuthorized(f.admission()),false)
})

test('withdrawn recording grant still permits fixed-owner exclusion while blocking recording',bounded,async t=>{
  const f=fixture(t),a=await f.open(),admission=f.admission(),text='privacy restriction'
  const source={source_client:'dsh',session_client:'dsh',project:'synthetic-project',turn_id:JSON.stringify(['a','message']),role:'user',text,key:'',context:'',version:'v1',origin:'user_turn',sources:[],sensitive:[],record:false,withdrawn:true,subagent:false,temporary:false,project_only:false,quoted:false,chunked:false}
  f.writeDenied.add('a')
  assert.equal(a.isAuthorized(admission),false)
  const excluded=await a.request('excluded',{source,admission})
  assert.equal(excluded.excluded,true)
  for(const operation of ['prepare','qualify','observe']) await assert.rejects(a.request(operation,{source,admission}))
  assert.equal((await a.request('pending',{})).status,'ok')
  await assert.rejects(a.request('excluded',{source,admission:{...admission,session_id:'b'}}))
  await assert.rejects(a.request('excluded',{source,admission:{...admission,owner:false}}))
  await assert.rejects(a.request('excluded',{source,admission:{...admission,primary_session:false}}))
  await assert.rejects(a.request('excluded',{source,admission:{...admission,scope_identity:'other'}}))
  f.denied.add('a')
  await assert.rejects(a.request('excluded',{source,admission}))
})

test('side effects in public current and primary callbacks cannot preserve changed local identity',bounded,async t=>{
  let mutateCurrent=false,mutatePrimary=false
  const f=fixture(t,{}, {
    isCurrent(binding){if(mutateCurrent)binding.agent.session={header:binding.header};return true},
    isPrimary(agent){if(mutatePrimary)agent.session.header={...agent.session.header};return true},
  }),a=await f.open(),b=await f.open(f.b)
  mutateCurrent=true
  await assert.rejects(a.request('status',{}))
  mutateCurrent=false;mutatePrimary=true
  await assert.rejects(b.request('status',{}))
})

test('session header replacement and primary revocation block new work',bounded,async t=>{
  const f=fixture(t),a=await f.open(),b=await f.open(f.b)
  f.a.session.header={...f.a.session.header}
  await assert.rejects(a.request('status',{}))
  f.denied.add(f.b.id)
  await assert.rejects(b.request('status',{}))
})

test('plugin capability close permits cold reauthorization without replacing the child',bounded,async t=>{
  const f=fixture(t),a=await f.open(),pid=f.host.status().workers[0].pid
  a.close();const resumed=f.agent('a'),next=await f.open(resumed)
  assert.equal(f.host.status().workers[0].pid,pid)
  assert.equal((await next.request('status',{})).status,'ok')
  await assert.rejects(a.request('status',{}))
})

test('shared-project correction invalidates old pair and new sibling read observes7',bounded,async t=>{
  const f=fixture(t),a=await f.open(),b=await f.open(f.b),old=f.pair(f.b)
  await b.read(f.scope,'context','driver',old)
  const text='之前driver版本记错了，正确是7。',admission=f.admission()
  const message={id:'message',role:'user',content:[{type:'text',text}],source:{kind:'user',rpcId:'request'}}
  const source={source_client:'dsh',session_client:'dsh',project:'synthetic-project',turn_id:JSON.stringify(['a','message']),role:'user',text,key:'',context:'',version:'v1',origin:'user_turn',sources:[],sensitive:[],record:true,withdrawn:false,subagent:false,temporary:false,project_only:false,quoted:false,chunked:false}
  const message_digest=preparedMessageDigest(message),prepared=await a.request('prepare',{source,admission,message_digest})
  const result=await a.request('qualify',{sequence:prepared.sequence,turn_id:source.turn_id,source_version:'v1',admission,message_digest,state:'consumed',text,durable:true,session_id:'a',publicRead:true,observed_sequence:2,eventCount:3,inheritedEventCount:0})
  assert.equal(result.qualified,true)
  await assert.rejects(b.read(f.scope,'revision','',old));b.onPairClosed(old)
  const current=f.pair(f.b),read=await b.read(f.scope,'context','driver',current)
  assert.match(read.context,/"值":"7"/)
  await b.read(f.scope,'revision','',current);b.onPairClosed(current)
})

test('closing startup while the child is starting reaps owned worker',bounded,async t=>{
  const f=fixture(t,{startup_delay:1}),pending=f.open(),rejected=assert.rejects(pending)
  await until(()=>f.host.status().workers[0]?.pid)
  await f.host.close();await rejected
  assert.equal(f.host.status().closed,true)
  assert.equal(f.host.status().sessions,0)
  assert.equal(f.host.status().workers[0].state,'closed')
  await assert.rejects(f.open())
})

test('async policies and duplicate project bindings fail closed',bounded,async t=>{
  const f=fixture(t)
  assert.throws(()=>createDshProjectHost({...f.config,projects:[...f.config.projects,...f.config.projects]}))
  assert.throws(()=>createDshProjectHost({...f.config,identity:async()=> 'synthetic-scope'}))
  const other=createDshProjectHost({...f.config,isCurrent:async()=>true})
  await assert.rejects(other.openSession({agent:f.a,controller:{}}));await other.close()
})

test('abort affects one capability and total host close is idempotent',bounded,async t=>{
  const f=fixture(t),abort=new AbortController(),a=await f.open(f.a,abort.signal),b=await f.open(f.b)
  abort.abort()
  await assert.rejects(a.request('status',{}))
  assert.equal((await b.request('status',{})).status,'ok')
  await Promise.all([f.host.close(),f.host.close()])
  assert.equal(f.host.status().workers[0].state,'closed')
  assert.equal(existsSync(join(f.root,'worker-closed')),true)
})
