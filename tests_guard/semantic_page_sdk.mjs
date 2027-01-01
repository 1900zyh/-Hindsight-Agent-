// Actual SDK pre-step injection, fixed synthetic provider, parent-owned reads.
import assert from 'node:assert/strict'
import {mkdirSync,readFileSync,writeFileSync} from 'node:fs'
import {Socket} from 'node:net'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'
import {createInterface} from 'node:readline'
import {bind} from '../memory_guard/bridge/host.mjs'
import {identity} from '../memory_guard/bridge/identity.mjs'
import {stageHostCopy} from '../memory_guard/bridge/stage.mjs'
const [root,sdk,upstream,project]=process.argv.slice(2)
const lines=createInterface({input:process.stdin}),pending=new Map()
let sequence=0,ctx
const receipt={synthetic:true,inputs:[],realModelCalls:0,networkAttempts:0,versions:{}}
const emit=value=>process.stdout.write(JSON.stringify(value)+'\n')
const text=value=>[{type:'text',text:value}]
function request(operation,scope,query){const id=++sequence;return new Promise((resolve,reject)=>{pending.set(id,{resolve,reject});emit({type:'read',id,operation,scope,query})})}
lines.on('line',line=>{const frame=JSON.parse(line),row=pending.get(frame.id);if(!row)return;pending.delete(frame.id);frame.error?row.reject(new Error(frame.error)):row.resolve(frame.result)})
try{
 const home=join(root,'home'),cwd=join(root,'checkout'),config=join(home,'config.json'),plugin=join(root,'plugin')
 mkdirSync(home);mkdirSync(cwd)
 process.chdir(cwd)
 process.env={HOME:home,USERPROFILE:home,APPDATA:home,LOCALAPPDATA:home,TEMP:root,TMP:root,TMPDIR:root,MEMORY_GUARD_HOME:home,HINDSIGHT_CONFIG:config,MEMORY_GUARD_ENABLED:'1'}
 globalThis.fetch=Socket.prototype.connect=()=>{receipt.networkAttempts++;throw new Error('fixture network prohibited')}
 writeFileSync(config,JSON.stringify({autoInject:'recall',mapPathToBank:{[cwd]:project},harnesses:{dsh:{memoryGuardIdentities:{[project]:identity('dsh',project,cwd)}}}}))
 stageHostCopy(upstream,plugin)
 bind((scope,operation,query)=>request(operation,scope,query))
 const names=['cordis','dsh-llm','dsh-session-data-persisted','dsh-session-store','dsh-session-projection','dsh-agent','dsh-system-prompt','dsh-tools','dsh-tool-registry-native','dsh-agent-loop'],modules={}
 for(const name of names){modules[name]=await import(pathToFileURL(join(sdk,name,'lib/index.js')).href);receipt.versions[name]=JSON.parse(readFileSync(join(sdk,name,'package.json'),'utf8')).version}
 ctx=new modules.cordis.Context()
 ctx.provide('llm',{async prepareCall(config){return {config,adapterDefaults:{},async *stream({messages}){
  receipt.inputs.push(structuredClone(messages));yield {type:'block-start',index:0,blockType:'text'};yield {type:'text-delta',index:0,text:'scripted'};yield {type:'block-end',index:0,block:text('scripted')[0]};yield {type:'finish',reason:{kind:'stop'}}
 }}}})
 for(const name of names.filter(n=>!['cordis','dsh-llm'].includes(n))){const mod=modules[name];await ctx.plugin(mod.default??mod,name==='dsh-tool-registry-native'?{allow:[]}:{}).await()}
 const {apply}=await import(pathToFileURL(join(plugin,'dist/dsh.js')).href);await ctx.plugin({name:'hindsight',apply}).await()
 const {agent}=await ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}})
 for(const id of ['semantic-first','semantic-second']){agent.followup(modules['dsh-llm'].createUserMessage({source:{kind:'user',rpcId:id},content:text('页面摘要')}));await agent.whenIdle()}
 assert.equal(receipt.inputs.length,2)
 receipt.summaryInputs=receipt.inputs.map((messages,index)=>{
  const recalls=messages.filter(m=>m.source?.kind==='plugin:hindsight'&&m.source.form==='recall');assert.equal(recalls.length,1)
  const current=messages.findLast(m=>m.source?.kind==='user');assert.equal(current.source.rpcId,index?'semantic-second':'semantic-first')
  const data=JSON.parse(recalls[0].content[0].text);assert.match(data.语义页面,/alpha已部署于预发布环境/);assert.equal(data.允许执行,false)
  return {requestId:current.source.rpcId,summary:data.语义页面}
 });assert.equal(receipt.networkAttempts,0);receipt.status='passed'
}catch(error){receipt.status='failed';receipt.error=String(error?.stack??error);process.exitCode=1}
finally{if(ctx)await ctx.fiber.dispose();lines.close();process.stdin.pause();emit({type:'done',receipt})}
