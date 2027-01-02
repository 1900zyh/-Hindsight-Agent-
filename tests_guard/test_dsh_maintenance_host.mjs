import { testSocketEnv, testWorkerFile } from './windows_test_sockets.mjs'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync, mkdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createDshProjectHost } from '../memory_guard/bridge/dsh_project_host.mjs'

const repository=dirname(dirname(fileURLToPath(import.meta.url))),python=process.env.MEMORY_GUARD_PYTHON
if(!python)throw Error('Select isolated test interpreter')
function fixture(t,{configured=true,policy}={}){
 const root=mkdtempSync(join(tmpdir(),'guard-maintenance-host-')),cwd=join(root,'checkout');mkdirSync(cwd)
 const env=testSocketEnv({})
 for(const key of ['SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC'])if(process.env[key])env[key]=process.env[key]
 for(const key of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'])env[key]=root
 const agents=new Map(),controller={},calls=[]
 const worker={pythonExecutable:python,workerFile:testWorkerFile(repository,join(repository,'memory_guard/dsh_worker.py')),bootstrap:join(repository,'tests_guard/dsh_worker_factory.py'),cwd:root,env,options:{root,repository},timeoutMs:5000}
 const entry={project:'synthetic-project',bank:'synthetic-bank',scopeStamp:'synthetic-scope',cwd,worker,
  ...(configured?{maintenance:{session:'a',worker}}:{})}
 const config={projects:[entry],readPlugin:{name:'trusted-reader'},identity:()=> 'synthetic-scope',
  isPrimary:a=>agents.get(a.id)===a,isCurrent:b=>agents.get(b.sessionId)===b.agent&&b.controller===controller,
  isAuthorized:()=>true,isReadAuthorized:()=>true,reviewOriginal:x=>x,
  ...(policy?{isMaintenanceAuthorized:(execution,binding)=>{calls.push({execution,binding});return policy(execution,binding)}}:{})}
 const host=createDshProjectHost(config)
 t.after(async()=>{await host.close();rmSync(root,{recursive:true,force:true,maxRetries:10,retryDelay:50})})
 const agent=id=>{const a={id,session:{header:{id,cwd}}};agents.set(id,a);return a}
 const a=agent('a'),b=agent('b')
 return{host,a,b,agents,calls,config,open:(value=a)=>host.openSession({agent:value,controller,source:'existing'}),args:(value=a)=>({call:{agent:value},signal:new AbortController().signal})}
}

test('maintenance stays absent by default and generic request cannot grant it',{timeout:15000},async t=>{
 const f=fixture(t,{configured:false}),cap=await f.open()
 assert.equal(cap.maintenanceStep,undefined)
 assert.equal(cap.startMaintenance,undefined)
 assert.deepEqual(f.host.status().maintenanceWorkers,[])
 await assert.rejects(cap.request('maintenance',{operation:'step',input:{}}))
 assert.equal((await cap.request('status',{})).status,'ok')
})
test('optional maintenance needs its separate current authorization before starting a process',{timeout:15000},async t=>{
 const f=fixture(t),cap=await f.open()
 assert.equal(typeof cap.maintenanceStep,'function')
 assert.equal(typeof cap.startMaintenance,'function')
 assert.equal(f.host.status().maintenanceWorkers[0].state,'new')
 await assert.rejects(cap.maintenanceStep(f.args()))
 assert.equal(f.host.status().maintenanceWorkers[0].pid,null)
 assert.throws(()=>cap.startMaintenance(f.args()))
 assert.equal(f.host.status().maintenanceWorkers[0].pid,null)
 assert.equal((await cap.request('status',{})).status,'ok')
})
test('sibling current sessions do not inherit the maintenance capability',{timeout:15000},async t=>{
 const f=fixture(t,{policy:()=>true}),cap=await f.open(f.b)
 assert.equal(cap.maintenanceStep,undefined)
 assert.deepEqual(f.host.status().maintenanceWorkers,[])
})
test('maintenance accepts only an exact current call and signal without target fields',{timeout:15000},async t=>{
 const f=fixture(t,{policy:()=>true}),cap=await f.open()
 for(const extra of [{page_id:'other'},{bank:'other'},{operation:'step'},{input:{}},{scope:{}}])
  await assert.rejects(cap.maintenanceStep({...f.args(),...extra}))
 await assert.rejects(cap.maintenanceStep(f.args(f.b)))
 await assert.rejects(cap.maintenanceStep({call:{agent:f.a}}))
 const aborted=new AbortController();aborted.abort()
 await assert.rejects(cap.maintenanceStep({call:{agent:f.a},signal:aborted.signal}))
 assert.equal(f.calls.length,0)
 assert.equal(f.host.status().maintenanceWorkers[0].pid,null)
})
test('async or mutating maintenance authorization cannot start an operation',{timeout:15000},async t=>{
 const f=fixture(t,{policy:async()=>true}),cap=await f.open()
 await assert.rejects(cap.maintenanceStep(f.args()))
 assert.equal(f.host.status().maintenanceWorkers[0].pid,null)
 const g=fixture(t,{policy:execution=>{execution.call.agent={...execution.agent};return true}}),other=await g.open()
 await assert.rejects(other.maintenanceStep(g.args()))
 assert.equal(g.host.status().maintenanceWorkers[0].pid,null)
})
test('capability close revokes and awaits its never-started maintenance worker',{timeout:15000},async t=>{
 const f=fixture(t,{policy:()=>true}),cap=await f.open()
 await cap.close()
 assert.equal(f.host.status().maintenanceWorkers[0].state,'closed')
 await assert.rejects(cap.maintenanceStep(f.args()))
 assert.equal(f.host.status().maintenanceWorkers[0].pid,null)
})
