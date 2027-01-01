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
let sequence=0,complete=false,host,supervisor,activeInvocation,live=config.allowed===true
const receipt={status:'running',realModelCalls:0,synthetic:true,storageStandin:false,officialNodeEntries:false,
  hookEvents:[],cliEvents:[],rpc:[],folds:[],modelProvider:'private-loopback-canned-responses'}
function emit(value){process.stdout.write(JSON.stringify(value)+'\n')}
lines.on('line',line=>{try{
  const frame=JSON.parse(line)
  if(frame.type==='boundary'){
    void (async()=>{
      try{
        assert.ok(activeInvocation)
        activeInvocation.verifyModelRequest(frame.request,frame.headers)
        await activeInvocation.beforeRead()
        const messages=frame.request.input
        assert.equal(frame.request.store,false)
        const user=messages.findLast(row=>row.role==='user')
        assert.ok(user)
        const evidence=await rpc('evidence',{query:user.content.map(row=>row.text??'').join('')})
        assert.equal(typeof evidence.context,'string')
        const prepared={...frame.request,input:[...messages,{type:'message',role:'developer',content:[{type:'input_text',text:evidence.context}]}]}
        receipt.modelInputs??=[];receipt.modelInputs.push(structuredClone(prepared.input))
        emit({type:'boundary-result',id:frame.id,result:prepared})
      }catch{emit({type:'boundary-result',id:frame.id,failed:true})}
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
  const staged=await stageCodexOriginalCopy(config.package,join(config.work,'staged-'+config.phase),{
    stageModule:join(config.repository,'memory_guard/bridge/stage.mjs'),adapterModule:join(config.repository,'memory_guard/bridge/adapters.mjs')})
  receipt.officialNodeEntries=staged.officialNodeEntries
  writeFileSync(join(config.work,'fixture-hook.mjs'),"import fs from 'node:fs';import {spawnSync} from 'node:child_process';const raw=fs.readFileSync(0,'utf8'),event=JSON.parse(raw);const result=spawnSync(process.execPath,['--import','./offline.mjs',process.argv[2]],{input:raw,env:process.env,encoding:'utf8',windowsHide:true});fs.appendFileSync('./hook-probe.jsonl',JSON.stringify({event,status:result.status,error:result.stderr})+String.fromCharCode(10));process.stdout.write(result.stdout??'');process.stderr.write(result.stderr??'');process.exit(result.status??94);")
  const hooks={}
  for(const [event,file] of [['SessionStart','codex-sessionstart-hook.js'],['UserPromptSubmit','codex-hook.js'],['Stop','codex-stop-hook.js']]){
    hooks[event]=[{hooks:[{type:'command',command:'node ./fixture-hook.mjs ./staged-'+config.phase+'/dist/'+file}]}]
  }
  writeFileSync(join(config.home,'codex/hooks.json'),JSON.stringify({hooks}))
  const sessions=new Map(config.trustedSession?[[config.trustedSession.session_id,actualPath(config.trustedSession.transcript_path)]]:[])
  receipt.pid=process.pid;receipt.phase=config.phase;receipt.newProcessHasNoSubmissions=true
  receipt.recoveryAuthorizationChecks=0
  host=createCodexOriginalHost({binding:config.binding,
    isCurrent:()=>live,
    recoverySession(admission){assert.ok(config.trustedSession);assert.equal(admission.session_id,config.trustedSession.session_id);return{...config.trustedSession,cwd:config.work}},
    approveRecovery(admission,registration){receipt.recoveryAuthorizationChecks++;return live&&registration.session_id===config.trustedSession?.session_id&&sessions.get(admission.session_id)===actualPath(registration.transcript_path)},
    approveSession:event=>sessions.get(event.session_id)===actualPath(event.transcript_path)&&event.cwd===config.work,
    async readTranscript(path,{sessionId,signal}){
      signal.throwIfAborted();assert.equal(sessions.get(sessionId),actualPath(path))
      return rpc('readTranscript',{sessionId,path:sessions.get(sessionId)})
    },
    async foldTranscript(rows,expected){const value=await rpc('foldTranscript',{rows,expected});receipt.folds.push(value);return value},
    async request(operation,payload){receipt.rpc.push({operation,submission_id:payload.submission_id,turn:payload.native_turn_id});return rpc(operation,payload)},
    reviewOriginal(prompt){return{policy:{record:!prompt.includes('当前版本'),withdrawn:false,subagent:false,temporary:false,
      project_only:false,quoted:false,chunked:false,sensitive:[]},provenance:{version:'v1',context:'',sources:[]},topic:null}},
    onFailure:code=>{receipt.failures??=[];receipt.failures.push(code)},
  })
  const supervisedHost=config.phase==='prepare'?{...host,observe(){throw new Error('Explicit fixture defers consumption review')}}:host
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
    activeInvocation=supervisor.begin(prompt,{expectedSessionId:sessionId})
    receipt.invocationFingerprint=createHash('sha256').update(JSON.stringify(activeInvocation.env)).digest('hex')
    const args=['exec','--skip-git-repo-check','--json','--dangerously-bypass-hook-trust',...(sessionId?['resume',sessionId]:[]),prompt]
    const events=await new Promise((resolve,reject)=>{
      const child=spawn(config.cli,args,{cwd:config.work,env:{...config.env,...activeInvocation.env},windowsHide:true,stdio:['ignore','pipe','pipe']})
      let out='',error=''
      const timer=setTimeout(()=>{child.kill();reject(new Error('CLI timeout'))},30000)
      child.stdout.on('data',chunk=>out+=chunk);child.stderr.on('data',chunk=>error+=chunk)
      child.on('error',reject);child.on('close',code=>{clearTimeout(timer)
        if(code!==0){receipt.cliError=error;reject(new Error('CLI failed'));return}
        try{resolve(out.trim().split('\n').map(line=>JSON.parse(line)))}catch(e){reject(e)}})
    })
    assert.equal(events.at(-1).type,'turn.completed');receipt.cliEvents.push(events)
    if(config.phase==='prepare'){
      receipt.session=events.find(row=>row.type==='thread.started').thread_id
      receipt.trustedSession={session_id:receipt.session,transcript_path:receipt.hookEvents.find(row=>row.event.hook_event_name==='SessionStart').event.transcript_path}
      activeInvocation.finish();activeInvocation=null
      return receipt.session
    }
    await activeInvocation.recover()
    activeInvocation.finish();activeInvocation=null
    return events.find(row=>row.type==='thread.started').thread_id
  }
  assert.equal(host.status().submissions.length,0)
  if(config.phase==='prepare'){
    await assert.rejects(host.beforeRead(),/recovery/)
    assert.deepEqual(await host.recoverPending(),[])
    await execute('之前driver版本记错了，正确是7。')
    assert.deepEqual(receipt.rpc.map(row=>row.operation),['pending','prepare'])
    receipt.current=await rpc('current');assert.equal(receipt.current.value,'6')
  }else if(config.phase==='denied'){
    assert.throws(()=>host.recoverPending(),/permission/)
    assert.equal(receipt.rpc.length,0);assert.equal(receipt.folds.length,0)
    receipt.deniedWithoutDiscovery=true
  }else if(config.phase==='withheld'){
    await assert.rejects(host.recoverPending(),/discovery/)
    await assert.rejects(host.beforeRead(),/recovery/)
    assert.deepEqual(receipt.rpc.map(row=>row.operation),['pending'])
    assert.deepEqual(receipt.folds,[])
    receipt.readPermissionCannotHideUnapprovedOriginal=true
  }else{
    if(config.loseCommittedReceipt&&config.phase==='recover'){
      await assert.rejects(host.recoverPending(),/handoff/)
      await assert.rejects(host.beforeRead(),/recovery/)
      receipt.committedButUnacknowledgedRecoveryBlocked=true
    }else{
    receipt.recovered=await host.recoverPending()
    assert.equal(receipt.recovered.length,1)
    await host.beforeRead()
    receipt.current=await rpc('current');assert.equal(receipt.current.value,'7')
    if(config.phase==='recover'||config.loseCommittedReceipt&&config.phase==='duplicate'){
      await execute('driver 当前版本号是多少？',config.trustedSession.session_id)
      const values=receipt.modelInputs.at(-1).at(-1).content[0].text.split(String.fromCharCode(10)).flatMap(line=>{
        try{const row=JSON.parse(line);return typeof row?.值==='string'?[row.值]:[]}catch{return[]}})
      assert.deepEqual(values,['7']);receipt.nextQuestionCurrentEvidence='7'
    }
    }
    assert.equal(receipt.rpc.filter(row=>row.operation==='prepare').length,0)
  }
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
