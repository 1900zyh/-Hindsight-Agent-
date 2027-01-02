import { testSocketEnv, testWorkerFile } from './windows_test_sockets.mjs'
// Actual worker protocol boundaries, synthetic startup task and permission.
import assert from 'node:assert/strict'
import {mkdirSync,readFileSync,writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'
const [root,repo,python,bootstrap]=process.argv.slice(2)
const {createProjectWorker}=await import(pathToFileURL(join(repo,'memory_guard/bridge/project_worker.mjs')).href)
const receipt={status:'running',realModelCalls:0,networkAttempts:0,syntheticStartup:true,scenarios:[]}
try{
 for(const disabled of [true,false]){
  const folder=join(root,disabled?'disabled':'enabled');mkdirSync(folder)
  const env=testSocketEnv({});for(const key of ['PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC'])if(process.env[key])env[key]=process.env[key]
  for(const key of ['TEMP','TMP','HOME','USERPROFILE','APPDATA','LOCALAPPDATA'])env[key]=folder
  const worker=createProjectWorker({pythonExecutable:python,workerFile:testWorkerFile(repo,join(repo,'memory_guard/dsh_worker.py')),bootstrap,cwd:folder,env,
   binding:{client:'dsh',project:'card-fixture',bank:'card-bank',scope_identity:'worker-card-scope'},
   options:{root:folder,repository:repo,session:'fixed-session',disableTasks:disabled},authorizeRequest:()=>true})
  let rejected=0
  try{
   await worker.start()
   const request=value=>worker.request('task',value)
   if(disabled){await assert.rejects(request({operation:'start',input:{}}));rejected++}
   else{
    for(const payload of [{operation:'shell',input:{}},{operation:'start',input:{task_id:'UI-4'}},{operation:'continue',input:{command:'anything'}},
     {operation:'start',input:{grant:true}},{operation:'receive',input:{session:'fixed-session',turn:'turn',source:'message',text:'继续',reply_to:'',origin:'live_user'}},
     {operation:'receive',input:{session:'sibling',turn:'turn',source:'message',text:'继续 UI-4 任务',reply_to:''}},
     {operation:'start',input:{},extra:true},{operation:'start',input:[]},{operation:'approve',input:{}}]){
      await assert.rejects(request(payload));rejected++
    }
    const good=await request({operation:'receive',input:{session:'fixed-session',turn:'actual-turn',source:'actual-message',text:'继续 UI-4 任务',reply_to:''}})
    assert.equal(good.task_id,'UI-4');assert.equal(good.status,'ready')
    const continued=await request({operation:'continue',input:{}});assert.equal(continued.executed,false)
   }
   assert.equal((await worker.request('pending')).status,'ok')
   const diagnostic=await worker.request('status',{diagnostic:'inspect'});assert.equal(diagnostic.processStarts,0)
   const result=await worker.close();assert.deepEqual(result,{code:0,signal:null})
   const persisted=JSON.parse(readFileSync(join(folder,'worker-task-state.json'),'utf8'));assert.equal(persisted.processStarts,0)
   receipt.scenarios.push({disabled,rejected,processStarts:0,workerExit:result,pendingStorageUnaffected:true,actualWorkerPid:diagnostic.pid})
  }finally{await worker.close()}
 }
 receipt.status='passed'
}catch(error){receipt.error=String(error.stack??error);process.exitCode=1}
writeFileSync(join(root,'boundary-receipt.json'),JSON.stringify(receipt,null,2))
process.stdout.write(JSON.stringify(receipt)+'\n')
