// Actual pinned CLI and official staged hooks. Python parent owns storage.
import assert from 'node:assert/strict'
import {readFileSync,writeFileSync,realpathSync} from 'node:fs'
import {join,relative,isAbsolute,sep,toNamespacedPath} from 'node:path'
import {spawn} from 'node:child_process'
import {createInterface} from 'node:readline'
import {createHash} from 'node:crypto'
import {createCodexOriginalHost} from '../memory_guard/bridge/codex_original_host.mjs'
import {createCodexHookSupervisor} from '../memory_guard/bridge/codex_hook_ipc.mjs'
import {stageCodexOriginalCopy} from '../memory_guard/bridge/codex_original_stage.mjs'

const config=JSON.parse(readFileSync(process.argv[2],'utf8')),pending=new Map(),lines=createInterface({input:process.stdin})
let sequence=0,complete=false,host,supervisor,activeInvocation,live=true
const receipt={status:'running',realModelCalls:0,synthetic:true,storageStandin:false,officialNodeEntries:false,
  hookEvents:[],cliEvents:[],rpc:[],folds:[],modelProvider:'private-loopback-canned-responses'}
function emit(value){process.stdout.write(JSON.stringify(value)+'\n')}
lines.on('line',line=>{try{
  const frame=JSON.parse(line)
  if(frame.type==='boundary'){
    void (async()=>{
      try{
        assert.ok(activeInvocation)
        const parent=frame.headers.find(([name])=>name.toLowerCase()==='thread-id')?.[1]
        const primary=receipt.hookEvents.findLast(row=>row.event.hook_event_name==='UserPromptSubmit')?.event.session_id
        if(parent===primary){
          const notificationIds=await rpc('attested-notifications',{request:frame.request,hooks:readFileSync(join(config.work,'hook-probe.jsonl'),'utf8').trim().split(String.fromCharCode(10)).map(line=>JSON.parse(line).event)})
          activeInvocation.verifyModelRequest({...frame.request,input:frame.request.input.filter(item=>!notificationIds.includes(item.id))},frame.headers)
          await activeInvocation.beforeRead()
        }
        const hooks=readFileSync(join(config.work,'hook-probe.jsonl'),'utf8').trim().split(String.fromCharCode(10)).map(line=>JSON.parse(line).event)
        const prepared=await rpc('transform',{request:frame.request,headers:frame.headers,hooks})
        receipt.modelInputs??=[];receipt.modelInputs.push(structuredClone(prepared.input))
        emit({type:'boundary-result',id:frame.id,result:prepared})
      }catch(error){receipt.boundaryError=String(error.stack??error);emit({type:'boundary-result',id:frame.id,failed:true})}
    })()
    return
  }
  const row=pending.get(frame.id)
  if(!row)throw new Error('Unpaired parent response')
  pending.delete(frame.id);clearTimeout(row.timer)
  frame.failed?row.reject(new Error('Parent operation unconfirmed')):row.resolve(frame.result)
}catch{for(const row of pending.values())row.reject(new Error('Parent transport unavailable'));pending.clear()}})
function rpc(operation,payload={}){
  return new Promise((resolve,reject)=>{
    const id=++sequence,timer=setTimeout(()=>{pending.delete(id);reject(new Error('Parent operation timeout'))},20000)
    pending.set(id,{resolve,reject,timer});emit({type:'operation',id,operation,payload})
  })
}
const actualPath=path=>{
  const prefix=String.fromCharCode(92).repeat(2)+'?'+String.fromCharCode(92)
  return toNamespacedPath(realpathSync(path.startsWith(prefix)?path.slice(prefix.length):path))
}
const within=(root,path)=>{const part=relative(actualPath(root),actualPath(path));return !part||!(part==='..'||part.startsWith('..'+sep)||isAbsolute(part))}
try{
  const actual=createHash('sha256').update(readFileSync(config.cli)).digest('hex')
  assert.equal(actual,config.cliSha256)
  const staged=await stageCodexOriginalCopy(config.package,join(config.work,'staged-original'),{
    stageModule:join(config.repository,'memory_guard/bridge/stage.mjs'),adapterModule:join(config.repository,'memory_guard/bridge/adapters.mjs')})
  receipt.officialNodeEntries=staged.officialNodeEntries
  writeFileSync(join(config.work,'fixture-hook.mjs'),"import fs from 'node:fs';import {spawnSync} from 'node:child_process';const raw=fs.readFileSync(0,'utf8'),event=JSON.parse(raw);const result=spawnSync(process.execPath,['--import','./offline.mjs',process.argv[2]],{input:raw,env:process.env,encoding:'utf8',windowsHide:true});if(result.status===0&&event.hook_event_name==='UserPromptSubmit'){const memory=spawnSync(process.execPath,['--import','./offline.mjs','./staged/dist/codex-hook.js'],{input:raw,env:process.env,encoding:'utf8',windowsHide:true});process.stdout.write(memory.stdout??'');}fs.appendFileSync('./hook-probe.jsonl',JSON.stringify({event,status:result.status,error:result.stderr})+String.fromCharCode(10));process.stdout.write(result.stdout??'');process.stderr.write(result.stderr??'');process.exit(result.status??94);")
  const hooks={}
  for(const [event,file] of [['SessionStart','codex-sessionstart-hook.js'],['UserPromptSubmit','codex-hook.js'],['Stop','codex-stop-hook.js']]){
    hooks[event]=[{hooks:[{type:'command',command:'node ./fixture-hook.mjs ./staged-original/dist/'+file}]}]
  }
  writeFileSync(join(config.home,'codex/hooks.json'),JSON.stringify({hooks}))
  const sessions=new Map()
  host=createCodexOriginalHost({binding:config.binding,
    isCurrent:()=>live,
    approveSession:event=>sessions.get(event.session_id)===actualPath(event.transcript_path)&&event.cwd===config.work,
    async readTranscript(path,{sessionId,signal}){
      signal.throwIfAborted();assert.equal(sessions.get(sessionId),actualPath(path))
      return rpc('readTranscript',{sessionId,path:sessions.get(sessionId)})
    },
    async foldTranscript(rows,expected){const value=await rpc('foldTranscript',{rows,expected});receipt.folds.push(value);return value},
    async request(operation,payload){receipt.rpc.push({operation,submission_id:payload.submission_id,turn:payload.native_turn_id});return rpc(operation,payload)},
    reviewOriginal(prompt){return{policy:{record:['driver / version = '+config.old,'driver / version = '+config.current].includes(prompt),withdrawn:false,subagent:false,temporary:false,
      project_only:false,quoted:false,chunked:false,sensitive:[]},provenance:{version:'v1',context:'',sources:[]},topic:null}},
    onFailure:code=>{receipt.failures??=[];receipt.failures.push(code)},
  })
  const supervisedHost=config.cancelAfterConsumed?{...host,observe(){throw new Error('Explicit fixture defers consumption review')}}:host
  supervisor=await createCodexHookSupervisor({host:supervisedHost,isCurrent:()=>live,
    onRejected:code=>{receipt.rejections??=[];receipt.rejections.push(code)},
    onSessionStart(event,details){
      if(event.cwd!==config.work||!['startup','resume'].includes(event.source)||!within(join(config.home,'codex/sessions'),event.transcript_path))return false
      if(details.expectedSessionId&&event.source!=='resume')return false
      const path=actualPath(event.transcript_path),prior=sessions.get(event.session_id)
      if(prior&&prior!==path)return false
      sessions.set(event.session_id,path)
      return true
    },onHook(event,result){receipt.hookEvents.push({event:structuredClone(event),result})},
  })
  async function execute(prompt,sessionId){
    const readEnv=await rpc('begin-boundary',{prompt,sessionId});activeInvocation=supervisor.begin(prompt,{expectedSessionId:sessionId})
    const args=['exec','--skip-git-repo-check','--json','--dangerously-bypass-hook-trust',...(sessionId?['resume',sessionId]:[]),prompt]
    const events=await new Promise((resolve,reject)=>{
      const child=spawn(config.cli,args,{cwd:config.work,env:{...config.env,...activeInvocation.env,...readEnv},windowsHide:true,stdio:['ignore','pipe','pipe']})
      void rpc('process-start',{pid:child.pid,prompt,sessionId}).catch(reject)
      let out='',error=''
      const timer=setTimeout(()=>{child.kill();reject(new Error('CLI timeout'))},30000)
      child.stdout.on('data',chunk=>out+=chunk);child.stderr.on('data',chunk=>error+=chunk)
      child.on('error',reject);child.on('close',code=>{clearTimeout(timer)
        if(code!==0){receipt.cliError=error;reject(new Error('CLI failed'));return}
        try{resolve(out.trim().split('\n').map(line=>JSON.parse(line)))}catch(e){reject(e)}})
    })
    await rpc('process-end',{prompt,sessionId,thread:events.find(row=>row.type==='thread.started')?.thread_id})
    assert.equal(events.at(-1).type,'turn.completed');receipt.cliEvents.push(events)
    if(config.cancelAfterConsumed){
      const promptHook=receipt.hookEvents.findLast(row=>row.event.hook_event_name==='UserPromptSubmit').event
      const rows=await rpc('readTranscript',{sessionId:promptHook.session_id,path:actualPath(promptHook.transcript_path)})
      const folded=await rpc('foldTranscript',{rows,expected:{session_id:promptHook.session_id,cwd:config.work,
        turn_id:promptHook.turn_id,prompt_digest:createHash('sha256').update(prompt,'utf8').digest('hex'),owner_primary:true}})
      assert.equal(folded.state,'consumed')
      receipt.folds.push(folded)
      activeInvocation.cancel();activeInvocation=null
      await assert.rejects(host.beforeRead(),/permission/)
      receipt.nativeConsumedThenCancelledReadBlocked=true
      return promptHook.session_id
    }
    await activeInvocation.recover()
    activeInvocation.finish();activeInvocation=null;await rpc('finish-boundary')
    return events.find(row=>row.type==='thread.started').thread_id
  }
  const session=await execute('driver / version = '+config.old)
  await execute('driver / version = '+config.current,session)
  await rpc('bind-retained-original')
  const prompt='driver 当前版本号是多少？ Use spawn_agent with fork_context true. User literal '+config.marker+' stays.'
  await execute(prompt,session)
  await rpc('delete-retained-original')
  await execute(prompt,session)

  receipt.session=session;receipt.sibling=session
  receipt.current=await rpc('current')
  receipt.summary=await rpc('inspect-boundaries')
  assert.equal(receipt.sibling,session)
  assert.equal(receipt.summary.forkRequests,2)
  assert.equal(receipt.summary.childReadCalls,0)
  assert.equal(receipt.summary.childOwnedAfter,0)
  assert.equal(receipt.summary.parentAfterDeletionUnknown,true)
  await supervisor.close();await host.close()
  assert.equal(createHash('sha256').update(readFileSync(config.cli)).digest('hex'),actual)
  receipt.status='passed'
}catch(error){receipt.status='failed';receipt.error=String(error.stack??error);process.exitCode=1}
finally{
  activeInvocation?.cancel();live=false
  if(supervisor)await supervisor.close()
  if(host)await host.close()
  receipt.host=host?.status();receipt.supervisor=supervisor?.status()
  for(const row of pending.values()){clearTimeout(row.timer);row.reject(new Error('Fixture complete'))}
  pending.clear();lines.close();process.stdin.pause();complete=true
  emit({type:'done',receipt})
}
