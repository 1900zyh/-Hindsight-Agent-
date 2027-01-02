import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync,rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join,dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createDshMaintenanceWorker } from '../memory_guard/bridge/dsh_maintenance_worker.mjs'
const repository=dirname(dirname(fileURLToPath(import.meta.url)))
const python=process.env.MEMORY_GUARD_PYTHON
if(!python)throw Error('Select isolated test interpreter')
for(const operation of ['step','startLoop'])for(const mutation of ['replaceCallAgent','closeHost','abortSignal','replaceSession'])
 test('final current policy cannot '+mutation+' during '+operation,async t=>{
  const root=mkdtempSync(join(tmpdir(),'guard-maintenance-policy-'))
  let service,calls=0
  const session={},agent={session},call={agent},abort=new AbortController()
  const mutate=()=>{
   if(mutation==='replaceCallAgent')call.agent={session}
   if(mutation==='closeHost')void service.close()
   if(mutation==='abortSignal')abort.abort()
   if(mutation==='replaceSession')agent.session={}
  }
  service=createDshMaintenanceWorker({
   worker:{pythonExecutable:python,workerFile:join(repository,'memory_guard/dsh_worker.py'),bootstrap:join(repository,'tests_guard/dsh_worker_factory.py'),cwd:root,env:{},options:{}},
   binding:{client:'dsh',project:'synthetic',bank:'synthetic',scope_identity:'synthetic'},agent,session,
   isAuthorized:()=>true,isCurrent:()=>{if(++calls===2)mutate();return true},onFailure:()=>{}
  })
  t.after(async()=>{await service.close();rmSync(root,{recursive:true,force:true})})
  const options={call,signal:abort.signal}
  if(operation==='step')await assert.rejects(service.step(options))
  else assert.throws(()=>service.startLoop(options))
  assert.equal(service.status().pid,null)
 })
