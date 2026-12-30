'use strict'
const test=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs')
const path=require('node:path')
const vm=require('node:vm')

const state=(changes={})=>({version:1,state:'completed',requestedAt:1700000000000,retryAt:0,
  total:0,pending:0,processed:0,newCandidates:0,newActive:0,error:'',mode:'incremental',
  defaultMode:'full',scanned:0,...changes})
function fixture(owner='dsh') {
  const slots=[],effects=[],calls=[]
  let cursor=0,interval
  const React={
    useId:()=>':synthetic-mode:',
    useState(initial){const i=cursor++;if(!(i in slots))slots[i]=initial;return [slots[i],v=>{slots[i]=v}]},
    useRef(initial){const i=cursor++;if(!(i in slots))slots[i]={current:initial};return slots[i]},
    useEffect(fn){const i=cursor++;if(!(i in slots)){slots[i]=true;effects.push(fn)}},
    createElement(type,props,...children){return {type,props:props||{},children}},
  }
  const context={module:{exports:{}},AbortController,Date,Object,Number,document:{hidden:false},
    setTimeout:()=>1,clearTimeout(){},setInterval(fn){interval=fn;return 2},clearInterval(){},
    hsErrorText:e=>e.message||'unavailable',
    hsLocalRequest(owner,body,csrf,signal){
      let resolve,reject
      const promise=new Promise((yes,no)=>{resolve=yes;reject=no})
      calls.push({owner,body,csrf,signal,resolve,reject})
      return promise
    }}
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../dashboard/manual_extract.js'),'utf8'),context)
  const api=context.module.exports
  const render=()=>{cursor=0;return api.HsManualExtract({React,owner})}
  render();effects.forEach(fn=>fn())
  const settle=async(index,status=state())=>{calls[index].resolve({csrf:'synthetic-csrf',summary:{extraction:status}});await Promise.resolve();await Promise.resolve()}
  const walk=node=>node&&typeof node==='object'?[node,...(node.children||[]).flatMap(walk)]:[]
  const text=node=>node==null?'':typeof node==='object'?(node.children||[]).map(text).join(' '):String(node)
  return {api,calls,render,settle,poll:()=>interval(),button:()=>walk(render()).find(n=>Object.hasOwn(n.props||{},'data-start-extraction')),
    options:()=>walk(render()).filter(n=>n.type==='input'&&n.props.type==='radio'),
    option:value=>walk(render()).find(n=>n.type==='input'&&n.props.value===value),status:()=>text(render())}
}

test('empty completion includes explicit feedback and request time',()=>{
  const f=fixture()
  const text=f.api.hsExtractionText(state({mode:'full',scanned:90}))
  assert.match(text,/全量提取.*没有新增待提取内容.*本次.*已检查 90/)
})
test('click during background summary is sent and aborts only the summary',async()=>{
  const f=fixture()
  await f.settle(0)
  f.poll()
  assert.equal(f.calls.length,2)
  f.button().props.onClick()
  assert.equal(f.calls.length,3)
  assert.equal(f.calls[1].signal.aborted,true)
  assert.equal(f.calls[2].body.mode,'full')
  assert.equal(f.calls[2].owner,'dsh')
  assert.equal(f.calls[2].csrf,'synthetic-csrf')
  assert.match(f.status(),/正在提交全量提取请求/)
  await f.settle(1,state({defaultMode:'incremental'}))
  assert.match(f.status(),/正在提交/)
  await f.settle(2,state({mode:'full',scanned:90}))
  assert.match(f.status(),/全量提取.*已检查事实 90/)
})
test('double clicking sends only one extraction request',async()=>{
  const f=fixture();await f.settle(0)
  const click=f.button().props.onClick
  click();click()
  assert.equal(f.calls.filter(c=>c.body.action==='extract').length,1)
})
test('both owners can explicitly choose incremental mode',async()=>{
  for(const owner of ['codex','dsh']) {
    const f=fixture(owner);await f.settle(0)
    f.option('incremental').props.onChange({target:{checked:true}})
    f.button().props.onClick()
    assert.equal(f.calls[1].owner,owner)
    assert.equal(f.calls[1].body.mode,'incremental')
  }
})
test('completed first full run defaults to incremental',async()=>{
  const f=fixture();await f.settle(0,state({mode:'full',defaultMode:'incremental'}))
  assert.equal(f.option('incremental').props.checked,true)
})
test('pending mode is displayed and prevents a conflicting request',async()=>{
  const f=fixture();await f.settle(0,state({mode:'full',state:'waiting',total:3,pending:3}))
  assert.equal(f.option('full').props.checked,true)
  assert.ok(f.options().every(option=>option.props.disabled))
  assert.equal(f.button().props.disabled,true)
})
test('a chosen mode survives ordinary background status updates',async()=>{
  const f=fixture();await f.settle(0)
  f.option('incremental').props.onChange({target:{checked:true}})
  f.poll();await f.settle(1)
  assert.equal(f.option('incremental').props.checked,true)
})
test('mode conflict has a visible message and restores the button',async()=>{
  const f=fixture();await f.settle(0)
  f.button().props.onClick()
  f.calls[1].reject(new Error('extraction_busy'))
  await new Promise(resolve=>setImmediate(resolve))
  assert.match(f.status(),/已有另一种模式/)
  assert.equal(f.button().props.disabled,false)
})

test('changing a mode never submits extraction for either owner',async()=>{
  for(const owner of ['codex','dsh']) {
    const f=fixture(owner);await f.settle(0)
    assert.equal(f.options().length,2)
    f.option('incremental').props.onChange({target:{checked:true}})
    assert.equal(f.option('incremental').props.checked,true)
    assert.equal(f.option('full').props.checked,false)
    f.option('full').props.onChange({target:{checked:true}})
    assert.equal(f.option('full').props.checked,true)
    assert.equal(f.calls.length,1)
    assert.equal(f.calls[0].body.action,'summary')
  }
})

test('submission locks both modes and marks the action busy',async()=>{
  const f=fixture();await f.settle(0);f.button().props.onClick()
  assert.ok(f.options().every(option=>option.props.disabled))
  assert.equal(f.button().props['aria-busy'],true)
  await f.settle(1)
  assert.ok(f.options().every(option=>!option.props.disabled))
  assert.equal(f.button().props['aria-busy'],false)
})

test('paused learning retains the existing mode selection behavior',async()=>{
  const f=fixture();await f.settle(0,state({state:'paused'}))
  assert.ok(f.options().every(option=>!option.props.disabled))
  assert.equal(f.button().props.disabled,true)
})
