// Actual SDK owner reads around an explicitly requested private maintenance step.
import assert from 'node:assert/strict'
import { mkdirSync, readFileSync, writeFileSync, existsSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { Socket } from 'node:net'

const [root,upstream,sdk,repo,bank,configFile]=process.argv.slice(2)
const options=JSON.parse(readFileSync(configFile,'utf8'))
const receipt={status:'running',actualSdk:true,providers:'scripted',realModelCalls:0,networkAttempts:0,
 inputs:[],outputs:[],userEvents:[],ownerPrompts:[],permissionQueries:[],failures:[],versions:{}}
const original=value=>value?.[Symbol.for('cordis.original')]??value
const text=value=>[{type:'text',text:value}]
const initialEnv=process.env,initialCwd=process.cwd(),oldFetch=globalThis.fetch,oldConnect=Socket.prototype.connect
const cwd=join(root,'checkout'),home=join(root,'home'),normalRoot=join(root,'normal-worker'),maintenanceRoot=join(root,'maintenance-worker')
let ctx,host,guard,cap,agent,maintenanceGranted=false,currentHost=true,maintenanceCall
const retainedRequests=new Set()
try{
 for(const directory of [cwd,home,normalRoot,maintenanceRoot])mkdirSync(directory,{recursive:true})
 const config=join(home,'synthetic.json')
 process.chdir(root)
 process.env={SYSTEMROOT:initialEnv.SYSTEMROOT,WINDIR:initialEnv.WINDIR,PATH:initialEnv.PATH,
  HOME:home,USERPROFILE:home,APPDATA:home,LOCALAPPDATA:home,TEMP:root,TMP:root,TMPDIR:root,
  HINDSIGHT_CONFIG:config,MEMORY_GUARD_HOME:home,MEMORY_GUARD_ENABLED:'1'}
 globalThis.fetch=Socket.prototype.connect=()=>{receipt.networkAttempts++;throw Error('Fixture network prohibited')}
 const load=name=>import(pathToFileURL(join(repo,'memory_guard/bridge',name+'.mjs')).href)
 const {identity}=await load('identity'),stamp=identity('dsh',bank,cwd)
 const {stageHostCopy}=await load('stage'),{stageDshController}=await load('dsh_controller_stage')
 const {createDshProjectHost}=await load('dsh_project_host')
 writeFileSync(config,JSON.stringify({autoInject:'recall',sessionContext:[],mapPathToBank:{[cwd]:bank},harnesses:{dsh:{memoryGuardIdentities:{[bank]:stamp}}}}))
 stageHostCopy(upstream,join(root,'plugin'))
 const {apply}=await import(pathToFileURL(join(root,'plugin/dist/dsh.js')).href)
 const services=['dsh-session-persistence-jsonl','dsh-session-data-persisted','dsh-session-store','dsh-session-projection',
  'dsh-session-query','dsh-agent','dsh-system-prompt','dsh-tools','dsh-tool-registry-native','dsh-agent-loop']
 const modules={}
 for(const name of ['cordis',...services]){
  modules[name]=await import(pathToFileURL(join(sdk,name,'lib/index.js')).href)
  receipt.versions[name]=JSON.parse(readFileSync(join(sdk,name,'package.json'),'utf8')).version
 }
 ctx=new modules.cordis.Context()
 ctx.provide('llm',{async prepareCall(selection){return{config:selection,adapterDefaults:{},async *stream({messages}){
  const user=messages.findLast(m=>m.source?.kind==='user');assert.ok(user)
  const current=messages.filter(m=>m.source?.kind==='plugin:hindsight'&&m.source.form==='recall')
  const content=current.map(m=>m.content.map(p=>p.text??'').join('\n')).join('\n')
  receipt.inputs.push({requestId:user.source.rpcId,messages:structuredClone(messages),currentContext:content})
  const output=content||'当前证据待核验。'
  receipt.outputs.push({requestId:user.source.rpcId,text:output})
  yield{type:'block-start',index:0,blockType:'text'}
  yield{type:'text-delta',index:0,text:output}
  yield{type:'block-end',index:0,block:text(output)[0]}
  yield{type:'finish',reason:{kind:'stop'}}
 }}}})
 for(const name of services)await ctx.plugin(modules[name].default??modules[name],
  name==='dsh-session-persistence-jsonl'?{root:join(root,'sessions'),compression:'none'}:name==='dsh-tool-registry-native'?{allow:[]}:{}).await()
 ctx.provide('attachments',{imageLimits:{},admitPromptContent:async content=>content})
 ctx.provide('fileUploads',{registerAgentResolver(){return()=>{}},retirePrompt(){},bindPrompt(){return{commit(){},[Symbol.dispose](){}}}})
 ctx.provide('agentDefaultModel',{currentSelection:()=>({provider:'fixture',model:'scripted'})})
 ctx.provide('remoteAccess',{allows:()=>true})
 ctx.provide('typert',{resources:{register(){}},lookups:{configure(){}},contexts:{configureHost(){}}})
 ctx.provide('typertGateway',{});ctx.provide('workspaceRegistry',{archivedSessionIds:[]})
 ctx.on('agent/error',({error})=>receipt.failures.push(String(error?.stack??error)))
 ctx.on('session/event',(session,event)=>{if(event.type==='user/message'&&event.data.source?.kind==='user')receipt.userEvents.push({sessionId:session.id,message:structuredClone(event.data)})})
 const staged=stageDshController(join(sdk,'dsh-api-session-controller'),join(root,'controller.mjs'))
 receipt.controllerSourceSha256=staged.sourceSha256
 const {SessionController}=await import(pathToFileURL(staged.output).href)
 await ctx.plugin(SessionController,{}).await()
 const controller=ctx.sessionController,owner=ctx.extend({invocation:{peer:{principal:{kind:'owner'}}}})
 agent=(await ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}})).agent
 const environment=directory=>{
  const env={}
  for(const key of ['SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','MEMORY_GUARD_TEST_SOCKETPAIR','MEMORY_GUARD_TEST_SOCKETPAIR_HELPER'])if(initialEnv[key])env[key]=initialEnv[key]
  for(const key of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'])env[key]=directory
  return env
 }
 const common={repository:repo,gateway_home:home,settings_file:options.settings_file,ledger_home:options.ledger_home,
  manifest_file:options.manifest_file,progress_event:options.progress_event,page_id:options.page_id}
 const worker=(directory,bootstrap)=>({pythonExecutable:options.python,workerFile:join(repo,'tests_guard/dsh_maintenance_entry.py'),
  bootstrap:join(repo,'tests_guard',bootstrap),cwd:directory,env:environment(directory),timeoutMs:30000,options:{...common,root:directory}})
 host=createDshProjectHost({readPlugin:{name:'hindsight',apply},identity,projects:[{project:bank,bank,cwd,scopeStamp:stamp,
  worker:worker(normalRoot,'dsh_maintenance_read_bootstrap.py'),maintenance:{session:agent.id,worker:worker(maintenanceRoot,'dsh_maintenance_bootstrap.py')}}],
  isPrimary:a=>currentHost&&a.session.header.cwd===cwd&&!a.session.header.parentSession,
  isCurrent:b=>currentHost&&original(ctx.agents.get(b.sessionId))===original(b.agent)&&original(b.controller)===original(controller),
  isAuthorized:(admission,b)=>currentHost&&admission.session_id===b.sessionId&&retainedRequests.has(admission.request_id),isReadAuthorized:({call},b)=>currentHost&&original(call.agent)===original(b.agent),
  isMaintenanceAuthorized:(execution,binding)=>{
   const allowed=currentHost&&maintenanceGranted&&execution.call===maintenanceCall&&original(execution.agent)===original(agent)&&
    original(binding.agent)===original(agent)&&original(binding.controller)===original(controller)
   receipt.permissionQueries.push({allowed,sessionId:binding.sessionId,actualAgent:original(execution.call.agent)===original(agent)})
   return allowed
  },
  reviewOriginal:request=>{
   const record=['ordinary-original-before-maintenance','ordinary-original-after-loop'].includes(request.requestId)
   if(record)retainedRequests.add(request.requestId)
   return{policy:{record,withdrawn:false,subagent:false,temporary:false,project_only:false,quoted:false,chunked:false,sensitive:[]},provenance:{version:'v1',context:'',sources:[]},topic:null}
  },
  onFailure:code=>receipt.failures.push(code)})
 ctx.provide('memoryGuardHost',{...host,async openSession(value){const result=await host.openSession(value);if(value.agent.id===agent.id)cap=result;return result}})
 guard=ctx.plugin((await load('dsh_plugin')).default);await guard.await()
 assert.ok(cap);assert.equal(typeof cap.maintenanceStep,'function')
 assert.equal(host.status().maintenanceWorkers[0].state,'new');assert.equal(host.status().maintenanceWorkers[0].pid,null)
 receipt.before=host.status()
 async function prompt(requestId,body){
  const request={sessionId:agent.id,requestId,mode:'queue',content:text(body)}
  receipt.ownerPrompts.push(structuredClone(request))
  assert.deepEqual(await owner.sessionController.prompt(request,new AbortController().signal),{accepted:true})
  await agent.whenIdle();assert.equal(await ctx.sessions.flush(agent.session),true)
 }
 await prompt('before-maintenance','查看当前更正进度')
 async function waitForOriginals(count){
  const storedPath=join(normalRoot,'original-storage-trace.json'),deadline=Date.now()+10000
  while(!existsSync(storedPath)||JSON.parse(readFileSync(storedPath,'utf8')).filter(row=>row.operation==='observe'&&row.stored===true).length<count){
   if(Date.now()>deadline)throw Error('Ordinary original not stored')
   await new Promise(resolve=>setTimeout(resolve,10))
  }
  return JSON.parse(readFileSync(storedPath,'utf8'))
 }
 await prompt('ordinary-original-before-maintenance','driver / version = 6')
 receipt.originalStorageBefore=await waitForOriginals(1)
 assert.equal(host.status().maintenanceWorkers[0].pid,null)
 await assert.rejects(cap.request('maintenance',{operation:'step',input:{}}))
 maintenanceCall=Object.freeze({agent})
 const stepArgs={call:maintenanceCall,signal:new AbortController().signal}
 await assert.rejects(cap.maintenanceStep(stepArgs))
 assert.equal(host.status().maintenanceWorkers[0].pid,null)
 maintenanceGranted=true
 receipt.step=await agent.runMaintenance(()=>cap.maintenanceStep(stepArgs))
 assert.equal(receipt.step.status,'verified')
 receipt.after=host.status()
 assert.notEqual(receipt.after.workers[0].pid,receipt.after.maintenanceWorkers[0].pid)
 await prompt('after-maintenance','查看当前更正进度')
 await prompt('driver-after-maintenance','driver 当前版本号是多少？')
 const progressOf=requestId=>{
  const input=receipt.inputs.find(row=>row.requestId===requestId);assert.ok(input)
  const begin=input.currentContext.indexOf('{'),end=input.currentContext.lastIndexOf('}')
  assert.ok(begin>=0&&end>begin)
  return JSON.parse(input.currentContext.slice(begin,end+1))
 }
 receipt.progressBefore=progressOf('before-maintenance')
 receipt.progressAfter=progressOf('after-maintenance')
 for(const progress of [receipt.progressBefore,receipt.progressAfter]){
  assert.equal(progress.更正已保存,true);assert.equal(progress.旧结论已停用,true)
  assert.equal(progress.关联页面,1);assert.equal(progress.允许执行,false)
 }
 assert.equal(receipt.progressBefore.当前核验通过,0)
 assert.equal(receipt.progressAfter.当前核验通过,1)
 assert.equal(receipt.progressAfter.规范页面实时通过,1)
 assert.deepEqual(receipt.progressAfter.原因,[])
 assert.match(receipt.inputs.find(row=>row.requestId==='driver-after-maintenance').currentContext,/7/)
 maintenanceGranted=false
 await assert.rejects(cap.maintenanceStep(stepArgs))
 maintenanceGranted=true
 const scheduler=await agent.runMaintenance(()=>cap.startMaintenance(stepArgs))
 const deadline=Date.now()+10000
 while(scheduler.status().steps<2){
  if(Date.now()>deadline)throw Error('Actual maintenance scheduler did not complete two idle requests')
  await new Promise(resolve=>setTimeout(resolve,10))
 }
 receipt.schedulerBeforeClose=scheduler.status();assert.equal(receipt.schedulerBeforeClose.lastStatus,'idle')
 await scheduler.close();receipt.schedulerClosed=scheduler.status()
 assert.equal(receipt.schedulerClosed.running,false);assert.equal(receipt.schedulerClosed.closed,true)
 await prompt('driver-after-loop','driver 当前版本号是多少？')
 assert.match(receipt.inputs.find(row=>row.requestId==='driver-after-loop').currentContext,/7/)
 await prompt('ordinary-original-after-loop','driver / version = 6')
 receipt.originalStorageTrace=await waitForOriginals(2)
 assert.equal(receipt.inputs.length,6)
 for(const input of receipt.inputs){
  const users=receipt.userEvents.filter(event=>event.message.source.rpcId===input.requestId)
  assert.equal(users.length,1);assert.equal(users[0].sessionId,agent.id)
  assert.equal(users[0].message.source.principal,undefined)
 }
 receipt.scope='fixed reviewed canonical manifest, explicit trusted host step, actual SDK owner reads'
 receipt.ordinaryOriginalRetainRetested=true
 receipt.actualHumanConsentCollected=false;receipt.formalDesktopLoaded=false;receipt.independentBlindAcceptance=false
 receipt.status='passed'
}catch(error){receipt.status='failed';receipt.error=String(error.stack??error);process.stderr.write(receipt.error+'\n');process.exitCode=1}
finally{
 if(guard)try{await guard.dispose()}catch(error){receipt.failures.push(String(error));process.exitCode=1}
 if(ctx)try{await ctx.fiber.dispose()}catch(error){receipt.failures.push(String(error));process.exitCode=1}
 if(host)try{await host.close();receipt.closed=host.status()}catch(error){receipt.failures.push(String(error));process.exitCode=1}
 if(receipt.failures.length){receipt.status='failed';process.exitCode=1}
 process.chdir(initialCwd);process.env=initialEnv;globalThis.fetch=oldFetch;Socket.prototype.connect=oldConnect
 writeFileSync(join(root,'receipt.json'),JSON.stringify(receipt,null,2))
 process.stdout.write(JSON.stringify({status:receipt.status,error:receipt.error,inputs:receipt.inputs.length,failures:receipt.failures})+'\n')
}
