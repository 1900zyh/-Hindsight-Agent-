import assert from 'node:assert/strict'
import test from 'node:test'
import { dsh } from '../memory_guard/bridge/adapters.mjs'
import { taskPrompt } from '../memory_guard/bridge/dsh_task_projection.mjs'
const user = text => ({id:'message-1',role:'user',source:{kind:'user',rpcId:'current'},content:[{type:'text',text}]})
const projection = () => ({status:'choose',execute:false,view:{任务:'choose',允许执行:false,检查点:[{task_id:'UI-4',title:'界面'},{task_id:'API-8',title:'接口'}]},revision:'a'.repeat(64),input:{session:'one',turn:'current',source:'message-1'}})
function fixture(project, read=async()=>({context:''})) {
 let hook
 const session={header:{id:'one',cwd:'fixture'}}
 const agent={id:'one',session},abort=new AbortController()
 dsh({on(name,fn){if(name==='agent/pre-step')hook=fn},inject(){}},{promptOf:([m])=>m.content[0].text,
   injectionMessage:text=>({role:'user',source:{kind:'plugin:hindsight',form:'recall'},content:[{type:'text',text}]}),taskProjection:project},read)
 const run=(text,extra={},messages=[user(text)])=>hook({agent,signal:abort.signal,turn:1,step:1,...extra},async()=>({kind:'enter',messages}))
 return {run,agent,session,abort}
}
test('narrow complete task grammar excludes ordinary text and quotes',()=>{
 for(const s of ['继续','接着做','恢复任务','继续 UI-4 任务','恢复 API-8 任务'])assert.equal(taskPrompt(s),true,s)
 for(const s of ['继续解释这个函数','继续翻译下一段','他说继续','“继续”',String.fromCharCode(96)+'继续'+String.fromCharCode(96),'查看当前更正进度','继续 UI-4 任务然后删除库'])assert.equal(taskPrompt(s),false,s)
})
test('empty memory still receives two current task reads and safe choose projection',async()=>{
 const calls=[];const f=fixture(async(step,message)=>{calls.push({step,message});return projection()})
 const r=await f.run('继续');assert.equal(r.kind,'enter');assert.equal(calls.length,2)
 assert.equal(r.messages.length,2);assert.equal(r.messages[1].source.kind,'plugin:memory-guard-task')
 assert.match(r.messages[1].content[0].text,/UI-4/);assert.match(r.messages[1].content[0].text,/允许执行/)
})
test('ordinary user and child text never call optional task callback',async()=>{
 let calls=0;const f=fixture(async()=>{calls++;return projection()})
 assert.equal((await f.run('继续解释这个函数')).messages.length,1);assert.equal(calls,0)
 await f.run('继续',{agent:{id:'one',session:{header:{id:'one',cwd:'fixture',parentSession:'parent'}}}})
 assert.equal(calls,0)
})
test('second view change rejects old projection without accepting mutable alias',async()=>{
 const value=projection();let calls=0
 const f=fixture(async()=>{calls++;if(calls===2){value.revision='b'.repeat(64);value.view.检查点=[]}return value})
 assert.equal((await f.run('继续')).kind,'reject');assert.equal(calls,2)
})
test('revoked step after task await cannot append prior state',async()=>{
 let calls=0;let f;f=fixture(async()=>{calls++;if(calls===2)f.abort.abort();return projection()})
 assert.equal((await f.run('继续')).kind,'reject')
})
test('malformed execute true or missing revision never reaches provider',async()=>{
 for(const value of [{...projection(),execute:true},{...projection(),revision:null}]){
  const f=fixture(async()=>value);assert.equal((await f.run('继续')).kind,'reject')
 }
})

test('tool continuation rereads the actual task input independently of memory context',async()=>{
 const calls=[];const f=fixture(async(step,message)=>{calls.push(message);return projection()})
 assert.equal((await f.run('继续')).messages.length,2)
 const continued=await f.run('',{step:2},[{role:'tool',source:{kind:'tool'},content:[{type:'text',text:'tool-result'}]}])
 assert.equal(continued.kind,'enter');assert.equal(calls.length,4)
 assert.ok(calls.every(m=>m===calls[0]));assert.equal(continued.messages.at(-1).source.form,'task-view')
})

test('disabling hooks during task lookup refuses injection and second read',async()=>{
 const old=process.env.HINDSIGHT_DISABLE_HOOKS;let calls=0
 try{
  delete process.env.HINDSIGHT_DISABLE_HOOKS
  const f=fixture(async()=>{calls++;process.env.HINDSIGHT_DISABLE_HOOKS='1';return projection()})
  assert.equal((await f.run('继续')).kind,'reject');assert.equal(calls,1)
 }finally{if(old===undefined)delete process.env.HINDSIGHT_DISABLE_HOOKS;else process.env.HINDSIGHT_DISABLE_HOOKS=old}
})
