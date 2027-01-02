import { testSocketEnv, testWorkerFile } from './windows_test_sockets.mjs'
import assert from 'node:assert/strict'

import {mkdirSync,readFileSync,writeFileSync,existsSync} from 'node:fs'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'
import {Socket} from 'node:net'

const [root,sdk,repo,python,bootstrap,mode,settingsFile]=process.argv.slice(2)
const {createTaskActionCardsService,registerTaskCardActions}=await import(pathToFileURL(join(repo,'memory_guard/bridge/task_card_actions.mjs')).href)
const {createProjectWorker}=await import(pathToFileURL(join(repo,'memory_guard/bridge/project_worker.mjs')).href)
let ctx,tools,intake,agent,cardActions,worker,allowed=true,invalidated=false
const policyChecks=[],workerRequests=[]
async function request(operation,value={}){
 workerRequests.push({operation,value})
 if(operation==='inspect')return worker.request('status',{diagnostic:'inspect'})
 if(operation==='finish'){
  await worker.request('status',{diagnostic:'release-child'})
  const terminal=await worker.request('task',{operation:'continue',input:{}})
  assert.equal(terminal.status,'read_result')
  return worker.request('status',{diagnostic:'inspect'})
 }
 const input=operation==='ingress'?{...value,reply_to:''}:operation==='proposal'?{question:value.cardId}:operation==='execute'?{}:value
 const op=operation==='ingress'?'receive':operation==='proposal'?'propose':operation==='approve-card'?'approve':operation==='execute'?value.operation:operation
 return worker.request('task',{operation:op,input})
}
const receipt={status:'running',syntheticProvider:true,syntheticPeerScope:true,realModelCalls:0,networkAttempts:0,versions:{},inputs:[],userEvents:[],assistantEvents:[],admissions:[],cardCalls:[],approvals:[],toolResults:[],errors:[]}
const text=value=>[{type:'text',text:value}]
const original=value=>value?.[Symbol.for('cordis.original')]??value
try{
 globalThis.fetch=Socket.prototype.connect=()=>{receipt.networkAttempts++;throw Error('network forbidden')}
 const names=['cordis','dsh-llm','dsh-session-persistence-jsonl','dsh-session-data-persisted','dsh-session-store','dsh-session-projection','dsh-session-query','dsh-agent','dsh-system-prompt','dsh-tools','dsh-tool-registry-native','dsh-agent-loop','dsh-typert-registry','dsh-api-remote-access','dsh-api-gateway','dsh-action-cards']
 const mods={}
 for(const name of names){mods[name]=await import(pathToFileURL(join(sdk,name,'lib/index.js')).href);receipt.versions[name]=JSON.parse(readFileSync(join(sdk,name,'package.json'),'utf8')).version}
 ctx=new mods.cordis.Context()
 const cwd=join(root,'checkout');mkdirSync(cwd)
 const detail={task_id:'UI-4',action:'compute',version:1,revision:1}
 let generated=0
 ctx.provide('llm',{async prepareCall(config){return {config,adapterDefaults:{},async *stream({messages}){
  receipt.inputs.push(structuredClone(messages));generated++
  if(generated===1){yield{type:'block-start',index:0,blockType:'text'};yield{type:'text-delta',index:0,text:'请选择 UI-4 或 API-8。'};yield{type:'block-end',index:0,block:text('请选择 UI-4 或 API-8。')[0]};yield{type:'finish',reason:{kind:'stop'}}}
  else if(generated===2){const fence=String.fromCharCode(96).repeat(3);const answer='请核对当前任务计算方案后选择确认。\n'+fence+'action-card\n'+JSON.stringify({action:'memory-task',title:'确认 UI-4 计算',brief:'核验界面结果，保留接口任务原状',details:detail})+'\n'+fence;yield{type:'block-start',index:0,blockType:'text'};yield{type:'text-delta',index:0,text:answer};yield{type:'block-end',index:0,block:text(answer)[0]};yield{type:'finish',reason:{kind:'stop'}}}
  else if(generated===3||generated===5){const block={type:'tool-call',id:'approved-task-'+generated,name:'task_run',arguments:'{}'};yield{type:'block-start',index:0,blockType:'tool-call'};yield{type:'tool-call-delta',index:0,id:block.id,name:block.name,argumentsDelta:'{}'};yield{type:'block-end',index:0,block};yield{type:'finish',reason:{kind:'tool-calls'}}}
  else{yield{type:'block-start',index:0,blockType:'text'};yield{type:'text-delta',index:0,text:'scripted'};yield{type:'block-end',index:0,block:text('scripted')[0]};yield{type:'finish',reason:{kind:'stop'}}}
 }}}})
 for(const name of names.filter(n=>!['cordis','dsh-llm','dsh-action-cards','dsh-api-gateway'].includes(n))){const m=mods[name];await ctx.plugin(m.default??m,name==='dsh-session-persistence-jsonl'?{root:join(root,'sessions'),compression:'none'}:name==='dsh-tool-registry-native'?{allow:['task_run','task_continue']}:{}).await()}
 const TaskActionCards=createTaskActionCardsService(mods['dsh-action-cards'].ActionCards)
 await ctx.plugin(TaskActionCards,{}).await()
 const reflection=await import(pathToFileURL(join(sdk,'dsh-action-cards/lib/typert.host.js')).href)
 ctx.typert.remotes.register({package:reflection.TYPERT.package,descriptors:reflection.TYPERT.invocations})
 await ctx.plugin(mods['dsh-api-gateway'].default,{}).await()
 const {stageDshController}=await import(pathToFileURL(join(repo,'memory_guard/bridge/dsh_controller_stage.mjs')).href)
 const {bindDshControllerIntake}=await import(pathToFileURL(join(repo,'memory_guard/bridge/dsh_controller.mjs')).href)
 const {identity}=await import(pathToFileURL(join(repo,'memory_guard/bridge/identity.mjs')).href)
 const {registerTaskExecutionTools}=await import(pathToFileURL(join(repo,'memory_guard/bridge/task_execution_tools.mjs')).href)
 ctx.provide('attachments',{imageLimits:{},admitPromptContent:async content=>content})
 ctx.provide('fileUploads',{registerAgentResolver(){return()=>{}},bindPrompt(){return{commit(){},[Symbol.dispose](){}}}})
 ctx.provide('agentDefaultModel',{});ctx.provide('workspaceRegistry',{archivedSessionIds:[]})
 const staged=stageDshController(join(sdk,'dsh-api-session-controller'),join(root,'controller.mjs'))
 receipt.versions['dsh-api-session-controller']=JSON.parse(readFileSync(join(sdk,'dsh-api-session-controller/package.json'),'utf8')).version
 const {SessionController}=await import(pathToFileURL(staged.output).href)
 const opened=await ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}});agent=opened.agent
 const workerRoot=join(root,'actual-worker');mkdirSync(workerRoot)
 const env=testSocketEnv({})
 for(const key of ['SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC'])if(process.env[key])env[key]=process.env[key]
 for(const key of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'])env[key]=workerRoot
 worker=createProjectWorker({pythonExecutable:python,workerFile:testWorkerFile(repo,join(repo,'memory_guard/dsh_worker.py')),bootstrap,cwd:workerRoot,env,
  binding:{client:'dsh',project:'card-fixture',bank:'card-bank',scope_identity:'worker-card-scope'},options:{root:workerRoot,repository:repo,session:agent.id,settings_file:settingsFile},timeoutMs:15000,
  authorizeRequest({operation,payload}){
   const boundary=existsSync(join(workerRoot,'final-submit-ready'))
   if(mode!=='allowed'&&operation==='task'&&payload.operation==='start'&&boundary){
    allowed=live=false
    if(mode==='invalidate-final'&&!invalidated){invalidated=true;worker.invalidate()}
   }
   policyChecks.push({operation,taskOperation:payload.operation??payload.diagnostic,allowed,finalBoundary:boundary})
   return allowed
  }})
 await worker.start()
 receipt.workerPid=worker.status().pid


 await ctx.plugin(SessionController,{}).await()
 const owner=ctx.extend({invocation:{peer:{principal:{kind:'owner'}}}})
 const stamp=identity('dsh','card-fixture',cwd),grants=new Map(),admitted=new Map(),consumed=new Map()
 let live=true,cardId,plan
 ctx.on('agent/error',entry=>receipt.errors.push(String(entry.error?.stack??entry.error)))
 ctx.on('session/event',(session,event)=>{if(session.id!==agent.id)return;if(event.type==='user/message')receipt.userEvents.push(structuredClone(event.data));if(event.type==='assistant/message'){const m=event.data.message;receipt.assistantEvents.push(structuredClone(m));if(m.content.some(p=>p.text?.includes('action-card')))cardId=m.id}})
 intake=bindDshControllerIntake({controller:ctx.sessionController,ctx,agent,ownerPrimarySession:true,project:'card-fixture',cwd,scopeStamp:stamp,identity,onMemoryFailure:code=>receipt.errors.push(code),
  isAuthorized:admission=>live&&grants.get(admission.request_id)?.messageId===admission.message_id,
  reviewOriginal(request,message){grants.set(request.requestId,{messageId:message.id});admitted.set(message.id,{request:structuredClone(request),message:structuredClone(message)});return{policy:{record:true,withdrawn:false,subagent:false,temporary:false,project_only:false,quoted:false,chunked:false,sensitive:[]},provenance:{version:'v1',context:'',sources:[]},topic:null}},
  applyExcludedOriginal:async()=>{throw Error('unexpected excluded fixture input')},
  async storeOriginal(payload,{signal}){signal.throwIfAborted();assert.ok(receipt.userEvents.some(m=>m.id===payload.admission.message_id));assert.ok(admitted.has(payload.admission.message_id));assert.ok(consumed.has(payload.admission.message_id));receipt.admissions.push({admission:payload.admission,input:consumed.get(payload.admission.message_id).input,result:consumed.get(payload.admission.message_id).result});return{stored:true,turn_id:payload.source.turn_id,source_version:payload.source.version}}
 })
 ctx.on('agent/pre-step',async(step,next)=>{const d=await next();if(d.kind!=='enter')return d;const user=d.messages.findLast(m=>m.source?.kind==='user');if(user&&!consumed.has(user.id)){assert.equal(live,true);const admission=admitted.get(user.id);assert.ok(admission);assert.equal(user.source.rpcId,admission.request.requestId);assert.deepEqual(user.content,admission.message.content);const input={session:agent.id,turn:user.source.rpcId,source:user.id,text:user.content.map(p=>p.text).join(String.fromCharCode(10))};const result=await request('ingress',input);assert.equal(live,true);consumed.set(user.id,{input,result})}return d},{prepend:true})
 tools=registerTaskExecutionTools({ctx,agent,project:'card-fixture',cwd,scopeStamp:stamp,identity,isAuthorized:({call})=>live&&original(call.agent)===original(agent),async request(operation,{signal,recheck}){assert.equal(recheck(),true);signal.throwIfAborted();const result=await request('execute',{operation});assert.equal(recheck(),true);signal.throwIfAborted();receipt.toolResults.push({operation,result});return result}})
 cardActions=registerTaskCardActions({ctx,agent,isCurrent:()=>live&&identity('dsh','card-fixture',agent.session.header.cwd)===stamp,onAction:event=>{receipt.cardCalls.push(event)},async approve(event,{recheck,signal}){assert.equal(recheck(),true);signal.throwIfAborted();const result=await request('approve-card',event);assert.equal(recheck(),true);receipt.approvals.push(result);return result}})
 const peerAbort=new AbortController(),peer={id:'synthetic-local-owner',ctx,principal:{kind:'owner'},signal:peerAbort.signal,interactions:'answer',async dispose(){peerAbort.abort()}}
 const invoke=(id,verb='approve',other=peer)=>ctx.typertGateway.invoke({namespace:'actionCards',method:'act',args:{agentId:agent.id,cardId:id,verb},peer:other,signal:new AbortController().signal})
 const ambiguousPrompt={sessionId:agent.id,requestId:'ambiguous-task',mode:'queue',content:text('继续')}
 assert.deepEqual(await owner.sessionController.prompt(ambiguousPrompt,new AbortController().signal),{accepted:true});await agent.whenIdle();await intake.flush()
 const ambiguous=consumed.get(receipt.userEvents.find(m=>m.source?.rpcId==='ambiguous-task').id).result
 assert.equal(ambiguous.status,'choose');assert.equal(ambiguous.execute,false)
 assert.deepEqual(new Set(ambiguous.view.检查点.map(x=>x.task_id)),new Set(['UI-4','API-8']))
 receipt.ambiguous=ambiguous
 const prompt={sessionId:agent.id,requestId:'select-task',mode:'queue',content:text('继续 UI-4 任务')}
 assert.deepEqual(await owner.sessionController.prompt(prompt,new AbortController().signal),{accepted:true});await agent.whenIdle();await intake.flush();assert.ok(cardId)
 const card=ctx.actionCards.view(agent.session).proposals[cardId];assert.ok(card);assert.deepEqual(card.details,detail)
 plan=await request('proposal',{cardId,details:card.details});assert.deepEqual({task_id:plan.task_id,action:plan.action,version:plan.version,revision:plan.revision},detail)
 receipt.cardId=cardId;receipt.proposal=plan;receipt.publicCard=card;receipt.unknown=await invoke('unknown-card');assert.equal(receipt.unknown.status,'refused')
 const bad={...peer,id:'synthetic-non-owner',principal:{kind:'share-viewer'}}
 try{await invoke(cardId,'approve',bad);throw Error('non-owner accepted')}catch(error){receipt.nonOwnerDenied=String(error).includes('access denied');assert.equal(receipt.nonOwnerDenied,true)}
 receipt.approved=await invoke(cardId);assert.equal(receipt.approved.status,'settled')
 receipt.duplicate=await invoke(cardId);assert.equal(receipt.duplicate.status,'refused')
 receipt.before=await request('inspect');assert.equal(receipt.before.processStarts,0)
 await owner.sessionController.prompt({sessionId:agent.id,requestId:'execute-task',mode:'queue',content:text('继续')},new AbortController().signal)
 await agent.whenIdle()
 if(mode!=='allowed'){
  assert.equal(allowed,false)
  allowed=live=true
  // The existing worker request and cancellation path must drain before the
  // independently reauthorized inspection. The test bootstrap serializes its
  // task calls, avoiding a stale pre-dispatch file snapshot under invalidation.
  receipt.blocked=await request('inspect')
  assert.equal(receipt.blocked.processStarts,0)
  assert.equal(receipt.blocked.operationReceipt.status,'unknown')
  // Remove only the deterministic test barrier. Parent grant is separately
  // reauthorized above, existing operation remains unknown and cannot retry.
  const {unlinkSync}=await import('node:fs');unlinkSync(join(workerRoot,'final-submit-ready'))
  receipt.afterRegrant=await request('execute',{operation:'start'})
  assert.equal(receipt.afterRegrant.executed,false)
  receipt.final=await request('inspect')
  assert.equal(receipt.final.processStarts,0)
  assert.equal(receipt.final.operationReceipt.status,'unknown')
 }else{
  await intake.flush()
  receipt.initialUnknown=await request('inspect');assert.equal(receipt.initialUnknown.operationReceipt.status,'unknown')
  receipt.observed=await request('execute',{operation:'start'});assert.equal(receipt.observed.status,'track')
  assert.equal((await request('inspect')).processStarts,1)
  // Build a fresh host in a fresh root over the same owned TaskStore. It has
  // no approvals or execution handles and can observe the original child only.
  const restoredRoot=join(root,'restored-worker');mkdirSync(restoredRoot)
  const restoredAgent=await ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}})
  const restoredSession=restoredAgent.agent.id
  const restoreEnv={...env};for(const key of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'])restoreEnv[key]=restoredRoot
  const restoredWorker=createProjectWorker({pythonExecutable:python,workerFile:testWorkerFile(repo,join(repo,'memory_guard/dsh_worker.py')),bootstrap,cwd:restoredRoot,env:restoreEnv,
    binding:{client:'dsh',project:'card-fixture',bank:'card-bank',scope_identity:'worker-card-scope'},
    options:{root:restoredRoot,repository:repo,session:restoredSession,settings_file:settingsFile,task_store:join(workerRoot,'tasks.sqlite3'),observe_root:workerRoot},timeoutMs:15000,
    authorizeRequest:()=>allowed})
  try{
    receipt.restorePhase='startup'
    await restoredWorker.start()
    const input={session:restoredSession,turn:'restore-current',source:'restore-current-sdk',text:'继续 UI-4 任务',reply_to:''}
    receipt.restorePhase='select'
    const selected=await restoredWorker.request('task',{operation:'receive',input})
    assert.equal(selected.status,'track')
    receipt.restorePhase='start-track'
    const tracked=await restoredWorker.request('task',{operation:'start',input:{}})
    assert.equal(tracked.status,'track');assert.equal(tracked.executed,false)
    receipt.restorePhase='continue-track'
    const continued=await restoredWorker.request('task',{operation:'continue',input:{}})
    assert.equal(continued.status,'track');assert.equal(continued.executed,false)
    receipt.restorePhase='inspect'
    const restoredState=await restoredWorker.request('status',{diagnostic:'inspect'})
    assert.equal(restoredState.processStarts,0)
    assert.equal(restoredState.otherTask.revision,1)
    await assert.rejects(restoredWorker.request('task',{operation:'receive',input:{...input,session:agent.id}}))
    receipt.restoredTask={inputProvenance:'direct trusted synthetic host input, not an SDK owner prompt',newSession:restoredSession,originalSession:agent.id,selected,tracked,continued,state:restoredState}
  }finally{
    receipt.restoredWorkerExit=await restoredWorker.close()
    await restoredAgent.dispose()
  }
  assert.equal((await request('inspect')).processStarts,1)
  receipt.final=await request('finish');assert.equal(receipt.final.operationReceipt.status,'succeeded')
 }
 receipt.policyChecks=policyChecks;receipt.workerRequests=workerRequests;receipt.mode=mode
 receipt.actualGateway=true;receipt.actualCardProjection=true;receipt.actualControllerOwnerAdmission=true
 receipt.actualProjectWorker=true;receipt.productTaskOperation=true;receipt.statusTaskShadow=false;receipt.synchronousParentPermissionQueries=true;receipt.actualHumanConsentCollected=false
 receipt.formalDesktopLoaded=false;receipt.liveRemoteLoginTested=false;receipt.realOwnedSubprocess=mode==='allowed';receipt.status='passed'
}catch(error){receipt.status='failed';receipt.intake=intake?.status();receipt.error=String(error.stack??error);process.exitCode=1}
finally{
 try{if(tools){tools.close();await tools.whenIdle()}cardActions?.close();intake?.dispose();if(ctx)await ctx.fiber.dispose()}catch(error){receipt.errors.push(String(error));process.exitCode=1}
 if(worker){receipt.workerExit=await worker.close();receipt.workerDiagnostic=worker.diagnostic()}
 receipt.policyChecks=policyChecks;receipt.workerRequests=workerRequests
 writeFileSync(join(root,'receipt.json'),JSON.stringify(receipt,null,2))
 process.stdout.write(JSON.stringify({status:receipt.status,mode,error:receipt.error,restorePhase:receipt.restorePhase,workerExit:receipt.workerExit,errors:receipt.errors,policyChecks:policyChecks.length,final:receipt.final})+'\n')
}
