// Bind SDK tools to one startup-selected task and actual primary agent.
// The request callback reaches TaskExecutionHost's existing final action guard.
// This module creates no task, authorization, process, model or owner identity.
const original = value => value?.[Symbol.for('cordis.original')] ?? value
const sync = callback => {
  const value = callback()
  if (value && typeof value.then === 'function') {
    Promise.resolve(value).catch(() => {})
    throw new TypeError('Expected synchronous task host policy')
  }
  return value
}
const text = value => [{type:'text',text:value}]
const unavailable = () => new Error('当前任务步骤暂不可执行，请重新核验任务、环境和当前授权。')

export function registerTaskExecutionTools({ctx,agent,project,cwd,scopeStamp,identity,isAuthorized,request,
  names={start:'task_run',continue:'task_continue'},formatResult=result=>JSON.stringify(result)}) {
  const session=agent?.session,header=session?.header,id=agent?.id,key=original(agent)
  if (!ctx || typeof ctx.tools?.register!=='function' || typeof ctx.on!=='function' ||
      typeof ctx.effect!=='function' || !key || !session || !header || typeof id!=='string' || !id ||
      header.id!==id || ['project','cwd','scopeStamp'].some(name=>typeof ({project,cwd,scopeStamp})[name]!=='string'||!({project,cwd,scopeStamp})[name]) ||
      [identity,isAuthorized,request,formatResult].some(value=>typeof value!=='function') ||
      !names || Object.keys(names).sort().join(',')!=='continue,start' ||
      Object.values(names).some(name=>typeof name!=='string'||!/^[a-z][a-z0-9_]{0,63}$/.test(name)) || names.start===names.continue) {
    throw new TypeError('Expected fixed task host and SDK binding')
  }
  const toolNames={...names},stops=[],flights=new Set()
  let closed=false,active=null
  function matches(call,snapshot) {
    return !closed && original(call?.agent)===key && call.agent===snapshot.agent &&
      call.agent.session===session && agent.session===session && session.header===header &&
      agent.id===id && header.id===id && header.cwd===cwd && !header.parentSession &&
      call.turn===snapshot.turn && call.step===snapshot.step && call.signal===snapshot.signal &&
      call.signal?.aborted===false && typeof call.signal?.addEventListener==='function' &&
      typeof call.signal?.removeEventListener==='function'
  }
  function check(operation,call,snapshot,abort) {
    if (!matches(call,snapshot) || abort?.signal.aborted) throw unavailable()
    const stamp=sync(()=>identity('dsh',project,cwd))
    if (stamp!==scopeStamp || !matches(call,snapshot)) throw unavailable()
    const allowed=sync(()=>isAuthorized(Object.freeze({operation,agent,session,call,project,cwd,scopeStamp})))
    if (allowed!==true || !matches(call,snapshot) || abort?.signal.aborted) throw unavailable()
  }
  function close() {
    if (closed) return
    closed=true
    active?.abort()
    for (const stop of stops.splice(0).reverse()) {try {stop()} catch {}}
  }
  try {
    for (const operation of ['start','continue']) {
      const stop=ctx.tools.register({name:toolNames[operation],
        description:operation==='start'?'执行宿主选定且已授权的当前任务步骤。':'查看宿主选定任务的原操作结果并更新检查点。',
        parameters:{type:'object',properties:{},additionalProperties:false},
        output:{schema:{type:'string'},render:(_args,value)=>text(value)},
        async execute(args,call) {
          if (!args || typeof args!=='object' || Array.isArray(args) || Object.keys(args).length || active) throw unavailable()
          const snapshot={agent:call?.agent,turn:call?.turn,step:call?.step,signal:call?.signal}
          const abort=new AbortController(),cancel=()=>abort.abort()
          active=abort
          let listening=false
          const recheck=()=>{try {check(operation,call,snapshot,abort);return true} catch {return false}}
          let flight
          try {
            check(operation,call,snapshot,abort)
            snapshot.signal.addEventListener('abort',cancel,{once:true})
            listening=true
            // Arguments cannot select another task or command. The trusted
            // callback already owns the exact TaskExecutionHost instance.
            flight=Promise.resolve().then(()=>{
              check(operation,call,snapshot,abort)
              return request(operation,{signal:abort.signal,recheck,call})
            })
            flights.add(flight)
            const result=await flight
            check(operation,call,snapshot,abort)
            const value=sync(()=>formatResult(result))
            check(operation,call,snapshot,abort)
            if (typeof value!=='string' || !value.trim() || Buffer.byteLength(value)>65536) throw unavailable()
            return value
          } catch {throw unavailable()}
          finally {
            if (flight) flights.delete(flight)
            if (listening) snapshot.signal.removeEventListener('abort',cancel)
            abort.abort()
            if (active===abort) active=null
          }
        }})
      if (typeof stop!=='function') throw new TypeError('Expected removable SDK task tools')
      stops.push(stop)
    }
    const off=ctx.on('agent/disposed',event=>{if(original(event?.agent??event)===key)close()})
    if (typeof off!=='function') throw new TypeError('Expected removable task lifetime listener')
    stops.push(off)
    const effect=ctx.effect(()=>close,'memory-guard-task-execution-tools')
    if (typeof effect==='function') stops.push(effect)
  } catch(error) {close();throw error}
  return Object.freeze({close,whenIdle:()=>Promise.allSettled([...flights]),
    status:()=>Object.freeze({closed,pending:flights.size})})
}
