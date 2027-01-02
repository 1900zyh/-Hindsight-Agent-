import test from 'node:test'
import assert from 'node:assert/strict'
import {createCorrectionProgressCommand} from '../memory_guard/bridge/correction_progress_command.mjs'

const source={更正已保存:true,旧结论已停用:true,关联页面:1,本地回读通过:0,
  原因:['等待页面回读'],下一步:'定向刷新后独立回读。',允许执行:false}
function fixture({row=source,mode='ok',current=()=>true,onContext=()=>{}}={}){
  const calls=[],closed=[]
  const scope={client:'dsh',project:'fixed',home:'fixed-isolated-home',branch:'',zone:''}
  const capability={async read(scope,operation,query,details){
    calls.push({scope,operation,query,details})
    if(operation==='context'){await onContext();return{revision:3,context:JSON.stringify(row)}}
    if(mode==='fail')throw new Error('synthetic private failure')
    return{revision:mode==='revision-mismatch'?4:3,context:''}
  },onPairClosed({pair}){closed.push(pair)}}
  const call={agent:{id:'actual-owner-fixture'}}
  const command=createCorrectionProgressCommand({capability,scope,query:'查看本次更正进度',call,isCurrent:current})
  return{command,calls,closed,scope,capability,call}
}
test('fixed pair displays three states with explicit local scope and no action',async()=>{
  const f=fixture(),result=await f.command.read()
  assert.equal(result.status,'ok');assert.match(result.text,/关联页面本地核验 0\/1/)
  assert.match(result.scope,/本地回执/);assert.deepEqual(result.actions,['重新读取进度'])
  assert.deepEqual(f.calls.map(x=>[x.operation,x.query]),[['context','查看本次更正进度'],['revision','']])
  assert.equal(f.calls[0].details.pair,f.calls[1].details.pair)
  assert.equal(f.closed[0],f.calls[0].details.pair)
  assert.equal(result.progress.允许执行,false)
})
test('no pages is not completion 0of0',async()=>{
  const f=fixture({row:{...source,关联页面:0,本地回读通过:0}}),r=await f.command.read()
  assert.match(r.text,/未登记关联页面/);assert.doesNotMatch(r.text,/0\/0/)
})
test('fully verified local page remains local qualified',async()=>{
  const f=fixture({row:{...source,本地回读通过:1,原因:[]}}),r=await f.command.read()
  assert.match(r.text,/本地核验 1\/1/);assert.match(r.scope,/未核验其他读取入口/)
})
test('missing or superseded fixed event shows unknown',async()=>{
  const f=fixture({row:{更正进度:'待核验',允许执行:false}}),r=await f.command.read()
  assert.equal(r.status,'unknown');assert.equal(r.progress,null)
})
test('revoked owner rejects before any reads',async()=>{
  const f=fixture({current:()=>false}),r=await f.command.read()
  assert.equal(r.status,'unavailable');assert.equal(f.calls.length,0)
})
test('revoked owner between context and revision hides old values',async()=>{
  let live=true
  const f=fixture({current:()=>live,onContext:()=>{live=false}}),r=await f.command.read()
  assert.equal(r.status,'unavailable');assert.equal(r.progress,null);assert.equal(f.calls.length,1)
  assert.doesNotMatch(r.text,/已保存/)
})
test('async permission is never accepted',async()=>{
  const f=fixture({current:async()=>true}),r=await f.command.read()
  assert.equal(r.status,'unavailable');assert.equal(f.calls.length,0)
})
test('revision mismatch and failure cannot publish context',async()=>{
  for(const mode of ['revision-mismatch','fail']){
    const f=fixture({mode}),r=await f.command.read()
    assert.equal(r.status,'unavailable');assert.equal(r.progress,null);assert.equal(f.closed.length,1)
    assert.doesNotMatch(r.text,/private failure/)
  }
})
test('fixed startup query and scope cannot be selected by read arguments',async()=>{
  const f=fixture();f.scope.project='other'
  const r=await f.command.read({query:'other-event',bank:'other',path:'other'})
  assert.equal(r.status,'ok');assert.equal(f.calls[0].scope.project,'fixed')
  assert.equal(f.calls[0].query,'查看本次更正进度')
})
test('malformed or permission-granting projection is hidden',async()=>{
  for(const row of [{...source,允许执行:true},{...source,本地回读通过:2},{...source,命令:'execute'},
    {...source,原因:['ok',true]}]){
    const r=await fixture({row}).command.read();assert.equal(r.status,'unavailable');assert.equal(r.progress,null)
  }
})
test('overlap does not interfere with owning pair and abort permits a fresh retry',async()=>{
  let resolve,entered
  const started=new Promise(r=>entered=r),hold=new Promise(r=>resolve=r)
  const f=fixture({onContext:async()=>{entered();await hold}}),first=f.command.read()
  await started
  assert.equal((await f.command.read()).status,'unavailable')
  resolve();assert.equal((await first).status,'ok')
  const abort=new AbortController();abort.abort()
  assert.equal((await f.command.read({signal:abort.signal})).status,'unavailable')
  assert.equal((await f.command.read()).status,'ok')
})

test('capability read replacement during await never consumes replacement revision',async()=>{
  let replaced=0
  const f=fixture({onContext:()=>{f.capability.read=async()=>{replaced++;return{revision:3}}}})
  const r=await f.command.read();assert.equal(r.status,'unavailable');assert.equal(f.calls.length,1)
  assert.equal(replaced,0);assert.equal(f.closed.length,1)
})
test('call agent or existing session identity replacement rejects revision',async()=>{
  const f=fixture({onContext:()=>{f.call.agent={id:'foreign'}}})
  assert.equal((await f.command.read()).status,'unavailable');assert.equal(f.calls.length,1)
})
test('method mutation by synchronous permission callback is caught after callback',async()=>{
  let f,live=true
  f=fixture({current:()=>{if(live){live=false;f.capability.read=async()=>({revision:3})}return true}})
  assert.equal((await f.command.read()).status,'unavailable');assert.equal(f.calls.length,0)
})
test('pair cleanup failure is redacted and busy resets for next call',async()=>{
  const f=fixture();f.capability.onPairClosed=()=>{throw new Error('private-cleanup-secret')}
  // Construct after selecting the trusted callback so its captured cleanup itself fails.
  const command=createCorrectionProgressCommand({capability:f.capability,scope:f.scope,
    query:'查看本次更正进度',call:f.call,isCurrent:()=>true})
  const r=await command.read();assert.equal(r.status,'unavailable');assert.doesNotMatch(r.text,/private/)
  assert.equal((await command.read()).status,'unavailable');assert.equal(f.calls.length,4)
})
test('unknown projection rejects additional fields',async()=>{
  const f=fixture({row:{更正进度:'待核验',允许执行:false,extra:'synthetic'}})
  assert.equal((await f.command.read()).status,'unavailable')
})
