import assert from 'node:assert/strict'
import {readFileSync,writeFileSync,realpathSync}from'node:fs'
import {join,isAbsolute,toNamespacedPath}from'node:path'
import {pathToFileURL}from'node:url'
import {createInterface}from'node:readline'
const config=JSON.parse(readFileSync(process.argv[2],'utf8'))
const load=name=>import(pathToFileURL(join(config.repository,'memory_guard/bridge',name+'.mjs')).href)
const {createCodexOriginalHost}=await load('codex_original_host')
const {createCodexHookSupervisor}=await load('codex_hook_ipc')
const {stageCodexOriginalCopy}=await load('codex_original_stage')
const lines=createInterface({input:process.stdin}),pending=new Map(),events=[],operations=[]
let serial=0,host,supervisor,invocation,live=true,hostCancelCalls=0
const emit=value=>process.stdout.write(JSON.stringify(value)+String.fromCharCode(10))
function rpc(operation,payload){
 return new Promise((resolve,reject)=>{const id=++serial,timer=setTimeout(()=>{pending.delete(id);reject(Error('parent timeout'))},10000);pending.set(id,{resolve,reject,timer});operations.push(operation);emit({type:'operation',id,operation,payload})})
}
const canonical=value=>toNamespacedPath(realpathSync(value))
async function finish(){
 let recoverRejected=false,readBlocked=false
 if(!config.preparationOnly){try{await invocation.recover()}catch{recoverRejected=true}}else recoverRejected=true
 try{await host.beforeRead()}catch{readBlocked=true}
 assert.ok(recoverRejected&&readBlocked)
 const status=host.status()
 assert.ok(status.submissions.length===1&&!['stored','excluded','cancelled'].includes(status.submissions[0].state))
 assert.deepEqual(operations,config.preparationOnly?['prepare']:['prepare','readTranscript','foldTranscript','qualify'])
 assert.equal(hostCancelCalls,0)
 emit({type:'done',receipt:{status:'passed',recoverRejected,readBlocked,hostCancelCalled:false,
  actualOfficialNodeHooks:true,actualPrivateIPC:true,events,operations,host:status,hostCancelCalls,realModels:0}})
 live=false;await supervisor.close();await host.close();lines.close();process.stdin.pause()
}
lines.on('line',line=>{
 try{const value=JSON.parse(line)
  if(value.type==='finish'){void finish().catch(error=>{emit({type:'failure',message:String(error.stack)});process.exitCode=1;lines.close();process.stdin.pause()});return}
  const row=pending.get(value.id);assert.ok(row);pending.delete(value.id);clearTimeout(row.timer)
  value.failed?row.reject(Error('parent rejected')):row.resolve(value.result)
 }catch{emit({type:'failure',message:'parent framing lost'});process.exitCode=1}
})
try{
 await stageCodexOriginalCopy(config.package,join(config.work,'staged-original'),{stageModule:join(config.repository,'memory_guard/bridge/stage.mjs'),adapterModule:join(config.repository,'memory_guard/bridge/adapters.mjs')})
 const hooks={}
 for(const [event,file]of[['SessionStart','codex-sessionstart-hook.js'],['UserPromptSubmit','codex-hook.js'],['Stop','codex-stop-hook.js']])hooks[event]=[{hooks:[{type:'command',command:'node --import ./offline.mjs ./staged-original/dist/'+file}]}]
 writeFileSync(join(config.home,'codex/hooks.json'),JSON.stringify({hooks}))
 const sessions=new Map()
 host=createCodexOriginalHost({binding:config.binding,isCurrent:()=>live,
  approveSession:event=>sessions.get(event.session_id)===canonical(event.transcript_path)&&event.cwd===config.work,
  readTranscript:(path,{sessionId})=>{assert.equal(sessions.get(sessionId),canonical(path));return rpc('readTranscript',{path,sessionId})},
  foldTranscript:(rows,expected)=>rpc('foldTranscript',{rows,expected}),
  request:(operation,payload)=>rpc(operation,payload),
  reviewOriginal:()=>({policy:{record:true,withdrawn:false,subagent:false,temporary:false,project_only:false,quoted:false,chunked:false,sensitive:[]},provenance:{version:'v1',context:'',sources:[]},topic:null})})
 const actual=host
 host=Object.freeze({...actual,cancel(...args){hostCancelCalls++;return actual.cancel(...args)}})
 supervisor=await createCodexHookSupervisor({host,isCurrent:()=>live,onSessionStart(event){
  assert.equal(event.cwd,config.work);assert.equal(event.source,'startup');assert.ok(isAbsolute(event.transcript_path));sessions.set(event.session_id,canonical(event.transcript_path));return true
 },onHook(event,result){events.push({event,result})}})
 invocation=supervisor.begin(config.prompt)
 emit({type:'ready',env:invocation.env})
}catch(error){emit({type:'failure',message:String(error.stack)});process.exitCode=1;lines.close();process.stdin.pause()}
