import { testSocketEnv, testWorkerFile } from './windows_test_sockets.mjs'
// Actual SDK owner prompts and pre-step task injection with scripted replies.
import assert from 'node:assert/strict'
import {mkdirSync,readFileSync,writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'
import {Socket} from 'node:net'

const [root,upstream,sdk,repo,python,settingsFile]=process.argv.slice(2)
const receipt={status:'running',providers:'scripted',realModelCalls:0,networkAttempts:0,
 inputs:[],outputs:[],userEvents:[],versions:{},failures:[],phases:[],actualOwnerPrompts:[]}
const text=value=>[{type:'text',text:value}]
const original=value=>value?.[Symbol.for('cordis.original')]??value
const initialEnv=process.env,initialCwd=process.cwd(),oldFetch=globalThis.fetch,oldConnect=Socket.prototype.connect
const contexts=[],hosts=[]
const project='projection-fixture',bank=project,cwd=join(root,'checkout'),home=join(root,'home')
const load=name=>import(pathToFileURL(join(repo,'memory_guard/bridge',name+'.mjs')).href)
try{
 mkdirSync(cwd);mkdirSync(home)
 const config=join(home,'synthetic.json')
 process.chdir(root)
 process.env={...testSocketEnv({}),SYSTEMROOT:initialEnv.SYSTEMROOT,WINDIR:initialEnv.WINDIR,PATH:initialEnv.PATH,
  HOME:home,USERPROFILE:home,APPDATA:home,LOCALAPPDATA:home,TEMP:root,TMP:root,TMPDIR:root,
  HINDSIGHT_CONFIG:config,MEMORY_GUARD_HOME:home,MEMORY_GUARD_ENABLED:'1'}
 globalThis.fetch=Socket.prototype.connect=()=>{receipt.networkAttempts++;throw Error('Fixture network prohibited')}
 const {identity}=await load('identity'),stamp=identity('dsh',project,cwd)
 const {stageHostCopy}=await load('stage'),{stageDshController}=await load('dsh_controller_stage')
 const {createDshProjectHost}=await load('dsh_project_host')
 writeFileSync(config,JSON.stringify({autoInject:'recall',sessionContext:[],mapPathToBank:{[cwd]:bank},
  harnesses:{dsh:{memoryGuardIdentities:{[project]:stamp}}}}))
 stageHostCopy(upstream,join(root,'plugin'))
 const {apply}=await import(pathToFileURL(join(root,'plugin/dist/dsh.js')).href)
 const readPlugin={name:'hindsight',apply}
 const services=['dsh-session-persistence-jsonl','dsh-session-data-persisted','dsh-session-store',
  'dsh-session-projection','dsh-session-query','dsh-agent','dsh-system-prompt','dsh-tools',
  'dsh-tool-registry-native','dsh-agent-loop']
 const modules={}
 for(const name of ['cordis',...services]){
  modules[name]=await import(pathToFileURL(join(sdk,name,'lib/index.js')).href)
  receipt.versions[name]=JSON.parse(readFileSync(join(sdk,name,'package.json'),'utf8')).version
 }
 function answer(messages){
  const task=messages.filter(m=>m.source?.kind==='plugin:memory-guard-task'&&m.source.form==='task-view')
  assert.ok(task.length<=1)
  if(!task.length)return'没有当前任务投影。'
  const view=JSON.parse(task[0].content[0].text.split('\n').at(-1))
  assert.equal(view.允许执行,false)
  if(view.任务==='choose'){assert.deepEqual(new Set(view.检查点.map(t=>t.task_id)),new Set(['UI-4','API-8']));return'请选择 UI-4 或 API-8，等待选择期间不执行。'}
  assert.equal(view.检查点[0]?.task_id,'UI-4')
  if(view.任务==='track'){
   assert.deepEqual(view.运行观察,{status:'running',source:'current_host_probe',new_execution:false})
   return'本次宿主观察确认 UI-4 已在运行，继续跟踪，本轮不重复启动。'
  }
  if(view.任务==='ready')return'已选择 UI-4，尚未执行。'
  return'需要核对当前任务状态。'
 }
 async function phase(label,{taskStore,observeRoot}={}){
  const ctx=new modules.cordis.Context();contexts.push(ctx)
  ctx.provide('llm',{async prepareCall(selection){return{config:selection,adapterDefaults:{},async *stream({messages}){
   const user=messages.findLast(m=>m.source?.kind==='user');assert.ok(user)
   const output=answer(messages)
   receipt.inputs.push({phase:label,requestId:user.source.rpcId,messages:structuredClone(messages)})
   receipt.outputs.push({phase:label,requestId:user.source.rpcId,text:output})
   yield{type:'block-start',index:0,blockType:'text'}
   yield{type:'text-delta',index:0,text:output}
   yield{type:'block-end',index:0,block:text(output)[0]}
   yield{type:'finish',reason:{kind:'stop'}}
  }}}})
  for(const name of services)await ctx.plugin(modules[name].default??modules[name],
   name==='dsh-session-persistence-jsonl'?{root:join(root,'sessions-'+label),compression:'none'}:
   name==='dsh-tool-registry-native'?{allow:[]}:{}).await()
  ctx.provide('attachments',{imageLimits:{},admitPromptContent:async content=>content})
  ctx.provide('fileUploads',{registerAgentResolver(){return()=>{}},retirePrompt(){},bindPrompt(){return{commit(){},[Symbol.dispose](){}}}})
  ctx.provide('agentDefaultModel',{currentSelection:()=>({provider:'fixture',model:'scripted'})})
  ctx.provide('remoteAccess',{allows:()=>true})
  ctx.provide('typert',{resources:{register(){}},lookups:{configure(){}},contexts:{configureHost(){}}})
  ctx.provide('typertGateway',{})
  ctx.provide('workspaceRegistry',{archivedSessionIds:[]})
  ctx.on('agent/error',({error})=>receipt.failures.push(String(error?.stack??error)))
  ctx.on('session/event',(session,event)=>{if(event.type==='user/message'&&event.data.source?.kind==='user')
   receipt.userEvents.push({phase:label,sessionId:session.id,message:structuredClone(event.data)})})
  const staged=stageDshController(join(sdk,'dsh-api-session-controller'),join(root,'controller-'+label+'.mjs'))
  receipt.controllerSourceSha256=staged.sourceSha256
  const {SessionController}=await import(pathToFileURL(staged.output).href)
  await ctx.plugin(SessionController,{}).await()
  const controller=ctx.sessionController
  const owner=ctx.extend({invocation:{peer:{principal:{kind:'owner'}}}})
  const opened=await ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}})
  const agent=opened.agent
  const workerRoot=join(root,'worker-'+label);mkdirSync(workerRoot)
  const env=testSocketEnv({})
  for(const k of ['SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC'])if(initialEnv[k])env[k]=initialEnv[k]
  for(const k of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'])env[k]=workerRoot
  let live=true,loaded
  const capabilities=new Map()
  const host=createDshProjectHost({readPlugin,identity,
   projects:[{project,bank,cwd,scopeStamp:stamp,task_session:agent.id,worker:{pythonExecutable:python,
    workerFile:testWorkerFile(repo,join(repo,'memory_guard/dsh_worker.py')),bootstrap:join(repo,'tests_guard/dsh_task_factory_bootstrap.py'),
    cwd:workerRoot,env,timeoutMs:20000,options:{root:workerRoot,repository:repo,session:agent.id,
     settings_file:settingsFile,projection_audit:true,...(taskStore?{task_store:taskStore,observe_root:observeRoot}:{})}}}],
   isPrimary:a=>live&&a.session.header.cwd===cwd&&!a.session.header.parentSession,
   isCurrent:b=>live&&original(ctx.agents.get(b.sessionId))===original(b.agent)&&original(b.controller)===original(controller),
   isAuthorized:(admission,b)=>live&&admission.session_id===b.sessionId&&admission.scope_identity===b.scopeStamp,
   isReadAuthorized:({call},b)=>live&&original(call.agent)===original(b.agent),
   reviewOriginal:()=>({policy:{record:false,withdrawn:false,subagent:false,temporary:false,project_only:false,quoted:false,chunked:false,sensitive:[]},
    provenance:{version:'v1',context:'',sources:[]},topic:null}),
   onFailure:code=>receipt.failures.push(code),onLoaded:value=>{loaded=value}})
  hosts.push(host)
  ctx.provide('memoryGuardHost',{...host,async openSession(options){const cap=await host.openSession(options);capabilities.set(options.agent.id,cap);return cap}})
  const plugin=ctx.plugin((await load('dsh_plugin')).default);await plugin.await()
  assert.equal(loaded?.plugin,'hindsight-memory-guard')
  assert.equal(original(loaded.controller),original(controller))
  const cap=capabilities.get(agent.id);assert.ok(cap)
  async function submit(target,requestId,body,invocation=owner){
   const request={sessionId:target.id,requestId,mode:'queue',content:text(body)}
   const row={phase:label,request:structuredClone(request),actualOwner:invocation===owner};receipt.actualOwnerPrompts.push(row)
   row.result=await invocation.sessionController.prompt(request,new AbortController().signal)
   assert.deepEqual(row.result,{accepted:true});await target.whenIdle();await ctx.sessions.flush(target.session)
  }
  const state=()=>cap.request('status',{diagnostic:'inspect'})
  const task=(operation,input={})=>cap.request('task',{operation,input})
  const descriptor={label,sessionId:agent.id,workerRoot};receipt.phases.push(descriptor)
  return{ctx,agent,owner,cap,host,plugin,submit,state,task,workerRoot,descriptor,capabilities,revoke:()=>{live=false}}
 }
 const first=await phase('initial')
 await first.submit(first.agent,'choose-task','继续')
 let current=await first.state();assert.equal(current.processStarts,0);assert.equal(current.projectionCalls.receive.length,1);assert.equal(current.projectionCalls.view,2)
 receipt.ambiguous=current
 await first.submit(first.agent,'select-task','继续 UI-4 任务')
 current=await first.state();assert.equal(current.processStarts,0);assert.equal(current.projectionCalls.receive.length,2);assert.equal(current.projectionCalls.view,4)
 await first.submit(first.agent,'continue-selected','继续')
 current=await first.state();assert.equal(current.processStarts,0);assert.equal(current.projectionCalls.receive.length,3);assert.equal(current.projectionCalls.view,6)
 receipt.beforeOrdinary=current
 for(const [id,body]of[['ordinary-version','driver 当前版本号是多少？'],['ordinary-explain','继续解释这个函数'],['ordinary-progress','查看当前更正进度']])
  await first.submit(first.agent,id,body)
 current=await first.state();assert.deepEqual(current.projectionCalls,receipt.beforeOrdinary.projectionCalls);receipt.afterOrdinary=current
 for(const input of receipt.inputs.filter(x=>x.requestId.startsWith('ordinary-'))){
  assert.equal(input.messages.some(m=>m.source?.kind==='plugin:memory-guard-task'&&m.source.form==='task-view'),false)
  for(const m of input.messages.filter(m=>m.source?.form==='retired-task-view'))assert.deepEqual(m.content,text('此前任务上下文已停用。'))
 }
 const sibling=await first.ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}})
 await first.submit(sibling.agent,'sibling-task','继续')
 const siblingCap=first.capabilities.get(sibling.agent.id);assert.ok(siblingCap);assert.equal(siblingCap.taskProjection,undefined)
 await assert.rejects(siblingCap.request('task',{operation:'view',input:{}}))
 const child=await first.ctx.agents.create({meta:{cwd,parentSession:first.agent.id},agentOptions:{provider:'fixture',model:'scripted'}})
 await first.submit(child.agent,'child-task','继续')
 assert.equal(first.capabilities.has(child.agent.id),false)
 assert.deepEqual((await first.state()).projectionCalls,current.projectionCalls)
 const nonowner=first.ctx.extend({invocation:{peer:{principal:{kind:'share-viewer'}}}})
 await first.submit(first.agent,'non-owner','继续',nonowner)
 assert.ok(receipt.userEvents.find(x=>x.message.source.rpcId==='non-owner').message.source.principal)
 assert.deepEqual((await first.state()).projectionCalls,current.projectionCalls)
 receipt.nonOwnerTaskProjectionExcluded=true;receipt.gatewayAuthorizationTested=false
 // Explicit fixture setup exercises existing approval. Projection has not
 // proposed, approved or executed an action.
 const proposal=await first.task('propose',{question:'trusted-fixture-card'})
 assert.equal(proposal.status,'pending')
 await first.task('approve',{id:'fixture-approval',peer_id:'synthetic-local-owner',session:first.agent.id,card_id:'trusted-fixture-card',
  task_id:'UI-4',action:'compute',version:proposal.version,revision:proposal.revision})
 await first.task('start')
 current=await first.state();assert.equal(current.processStarts,1)
 await first.submit(first.agent,'track-original','继续')
 assert.equal((await first.state()).processStarts,1)
 const fresh=await phase('fresh',{taskStore:join(first.workerRoot,'tasks.sqlite3'),observeRoot:first.workerRoot})
 assert.notEqual(fresh.agent.id,first.agent.id)
 await fresh.submit(fresh.agent,'new-session-task','继续 UI-4 任务')
 const freshState=await fresh.state();assert.equal(freshState.processStarts,0);assert.equal(freshState.otherTask.revision,1)
 assert.equal(freshState.projectionCalls.receive.length,1);assert.equal(freshState.projectionCalls.view,2);assert.ok(freshState.projectionCalls.probe>=3)
 receipt.fresh=freshState
 assert.match(receipt.outputs.find(x=>x.requestId==='new-session-task').text,/已在运行/)
 assert.equal((await first.state()).processStarts,1)
 await first.cap.request('status',{diagnostic:'release-child'})
 await first.task('continue')
 receipt.final=await first.state();assert.equal(receipt.final.operationReceipt.status,'succeeded');assert.equal(receipt.final.otherTask.revision,1)
 assert.equal(receipt.final.otherTask.progress,'待运行')
 const beforeUnload=JSON.parse(readFileSync(join(first.workerRoot,'projection-calls.json'),'utf8'))
 await fresh.plugin.dispose();await first.plugin.dispose()
 for(const active of [first,fresh]){
  assert.equal(active.host.status().sessions,0)
  assert.equal(active.agent.session.deriveMessages().some(m=>m.source?.kind==='plugin:memory-guard-task'&&m.source.form==='task-view'),false)
 }
 await first.submit(first.agent,'after-unload','继续')
 const afterUnload=JSON.parse(readFileSync(join(first.workerRoot,'projection-calls.json'),'utf8'))
 assert.deepEqual(afterUnload,beforeUnload)
 receipt.unload={beforeCalls:beforeUnload,afterCalls:afterUnload,activeTaskViews:0,postUnloadActualPrompt:true}
 assert.deepEqual(receipt.final.otherTask,receipt.ambiguous.otherTask)
 assert.deepEqual(receipt.fresh.otherTask,receipt.ambiguous.otherTask)
 receipt.providerTaskViews=[]
 for(const input of receipt.inputs){
  const events=receipt.userEvents.filter(x=>x.message.source.rpcId===input.requestId);assert.equal(events.length,1)
  const task=input.messages.filter(m=>m.source?.form==='task-view')
  if(['choose-task','select-task','continue-selected','track-original','new-session-task'].includes(input.requestId))assert.equal(task.length,1)
  else assert.equal(task.length,0)
  if(task.length)receipt.providerTaskViews.push({phase:input.phase,sessionId:events[0].sessionId,requestId:input.requestId,
   messageId:events[0].message.id,userText:events[0].message.content.map(p=>p.text).join(String.fromCharCode(10)),
   projection:JSON.parse(task[0].content[0].text.split(String.fromCharCode(10)).at(-1)),
   scriptedAnswer:receipt.outputs.find(x=>x.requestId===input.requestId).text})
 }
 assert.deepEqual(receipt.failures,['controller_owner_unverified'])
 receipt.expectedBoundaryReports=[...receipt.failures]
 receipt.actualSdk=true;receipt.actualProjectWorker=true;receipt.actualControllerOwnerAdmission=true
 receipt.actualProviderMessages=true;receipt.actualNewSessionOwnerPrompt=true;receipt.actualOwnedChild=true
 receipt.syntheticApprovalSetup=true;receipt.actualHumanConsentCollected=false;receipt.formalDesktopLoaded=false
 receipt.modelAccuracyEstablished=false;receipt.status='passed'
}catch(error){receipt.status='failed';receipt.error=String(error.stack??error);process.stderr.write(receipt.error+'\n');process.exitCode=1}
finally{
 for(const ctx of contexts.toReversed())try{await ctx.fiber.dispose()}catch(e){receipt.failures.push(String(e));process.exitCode=1}
 receipt.hostStates=[]
 for(const host of hosts.toReversed())try{await host.close();receipt.hostStates.push(host.status())}catch(e){receipt.failures.push(String(e));process.exitCode=1}
 if(receipt.status==='passed')try{assert.deepEqual(receipt.failures,['controller_owner_unverified'])}
 catch(error){receipt.status='failed';receipt.error=String(error.stack??error);process.exitCode=1}
 process.chdir(initialCwd);process.env=initialEnv;globalThis.fetch=oldFetch;Socket.prototype.connect=oldConnect
 writeFileSync(join(root,'receipt.json'),JSON.stringify(receipt,null,2))
 process.stdout.write(JSON.stringify({status:receipt.status,error:receipt.error,inputs:receipt.inputs.length})+'\n')
}
