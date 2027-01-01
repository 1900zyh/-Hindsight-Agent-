// Pure host protocol fixtures. Actual SDK integration is separate.
import test from 'node:test'
import assert from 'node:assert/strict'
import {createTaskActionCardsService,registerTaskCardActions} from '../memory_guard/bridge/task_card_actions.mjs'
function fixture({isCurrent=()=>true,approve,onAction=()=>{}}={}) {
 let kind,calls=0,records=[],disposed=false
 const session={header:{id:'session',cwd:'/synthetic-project'}},agent={id:'session',session}
 const card={cardId:'actual-card',turn:1,action:'memory-task',title:'确认',brief:'当前方案',details:{task_id:'UI-4',action:'compute',version:1,revision:1}}
 const peerAbort=new AbortController(),abort=new AbortController()
 const request={namespace:'actionCards',method:'act',args:{agentId:'session',cardId:'actual-card',verb:'approve'}}
 const invocation={peer:{id:'peer',principal:{kind:'owner'},signal:peerAbort.signal},signal:abort.signal,request}
 let lifetime
 const ctx={invocation,agents:{get:()=>agent},on(name,callback){lifetime=callback;return()=>{}},effect(){return()=>{}}}
 class Base {
  constructor(){this.ctx=ctx}
  register(value){kind=value;return()=>{disposed=true}}
  view(){return{proposals:{'actual-card':card}}}
  record(current,decision){records.push(decision)}
  async act(current,cardId,verb,payload){
   if(disposed)return{status:'refused',reason:'unavailable'}
   if(cardId!==card.cardId)return{status:'refused',reason:'unknown'}
   if(!kind.details.safeParse(card.details).success)return{status:'refused',reason:'invalid'}
   return kind.act(current,card,verb,payload)
  }
 }
 const Service=createTaskActionCardsService(Base);ctx.actionCards=new Service()
 const binding=registerTaskCardActions({ctx,agent,isCurrent,onAction,async approve(event,options){calls++;return approve?approve(event,options):{status:'approved',version:1,revision:1}}})
 return {ctx,card,invocation,request,agent,abort,peerAbort,binding,records,disposeAgent:()=>lifetime({agent}),calls:()=>calls,act:()=>ctx.actionCards.act(agent,'actual-card','approve')}
}
test('invocation metadata reaches exact frozen card event and current check',async()=>{
 let captured
 const f=fixture({approve:async(event,{recheck})=>{captured=event;assert.equal(recheck(),true);return{status:'approved',version:1,revision:1}}})
 assert.equal((await f.act()).status,'settled');assert.equal(Object.isFrozen(captured),true)
 assert.equal(captured.card_id,'actual-card');assert.equal(captured.peer_id,'peer');assert.equal(captured.task_id,'UI-4');assert.equal(f.calls(),1);assert.equal(f.records.length,1)
})
test('direct call without actual invocation is refused before approval',async()=>{
 const f=fixture();delete f.ctx.invocation;assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
})
test('wrong current principal or mismatched request cannot approve',async()=>{
 for(const mutate of [f=>f.invocation.peer.principal={kind:'share-viewer'},f=>f.request.args.cardId='old-card',f=>f.request.args.agentId='sibling',f=>f.request.args.verb='dismiss']){
  const f=fixture();mutate(f);assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
 }
})
test('scope callback replacing owner principal is rechecked before approval',async()=>{
 let f;f=fixture({isCurrent:()=>{f.invocation.peer.principal={kind:'owner'};return true}})
 assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
})
test('scope callback closing binding cannot approve',async()=>{
 let f;f=fixture({isCurrent:()=>{f.binding.close();return true}})
 assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
})
test('action observer closing binding cannot approve',async()=>{
 let f;f=fixture({onAction:()=>{f.binding.close()}})
 assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
})
test('abort or peer lifetime end during callback cannot approve',async()=>{
 for(const key of ['abort','peerAbort']){let f;f=fixture({isCurrent:()=>{f[key].abort();return true}});assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)}
})
test('owner or request mutation across approval awaits cannot publish approval decision',async()=>{
 for(const mutate of [f=>f.invocation.peer.principal={kind:'share-viewer'},f=>f.request.args.cardId='stale',f=>f.card.details.version=2,f=>f.binding.close()]){
  let f;f=fixture({approve:async()=>{mutate(f);return{status:'approved',version:1,revision:1}}})
  assert.equal((await f.act()).status,'refused');assert.equal(f.records.length,0);assert.equal(f.calls(),1)
 }
})
test('stale and duplicate backend approval cannot create another decision',async()=>{
 for(const status of ['stale','duplicate','blocked']){const f=fixture({approve:async()=>({status})});assert.equal((await f.act()).status,'refused');assert.equal(f.records.length,0)}
})
test('unknown card and injected payload cannot select a different command',async()=>{
 const f=fixture();assert.equal((await f.ctx.actionCards.act(f.agent,'old-card','approve')).status,'refused')
 assert.equal((await f.ctx.actionCards.act(f.agent,'actual-card','approve',{task_id:'API-8'})).status,'refused');assert.equal(f.calls(),0)
})
test('boolean or extra card detail fields are rejected',async()=>{
 for(const mutate of [f=>f.card.details.version=true,f=>f.card.details.command='publish']){const f=fixture();mutate(f);assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)}
})
test('async host scope policy cannot substitute for synchronous authorization',async()=>{
 const f=fixture({isCurrent:async()=>true});assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
})
test('header replacement cwd change and child parent binding block card approval',async()=>{
 for(const mutate of [f=>f.agent.session.header={...f.agent.session.header},f=>f.agent.session.header.cwd='/other-project',f=>f.agent.session.header.parentSession='parent']){
  let f;f=fixture({isCurrent:()=>{mutate(f);return true}})
  assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
 }
})
test('peer identity mutation in policy or observer cannot change the approved source',async()=>{
 for(const where of ['policy','observer']){
  let f
  f=fixture(where==='policy'?{isCurrent:()=>{f.invocation.peer.id='other-peer';return true}}:{onAction:()=>{f.invocation.peer.id='other-peer'}})
  assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
 }
})
test('actual agent disposal listener closes registered card kind',async()=>{
 const f=fixture();f.disposeAgent();assert.equal((await f.act()).status,'refused');assert.equal(f.calls(),0)
})
test('approval receipt accessor closing binding cannot record settled decision',async()=>{
 let f
 f=fixture({approve:async()=>({get status(){f.binding.close();return 'approved'},version:1,revision:1})})
 assert.equal((await f.act()).status,'refused');assert.equal(f.records.length,0)
})
