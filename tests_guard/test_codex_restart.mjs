import assert from 'node:assert/strict'
import {test} from 'node:test'
import {createHash} from 'node:crypto'
import {createCodexOriginalHost} from '../memory_guard/bridge/codex_original_host.mjs'
const bounded={timeout:3000},text='actual synthetic correction7'
const id=n=>String(n).padStart(8,'0')+'-1234-1234-1234-123456789012'
const deferred=()=>{let resolve;const promise=new Promise(done=>resolve=done);return{promise,resolve}}
function fixture(t,changes={}){
  const binding={client:'codex',project:'project',bank:'bank',cwd:process.cwd(),scopeStamp:'a'.repeat(64)}
  const admission={client:'codex',project:'project',bank:'bank',scope_identity:binding.scopeStamp,submission_id:id(1),session_id:id(2),native_turn_id:id(3),prompt_digest:createHash('sha256').update(text).digest('hex')}
  let allowed=true,grant=true,foldState='consumed'
  const calls=[],reads=[]
  const host=createCodexOriginalHost({binding,isCurrent:()=>allowed,approveSession:()=>false,reviewOriginal:()=>{throw new Error('No prepare on recovery')},
    recoverySession:()=>({session_id:admission.session_id,cwd:binding.cwd,transcript_path:import.meta.filename}),approveRecovery:()=>grant,
    async readTranscript(path){reads.push(path);return[]},async foldTranscript(){return{state:foldState,text,message_id:id(4)}},
    async request(operation,payload){calls.push({operation,payload});return operation==='pending'?{status:'ok',items:[structuredClone(admission)]}:{status:operation==='qualify'?'qualified':'duplicate',qualified:true,stored:true,submission_id:payload.submission_id}},...changes})
  t.after(()=>host.close())
  return{host,admission,calls,reads,revoke(){allowed=false},deny(){grant=false},incomplete(){foldState='review'}}
}
test('new host recovers pending IDs under fresh registry without replaying prepare',bounded,async t=>{
  const f=fixture(t)
  await assert.rejects(f.host.beforeRead(),/recovery/)
  const outcomes=await f.host.recoverPending()
  assert.deepEqual(f.calls.map(row=>row.operation),['pending','qualify','observe'])
  assert.equal(outcomes[0].status,'duplicate');await f.host.beforeRead()
  assert.equal(f.host.status().submissions[0].submissionId,f.admission.submission_id)
  assert.throws(()=>f.host.observe(Object.freeze({})),/Unknown/)
})
test('reentrant discovery cannot start a second startup recovery flight',bounded,async t=>{
  let f,admission
  f=fixture(t,{async request(operation,payload){
    if(operation==='pending'){assert.throws(()=>f.host.recoverPending(),/already active/);return{status:'ok',items:[admission]}}
    return{status:'duplicate',qualified:true,stored:true,submission_id:payload.submission_id}
  }});admission=f.admission
  await f.host.recoverPending()
})
test('recovery fails current permission before discovery and never reads logs',bounded,async t=>{
  const f=fixture(t);f.revoke();assert.throws(()=>f.host.recoverPending(),/permission/)
  assert.deepEqual(f.calls,[]);assert.deepEqual(f.reads,[])
})
test('pending admission is no grant and denied recovery blocks current reads',bounded,async t=>{
  const f=fixture(t);f.deny();await assert.rejects(f.host.recoverPending(),/authorization/)
  assert.deepEqual(f.calls.map(row=>row.operation),['pending']);assert.deepEqual(f.reads,[])
  await assert.rejects(f.host.beforeRead(),/recovery/)
})
test('incomplete recovered native turn cannot qualify and leaves recovery barrier',bounded,async t=>{
  const f=fixture(t);f.incomplete();await assert.rejects(f.host.recoverPending(),/consumption/)
  assert.deepEqual(f.calls.map(row=>row.operation),['pending']);await assert.rejects(f.host.beforeRead(),/recovery/)
})
test('duplicate and foreign pending inventory rejects before any log access',bounded,async t=>{
  for(const foreign of [false,true]){
    let f
    f=fixture(t,{async request(){return{status:'ok',items:foreign?[{...f.admission,bank:'other'}]:[f.admission,f.admission]}}})
    await assert.rejects(f.host.recoverPending());assert.deepEqual(f.reads,[])
  }
})
test('cancellation while log waits prevents qualification without sharing recovery',bounded,async t=>{
  const entered=deferred(),release=deferred(),abort=new AbortController()
  const f=fixture(t,{async readTranscript(){entered.resolve();await release.promise;return[]}})
  const work=f.host.recoverPending({signal:abort.signal}),rejected=assert.rejects(work)
  await entered.promise;assert.throws(()=>f.host.recoverPending(),/already active/)
  abort.abort();release.resolve();await rejected
  assert.deepEqual(f.calls.map(row=>row.operation),['pending']);await assert.rejects(f.host.beforeRead(),/recovery/)
})
test('unknown engine handoff result remains review without a second observe attempt',bounded,async t=>{
  const calls=[];let admission
  const f=fixture(t,{async request(operation,payload){calls.push(operation);return operation==='pending'?{status:'ok',items:[admission]}:{status:'review',qualified:operation==='qualify',stored:false,submission_id:payload.submission_id}}});admission=f.admission
  await assert.rejects(f.host.recoverPending(),/handoff/);assert.deepEqual(calls,['pending','qualify','observe'])
  await assert.rejects(f.host.beforeRead(),/recovery/)
})
test('closing recovery cancels its owned signal and releases startup wait',bounded,async t=>{
  let enteredResolve;const entered=new Promise(resolve=>enteredResolve=resolve)
  const f=fixture(t,{readTranscript(_path,{signal}){enteredResolve();return new Promise((_,reject)=>signal.addEventListener('abort',()=>reject(new Error('Closed recovery')),{once:true}))}})
  const work=f.host.recoverPending(),rejected=assert.rejects(work)
  await entered;await f.host.close();await rejected
  assert.deepEqual(f.calls.map(row=>row.operation),['pending']);assert.equal(f.host.status().pending,0)
})
test('changed authorization during recovered log wait prevents qualify',bounded,async t=>{
  const entered=deferred(),release=deferred(),f=fixture(t,{async readTranscript(){entered.resolve();await release.promise;return[]}})
  const work=f.host.recoverPending(),rejected=assert.rejects(work)
  await entered.promise;f.deny();release.resolve();await rejected
  assert.deepEqual(f.calls.map(row=>row.operation),['pending'])
})
test('stored restart result cannot authorize a mismatched trusted path registration',bounded,async t=>{
  const f=fixture(t,{recoverySession:()=>({session_id:id(20),cwd:process.cwd(),transcript_path:import.meta.filename})})
  await assert.rejects(f.host.recoverPending(),/session unavailable/)
  assert.deepEqual(f.reads,[])
})
