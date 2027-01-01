// Fixed synthetic interpretation around real SDK messages and product tools.
import assert from 'node:assert/strict'
import {mkdirSync,readFileSync,writeFileSync} from 'node:fs'
import {Socket} from 'node:net'
import {join} from 'node:path'
import {pathToFileURL} from 'node:url'
import {createInterface} from 'node:readline'
import {registerTaskExecutionTools} from '../memory_guard/bridge/task_execution_tools.mjs'
import {identity} from '../memory_guard/bridge/identity.mjs'
const [root,sdk]=process.argv.slice(2)
const lines=createInterface({input:process.stdin}),pending=new Map()
let serial=0,ctx,agent,taskTools
const emit=v=>process.stdout.write(JSON.stringify(v)+'\n')
function request(operation,payload={}){const id=++serial;return new Promise((resolve,reject)=>{pending.set(id,{resolve,reject});emit({type:'request',id,operation,payload})})}
lines.on('line',line=>{const r=JSON.parse(line),p=pending.get(r.id);if(!p)return;pending.delete(r.id);r.error?p.reject(Error(r.error)):p.resolve(r.result)})
const text=v=>[{type:'text',text:v}]
const receipt={synthetic:true,realModelCalls:0,networkAttempts:0,inputs:[],ingress:[],toolResults:[],publicUsers:[],interpretation:'fixed host routing, no model authorization',publicAssistant:[]}
const scripts=[['ambiguous','继续'],['selected','继续 UI-4 任务'],['confirm','确认'],['running','继续'],['unknown','继续'],['finished','继续']]
try{
 const cwd=join(root,'checkout');mkdirSync(cwd)
 globalThis.fetch=Socket.prototype.connect=()=>{receipt.networkAttempts++;throw Error('network prohibited')}
 const names=['cordis','dsh-llm','dsh-session-data-persisted','dsh-session-store','dsh-session-projection','dsh-agent','dsh-system-prompt','dsh-tools','dsh-tool-registry-native','dsh-agent-loop']
 const mods={}
 for(const name of names)mods[name]=await import(pathToFileURL(join(sdk,name,'lib/index.js')).href)
 ctx=new mods.cordis.Context();receipt.versions=Object.fromEntries(names.map(name=>[name,JSON.parse(readFileSync(join(sdk,name,'package.json'),'utf8')).version]))
 const steps=new Map()
 ctx.provide('llm',{async prepareCall(config){return{config,adapterDefaults:{},async *stream({messages}){
  receipt.inputs.push(structuredClone(messages))
  const user=messages.findLast(m=>m.source?.kind==='user'),rid=user.source.rpcId
  const count=(steps.get(rid)??0)+1;steps.set(rid,count)
  if(['confirm','running','unknown','finished'].includes(rid)&&count===1){
   const name=rid==='confirm'?'task_run':'task_continue',id='tool-'+rid,block={type:'tool-call',name,id,arguments:'{}'}
   yield{type:'block-start',index:0,blockType:'tool-call'};yield{type:'tool-call-delta',index:0,id,name,argumentsDelta:'{}'}
   yield{type:'block-end',index:0,block};yield{type:'finish',reason:{kind:'tool-calls'}}
  }else{const answer=rid==='ambiguous'?'请选择 UI-4 界面校验 或 API-8 接口校验。':rid==='selected'?'当前方案 '+JSON.stringify(receipt.proposal)+'。请确认。':'scripted';yield{type:'block-start',index:0,blockType:'text'};yield{type:'text-delta',index:0,text:answer};yield{type:'block-end',index:0,block:text(answer)[0]};yield{type:'finish',reason:{kind:'stop'}}}
 }}}})
 for(const name of names.filter(n=>!['cordis','dsh-llm'].includes(n))){const m=mods[name];await ctx.plugin(m.default??m,name==='dsh-tool-registry-native'?{allow:['task_run','task_continue']}:{}).await()}
 const opened=await ctx.agents.create({meta:{cwd},agentOptions:{provider:'fixture',model:'scripted'}});agent=opened.agent
 const original=v=>v?.[Symbol.for('cordis.original')]??v
 taskTools=registerTaskExecutionTools({ctx,agent,project:'selection-fixture',cwd,scopeStamp:identity('dsh','selection-fixture',cwd),identity,
  isAuthorized:({call})=>original(ctx.agents.get(agent.id))===original(agent)&&original(call.agent)===original(agent),
  async request(operation,{signal,recheck}){assert.equal(recheck(),true);signal.throwIfAborted();const r=await request('execute',{operation});assert.equal(recheck(),true);receipt.toolResults.push({operation,result:r});return r}})
 const consumed=new Set()
 ctx.on('agent/pre-step',async(step,next)=>{
  const decision=await next();if(decision.kind!=='enter')return decision
  const user=decision.messages.findLast(m=>m.source?.kind==='user')
  if(user&&!consumed.has(user.id)){
   consumed.add(user.id)
   const payload={session:agent.id,turn:user.source.rpcId,source:user.id,text:user.content.map(p=>p.text??'').join('\n'),reply_to:user.source.rpcId==='confirm'?receipt.questionMessageId:''}
   const result=await request('ingress',payload);receipt.ingress.push({payload,result})
   if(user.source.rpcId==='selected'){
    const proposal=await request('proposal',{question:'question-selected'});assert.equal(proposal.status,'pending');receipt.proposal=proposal
   }
  }
  const view=await request('view')
  return {...decision,messages:[...decision.messages,{id:'selection-view-'+receipt.inputs.length+'-'+step.turn+'-'+step.step,role:'user',source:{kind:'plugin:task-selection',form:'checkpoint'},content:text(JSON.stringify(view))}]}
 },{prepend:true})
 ctx.on('session/event',(session,event)=>{if(event.type==='assistant/message'){const m=event.data.message;receipt.publicAssistant.push({id:m.id,content:m.content});if(m.content?.some(p=>p.text?.startsWith('当前方案 ')))receipt.questionMessageId=m.id}if(event.type==='user/message'&&event.data.source.kind==='user')receipt.publicUsers.push({sessionId:session.id,id:event.data.id,rpcId:event.data.source.rpcId,text:event.data.content.map(p=>p.text??'').join('\n')})})
 for(const [rid,body] of scripts){
  if(rid==='unknown')await request('test-state',{status:'lost'})
  if(rid==='finished')await request('test-state',{status:'passed'})
  agent.followup(mods['dsh-llm'].createUserMessage({source:{kind:'user',rpcId:rid},content:text(body)}));await agent.whenIdle();if(rid==='selected'){assert.ok(receipt.questionMessageId);const bound=await request('bind-question',{old:'question-selected',actual:receipt.questionMessageId});assert.equal(bound.status,'bound')}
 }
 assert.equal(receipt.ingress.length,6);assert.equal(receipt.publicUsers.length,6);assert.equal(receipt.inputs.length,10)
 assert.deepEqual(receipt.ingress.map(r=>r.result.status),['choose','ready','approved','track','verify','read_result'])
 const views=receipt.inputs.map(messages=>JSON.parse(messages.findLast(m=>m.source?.kind==='plugin:task-selection').content[0].text));receipt.views=views
 assert.equal(views[0].status,'choose');assert.equal(views[0].view['检查点'].length,2)
 assert.equal(views[1].task_id,'UI-4')
 assert.deepEqual(receipt.toolResults.map(r=>r.operation),['start','continue','continue','continue'])
 assert.equal(receipt.toolResults[1].result.status,'track');assert.equal(receipt.toolResults[2].result.status,'verify');assert.equal(receipt.toolResults[3].result.status,'read_result')
 for(const [rid,body] of scripts){const ingress=receipt.ingress.find(r=>r.payload.turn===rid);const ev=receipt.publicUsers.find(r=>r.rpcId===rid);assert.equal(ingress.payload.source,ev.id);assert.equal(ingress.payload.session,ev.sessionId);assert.equal(ingress.payload.text,body)}
 receipt.final=await request('inspect');assert.equal(receipt.final.processStarts,1);assert.equal(receipt.final.otherTask.progress,'待运行')
 assert.equal(receipt.final.selectedTask.phase,'复核');assert.equal(receipt.final.selectedTask.next_step,'读取报告')
 assert.equal(receipt.ingress[2].payload.reply_to,receipt.questionMessageId);assert.ok(receipt.publicAssistant.some(m=>m.id===receipt.questionMessageId&&m.content.some(p=>p.text?.includes('UI-4')&&p.text?.includes('compute'))));receipt.actualSdkTools=true;receipt.currentOwnerIngressAttested=true;receipt.realSemanticInterpreter=false;receipt.formalDesktopLoaded=false;receipt.status='passed'
}catch(e){receipt.status='failed';receipt.error=String(e?.stack??e);process.exitCode=1}
finally{if(taskTools){taskTools.close();await taskTools.whenIdle()}if(ctx)await ctx.fiber.dispose();lines.close();process.stdin.pause();emit({type:'done',receipt})}
