'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const vm=require('node:vm')
const fs=require('node:fs')
const path=require('node:path')
const {hsExtractionValid,hsExtractionView,hsExtractionText,HsReviewTasks}=require('../dashboard/manual_extract.js')
const state=(patch={})=>({version:1,state:'waiting',requestedAt:1700000000000,retryAt:1700000005000,
  total:196,pending:1,processed:195,newCandidates:0,newActive:0,error:'',mode:'full',scanned:578,...patch})
const walk=node=>node&&typeof node==='object'?[node,...(node.children||[]).flatMap(walk)]:[]
function review(owner,data){
  const React={useState:v=>[v,()=>{}],useRef:v=>({current:v}),useEffect(){},
    createElement:(type,props,...children)=>({type,props:props||{},children})}
  return HsReviewTasks({React,owner,data,onChange(){}})
}
test('the task progress denominator is the task count, independent of scanned facts',()=>{
  const view=hsExtractionView(state())
  assert.equal(view.progress,195/196*100)
  assert.equal(view.tone,'warning')
})
test('checking never guesses a percentage before the scan is complete',()=>{
  assert.equal(hsExtractionView(state({state:'checking'})).progress,null)
})
test('zero tasks never produce NaN or an artificial 100 percent',()=>{
  const data=state({state:'completed',total:0,processed:0,pending:0})
  assert.equal(hsExtractionView(data).progress,null)
  assert.match(hsExtractionView(data).title,/没有新增/)
})
test('backend review is supported and stays separate from transport errors',()=>{
  const data=state({state:'review',reviewCount:1})
  assert.equal(hsExtractionValid(data),true)
  assert.equal(hsExtractionView(data).tone,'warning')
  assert.match(hsExtractionView(data).description,/保留在本机/)
})
for(const [reason,label] of Object.entries({rate_limited:'限流',auth_error:'认证失败',
  transport_error:'网络连接',invalid_evidence:'来源证据',processing_error:'后台处理',local_validation:'本地保存'})){
  test('only the returned reason determines the explanation for '+reason,()=>{
    assert.match(hsExtractionView(state({retryReason:reason})).description,new RegExp(label))
  })
}
test('missing reason never invents a model or credential failure',()=>{
  const description=hsExtractionView(state()).description
  assert.doesNotMatch(description,/模型|凭据|认证/)
})
test('unrecognized exception strings cannot leak into the description',()=>{
  const description=hsExtractionView(state({retryReason:'SECRET-user-content'})).description
  assert.doesNotMatch(description,/SECRET/)
})
test('scan error and worker failure receive distinct explanations',()=>{
  assert.match(hsExtractionView(state({state:'error',error:'scan_failed'})).description,/事实检查失败/)
  assert.match(hsExtractionView(state({state:'error',error:'worker_unavailable'})).description,/后台服务/)
})
test('paused status does not imply that existing preferences were removed',()=>{
  assert.match(hsExtractionView(state({state:'paused'})).description,/继续保留/)
})
test('invalid payloads and untrusted status strings are rejected',()=>{
  for(const data of [null,{},state({total:-1}),state({processed:200}),state({reviewCount:-1}),state({state:'SECRET'})]){
    assert.equal(!!hsExtractionValid(data),false)
    assert.doesNotMatch(hsExtractionView(data).title,/SECRET/)
  }
})
test('old API summaries without new fields remain valid',()=>{
  assert.equal(hsExtractionValid(state()),true)
  assert.match(hsExtractionText(state()),/待审核 0/)
})
test('review details are collapsed and contain no raw source fields',()=>{
  const tree=review('dsh',{reviewCount:1,reviewItems:[{id:'a'.repeat(64),detail:'local_only_required',text:'SECRET'}]})
  assert.equal(tree.type,'details')
  assert.equal(tree.props.open,undefined)
  assert.doesNotMatch(JSON.stringify(tree),/SECRET/)
})
test('DSH respects an explicit backend restriction on retries',()=>{
  const tree=review('dsh',{reviewRetryAllowed:false,reviewCount:1,reviewItems:[{id:'a'.repeat(64)}]})
  assert.equal(walk(tree).filter(n=>n.type==='button').length,0)
})
test('DSH exposes the existing backend single task retry',()=>{
  const tree=review('dsh',{reviewCount:1,reviewItems:[{id:'a'.repeat(64)}]})
  assert.equal(walk(tree).filter(n=>n.type==='button').length,1)
})
test('Codex existing retry remains available and respects pause',()=>{
  const tree=review('codex',{state:'paused',reviewCount:1,reviewItems:[{id:'a'.repeat(64)}]})
  assert.equal(walk(tree).find(n=>n.type==='button').props.disabled,true)
})
test('invalid review identifiers never become actionable rows',()=>{
  const tree=review('codex',{reviewCount:1,reviewItems:[{id:'<script>',detail:'SECRET'}]})
  assert.equal(walk(tree).filter(n=>n.type==='button').length,0)
  assert.doesNotMatch(JSON.stringify(tree),/SECRET|<script>/)
})
for(const owner of ['codex','dsh'])test('explicit review retry uses only the '+owner+' token and task',async()=>{
  const calls=[];let changed=0
  const context={module:{exports:{}},Object,Number,Date,AbortController,setTimeout:()=>1,clearTimeout(){},
    hsErrorText:error=>error.message,hsLocalRequest:async(profile,body,csrf)=>{
      calls.push({profile,body,csrf});return {csrf:'synthetic-'+profile}
    }}
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../dashboard/manual_extract.js'),'utf8'),context)
  const React={useState:v=>[v,()=>{}],useRef:v=>({current:v}),useEffect:fn=>fn(),
    createElement:(type,props,...children)=>({type,props:props||{},children})}
  const id='a'.repeat(64)
  const tree=context.module.exports.HsReviewTasks({React,owner,data:{reviewCount:1,reviewItems:[{id}]},onChange:()=>changed++})
  const click=walk(tree).find(node=>node.type==='button').props.onClick
  click();click();await new Promise(resolve=>setImmediate(resolve))
  assert.equal(calls.length,2)
  assert.equal(calls[0].profile,owner)
  assert.equal(calls[0].body.action,'summary')
  assert.equal(calls[1].profile,owner)
  assert.equal(calls[1].body.action,'review_retry')
  assert.equal(calls[1].body.id,id)
  assert.equal(calls[1].csrf,'synthetic-'+owner)
  assert.equal(changed,1)
})
