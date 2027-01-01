// Optional explicit service subclass and card kind. Imports install nothing.
// Actual Gateway dispatch supplies invocation metadata. A direct act() without
// that metadata cannot approve a task. Host policies and approve() remain trusted.
import {AsyncLocalStorage} from 'node:async_hooks'
import {randomUUID} from 'node:crypto'
import {isDeepStrictEqual} from 'node:util'

const invocations = new AsyncLocalStorage()
const original = value => value?.[Symbol.for('cordis.original')] ?? value
const sync = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') {
    Promise.resolve(value).catch(() => {})
    throw new TypeError('expected a synchronous owner card policy')
  }
  return value
}
const refused = reason => ({status:'refused',reason})
const detailKeys = ['action','revision','task_id','version']
const bounded = value => typeof value === 'string' && !!value.trim() && value.length <= 256
const details = {
  safeParse(value) {
    return {success:!!value && Object.getPrototypeOf(value) === Object.prototype &&
      isDeepStrictEqual(Object.keys(value).sort(), detailKeys) && bounded(value.task_id) && bounded(value.action) &&
      Number.isSafeInteger(value.version) && value.version > 0 && Number.isSafeInteger(value.revision) && value.revision > 0,
      data:value}
  },
}

export function createTaskActionCardsService(ActionCards) {
  if (typeof ActionCards !== 'function') throw new TypeError('expected actual SDK ActionCards service')
  return class TaskActionCards extends ActionCards {
    act(agent, cardId, verb, payload) {
      const invocation = this.ctx.invocation
      if (!invocation) return Promise.resolve(refused('unattested-card-action'))
      return invocations.run(invocation, () => super.act(agent, cardId, verb, payload))
    }
  }
}

export function registerTaskCardActions({ctx, agent, isCurrent, approve, action='memory-task', onAction=()=>{}}) {
  if (!ctx?.actionCards || typeof ctx.actionCards.register !== 'function' || typeof ctx.on!=='function' ||
      typeof ctx.effect!=='function' || !agent?.session ||
      !bounded(action) || [isCurrent,approve,onAction].some(value=>typeof value !== 'function')) {
    throw new TypeError('expected fixed SDK task card binding')
  }
  // isCurrent must consult the host's current project/path identity and grant.
  // A stable session or owner principal alone does not establish that grant.
  const key=original(agent),session=agent.session,sessionId=agent.id,header=session.header,cwd=header.cwd
  if (header.id !== sessionId || header.origin === 'subagent' || header.parentSession || !bounded(cwd)) throw new TypeError('expected primary task session')
  let closed=false
  const stop=ctx.actionCards.register({action,details,verbs:{approve:{global:true,writes:true}},openPhases:[],
    async act(current,card,verb,payload) {
      const invocation=invocations.getStore()
      if (!invocation || verb !== 'approve' || payload !== undefined) return refused('unattested-card-action')
      const peer=invocation.peer,peerId=peer?.id,principal=peer?.principal,signal=invocation.signal,request=invocation.request
      const snapshot=structuredClone(request)
      const proposal=structuredClone(card)
      const matches=()=>!closed && original(current)===key && original(ctx.agents.get(sessionId))===key &&
        agent.session===session && agent.id===sessionId && session.header===header && header.id===sessionId && header.cwd===cwd &&
        header.origin!=='subagent' && !header.parentSession &&
        invocation.peer===peer && peer.id===peerId && bounded(peerId) && peer?.principal===principal && principal?.kind==='owner' &&
        peer.signal?.aborted===false && invocation.signal===signal && signal?.aborted===false &&
        invocation.request===request && isDeepStrictEqual(request,snapshot) &&
        request.namespace==='actionCards' && request.method==='act' && request.args.agentId===sessionId &&
        request.args.cardId===card.cardId && request.args.verb==='approve' && request.args.payload===undefined &&
        isDeepStrictEqual(card,proposal) && isDeepStrictEqual(ctx.actionCards.view(session).proposals[card.cardId],proposal)
      const recheck=()=>{try {return matches() && sync(()=>isCurrent({agent,session,invocation,card:proposal}))===true && matches()}catch{return false}}
      if (!recheck()) return refused('owner-card-unavailable')
      const event=Object.freeze({id:randomUUID(),peer_id:peerId,session:sessionId,card_id:card.cardId,
        task_id:card.details.task_id,action:card.details.action,version:card.details.version,revision:card.details.revision})
      sync(()=>onAction(event))
      if (!recheck()) return refused('owner-card-unavailable')
      let result
      try {result=await approve(event,{recheck,signal})}
      catch {return refused('task-card-unconfirmed')}
      if (!recheck()) return refused('owner-card-unavailable')
      const status=result?.status,version=result?.version,revision=result?.revision
      if (!recheck()) return refused('owner-card-unavailable')
      if (status!=='approved' || version!==event.version || revision!==event.revision) return refused('task-card-'+(status??'unconfirmed'))
      const decision={cardId:card.cardId,action,phase:'approved'}
      ctx.actionCards.record(current,decision)
      return {status:'settled',decision}
    },
  })
  let offDispose,offEffect
  function close(){
    if(closed)return
    closed=true
    for(const dispose of [stop,offDispose,offEffect]){try{dispose?.()}catch{}}
  }
  try {
    offDispose=ctx.on('agent/disposed',event=>{if(original(event?.agent??event)===key)close()})
    if(typeof offDispose!=='function')throw new TypeError('expected removable card lifetime listener')
    offEffect=ctx.effect(()=>close,'memory-guard-task-card-actions')
  } catch(error){close();throw error}
  return Object.freeze({close})
}
