// Synthetic provider, real native SDK tool execution, real Python task host.
import assert from 'node:assert/strict'
import {mkdirSync,readFileSync,writeFileSync} from 'node:fs'
import {Socket} from 'node:net'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'
import {createInterface} from 'node:readline'
import {bind} from '../memory_guard/bridge/host.mjs'
import {identity} from '../memory_guard/bridge/identity.mjs'
import {stageHostCopy} from '../memory_guard/bridge/stage.mjs'
import {registerTaskExecutionTools} from '../memory_guard/bridge/task_execution_tools.mjs'
const [root,sdk,upstream,scenario='success']=process.argv.slice(2)
const lines=createInterface({input:process.stdin}),pending=new Map()
let serial=0,ctx
const receipt={synthetic:true,realModelCalls:0,networkAttempts:0,inputs:[],tools:[],versions:{}}
const emit=value=>process.stdout.write(JSON.stringify(value)+'\n')
function request(operation,payload={}){
 const id=++serial
 return new Promise((resolve,reject)=>{pending.set(id,{resolve,reject});emit({type:'request',id,operation,payload})})
}
lines.on('line',line=>{const row=JSON.parse(line),wait=pending.get(row.id);if(!wait)return;pending.delete(row.id);row.error?wait.reject(new Error(row.error)):wait.resolve(row.result)})
const text=value=>[{type:'text',text:value}]
try{
 const cwd=join(root,'checkout'),home=join(root,'home'),plugin=join(root,'plugin'),config=join(root,'home','config.json')
 mkdirSync(cwd);mkdirSync(home)
 process.chdir(cwd)
 process.env={HOME:home,USERPROFILE:home,APPDATA:home,LOCALAPPDATA:home,TEMP:root,TMP:root,TMPDIR:root,
  MEMORY_GUARD_HOME:home,HINDSIGHT_CONFIG:config,MEMORY_GUARD_ENABLED:'1'}
 globalThis.fetch=Socket.prototype.connect=()=>{receipt.networkAttempts++;throw new Error('network prohibited')}
 stageHostCopy(upstream,plugin)
 writeFileSync(config,JSON.stringify({autoInject:'recall',mapPathToBank:{[cwd]:'synthetic-task'},
  harnesses:{dsh:{memoryGuardIdentities:{'synthetic-task':identity('dsh','synthetic-task',cwd)}}}}))
 bind((scope,operation,query)=>request('read',{scope,operation,query}))
 const names=['cordis','dsh-llm','dsh-session-data-persisted','dsh-session-store','dsh-session-projection',
  'dsh-agent','dsh-system-prompt','dsh-tools','dsh-tool-registry-native','dsh-agent-loop']
 const modules={}
 for(const name of names){receipt.versions[name]=JSON.parse(readFileSync(join(sdk,name,'package.json'),'utf8')).version;modules[name]=await import(pathToFileURL(join(sdk,name,'lib/index.js')).href)}
 ctx=new modules.cordis.Context()
 ctx.provide('llm',{async prepareCall(config){return {config,adapterDefaults:{},async *stream({messages}){
  receipt.inputs.push(structuredClone(messages));const call=receipt.inputs.length
  if(call===1||call===3){const name=call===1?'task_run':'task_continue',id='tool-'+call
   const block={type:'tool-call',name,id,arguments:'{}'}
   yield {type:'block-start',index:0,blockType:'tool-call'}
   yield {type:'tool-call-delta',index:0,id,name,argumentsDelta:'{}'}
   yield {type:'block-end',index:0,block};yield {type:'finish',reason:{kind:'tool-calls'}}
  }else{yield {type:'block-start',index:0,blockType:'text'};yield {type:'text-delta',index:0,text:'scripted'}
   yield {type:'block-end',index:0,block:text('scripted')[0]};yield {type:'finish',reason:{kind:'stop'}}}
 }}}})
 for(const name of names.filter(name=>!['cordis','dsh-llm'].includes(name))){const mod=modules[name];await ctx.plugin(mod.default??mod,name==='dsh-tool-registry-native'?{allow:['task_run','task_continue']}:{}).await()}
 const {apply}=await import(pathToFileURL(join(plugin,'dist/dsh.js')).href)
 await ctx.plugin({name:'hindsight',apply}).await()
 const {agent}=await ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}})
 const original=value=>value?.[Symbol.for('cordis.original')]??value
 const taskTools=registerTaskExecutionTools({ctx,agent,project:'synthetic-task',cwd,
  scopeStamp:identity('dsh','synthetic-task',cwd),identity,
  isAuthorized:({call})=>original(ctx.agents.get(agent.id))===original(agent)&&original(call.agent)===original(agent),
  async request(operation,{call:execution,signal,recheck}){
   assert.equal(recheck(),true);signal.throwIfAborted()
   const name=operation==='start'?'task_run':'task_continue'
   receipt.toolExecutionBindings??=[];receipt.toolExecutionBindings.push({tool:name,sessionId:execution.agent.id,turn:execution.turn,step:execution.step})
   receipt.tools.push(name)
   if(operation==='start')await request('start')
   assert.equal(recheck(),true)
   const result=await request('continue')
   assert.equal(recheck(),true);signal.throwIfAborted()
   assert.equal(result.status,'read_result')
   return result
  },formatResult:()=> 'owned computation observed'})
 const query='继续任务verify，当前进度是什么？只返回进度'
 for(const rpcId of ['start-task','continue-task']){agent.followup(modules['dsh-llm'].createUserMessage({source:{kind:'user',rpcId},content:text(query)}));await agent.whenIdle()}
 assert.equal(receipt.inputs.length,4)
 assert.deepEqual(receipt.tools,['task_run','task_continue'])
 const userIds=[]
 for(const [index,messages] of receipt.inputs.entries()){
  const users=messages.filter(row=>row.source?.kind==='user')
  assert.equal(users.length,index<2?1:2)
  userIds.push(users.map(row=>row.id))
  const replies=messages.filter(row=>row.role==='tool')
  assert.deepEqual(replies.map(row=>[row.toolCallId,row.isError,row.content]),
   (index===0?[]:index<3?['tool-1']:['tool-1','tool-3']).map(id=>[id,false,text('owned computation observed')]))
  for(const retired of messages.filter(row=>row.source?.form==='retired-recall'))assert.deepEqual(retired.content,text('此前召回上下文已停用。'))
 }
 assert.deepEqual(userIds[0],userIds[1]);assert.deepEqual(userIds[2],userIds[3])
 assert.equal(userIds[0][0],userIds[2][0]);assert.notEqual(userIds[0][0],userIds[2][1])
 receipt.checkpoints=receipt.inputs.map(messages=>{const recall=messages.filter(row=>row.source?.kind==='plugin:hindsight'&&row.source.form==='recall');assert.equal(recall.length,1);return JSON.parse(recall[0].content[0].text)})
 assert.equal(receipt.checkpoints[0]['检查点'][0].progress,'待执行')
 for(const checkpoint of receipt.checkpoints.slice(1)){
  assert.equal(checkpoint['检查点'][0].progress,scenario==='failure'?'计算失败':'计算通过')
  assert.equal(checkpoint['检查点'][0].phase,scenario==='failure'?'执行校验':'复核结果')
  assert.equal(checkpoint['检查点'][0].next_step,scenario==='failure'?'核对失败报告':'读取计算报告')
  assert.equal(checkpoint['允许执行'],false)
 }
 assert.equal(receipt.networkAttempts,0)
 receipt.productTaskTools=true
 taskTools.close();await taskTools.whenIdle()
 receipt.taskToolsClosed=taskTools.status()
 receipt.status='passed'
}catch(error){receipt.status='failed';receipt.error=String(error?.stack??error);process.exitCode=1}
finally{if(ctx)await ctx.fiber.dispose();lines.close();process.stdin.pause();emit({type:'done',receipt})}
