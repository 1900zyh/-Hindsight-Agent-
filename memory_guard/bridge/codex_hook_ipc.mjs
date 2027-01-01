// Private named-pipe supervisor transport. Explicit startup bindings remain
// authoritative. Same-account malicious programs are outside this boundary.
import { createServer, createConnection } from 'node:net'
import { randomBytes } from 'node:crypto'
import { join } from 'node:path'
import { tmpdir } from 'node:os'

const fresh = () => randomBytes(32).toString('hex')
const events = new Set(['SessionStart','UserPromptSubmit','Stop'])
const limit = 1048576
function parseUnique(line){
  const value=JSON.parse(line,(_key,item)=>{if(typeof item==='number'&&!Number.isFinite(item))throw new Error('Nonfinite IPC value');return item})
  const objects=[]
  for(let index=0;index<line.length;index++){
    if(line[index]==='{')objects.push(new Set())
    else if(line[index]==='}')objects.pop()
    else if(line[index]===String.fromCharCode(34)){
      const begin=index++
      while(index<line.length&&line[index]!==String.fromCharCode(34)){if(line[index]===String.fromCharCode(92))index++;index++}
      let next=index+1
      while(next<line.length&&/\s/.test(line[next]))next++
      if(line[next]===':'){
        const key=JSON.parse(line.slice(begin,index+1)),keys=objects.at(-1)
        if(!keys||keys.has(key))throw new Error('Duplicate IPC member')
        keys.add(key)
      }
    }
  }
  return value
}
const sync = callback => {
  const value=callback()
  if(value&&typeof value.then==='function'){Promise.resolve(value).catch(()=>{});throw new TypeError('Expected synchronous supervisor policy')}
  return value
}
export async function createCodexHookSupervisor({host,isCurrent,onSessionStart,onHook=()=>{},onRejected=()=>{},timeoutMs=15000}) {
  if(!host||['begin','acceptHook','observe','cancel'].some(name=>typeof host[name]!=='function')||
      [isCurrent,onSessionStart,onHook].some(value=>typeof value!=='function')||
      !Number.isSafeInteger(timeoutMs)||timeoutMs<=0)throw new TypeError('Expected explicit hook supervisor')
  const address=process.platform==='win32'?[String.fromCharCode(92).repeat(2),'.',String.fromCharCode(92),'pipe',String.fromCharCode(92),'memory-guard-codex-',fresh()].join(''):join(tmpdir(),'memory-guard-codex-'+fresh()+'.sock')
  const invocations=new Map(),sockets=new Set(),work=new Set()
  let closed=false,closing
  function check(row){
    if(closed||row.closed)throw new Error('Hook invocation unavailable')
    const allowed=sync(()=>isCurrent(row.details))
    if(allowed!==true||closed||row.closed)throw new Error('Hook invocation unavailable')
  }
  async function dispatch(frame) {
    if(!frame||Object.keys(frame).sort().join(',')!=='event,nonce'||!events.has(frame.event?.hook_event_name))throw new Error('Invalid hook frame')
    const row=invocations.get(frame.nonce)
    if(!row)throw new Error('Unregistered hook invocation')
    check(row)
    const event=structuredClone(frame.event)
    if(event.agent_id!==undefined||event.agent_type!==undefined||event.parent_thread_id!==undefined||event.parent_session_id!==undefined)throw new Error('Child hook rejected')
    let result
    if(event.hook_event_name==='SessionStart') {
      if(row.started||row.submitted||row.stopped)throw new Error('SessionStart replay')
      if(row.details.expectedSessionId&&event.session_id!==row.details.expectedSessionId)throw new Error('Unexpected resumed session')
      if(sync(()=>onSessionStart(Object.freeze(structuredClone(event)),row.details))!==true)throw new Error('Primary session denied')
      check(row)
      row.sessionId=event.session_id;row.started=true
      result={status:'registered'}
    } else {
      if(!row.started||event.session_id!==row.sessionId)throw new Error('Unregistered session hook')
      if(event.hook_event_name==='UserPromptSubmit') {
        if(row.submitted||row.submitting||row.stopped||event.prompt!==row.details.prompt)throw new Error('Submission hook replay')
        row.submitting=true
        const prepared=await host.acceptHook(row.token,event)
        if(!['prepared','duplicate','excluded'].includes(prepared?.status))throw new Error('Native preparation receipt unavailable')
        row.turnId=event.turn_id;row.submitted=true
        result={status:prepared.status==='excluded'?'excluded':'prepared'}
      } else {
        if(!row.submitted||row.stopped||row.stopping||event.turn_id!==row.turnId||event.stop_hook_active!==false)throw new Error('Stop hook changed')
        row.stopping=true
        // A native Stop may precede a final durable task_complete event. A
        // review receipt keeps this turn pending for the next host recovery.
        try{
          const observed=await host.observe(row.token)
          result=observed?.stored===true?{status:'stored'}:observed?.status==='excluded'?{status:'excluded'}:{status:'review'}
        }catch{result={status:'review'}}
        row.stopped=true
      }
    }
    check(row)
    sync(()=>onHook(Object.freeze(structuredClone(event)),Object.freeze(structuredClone(result)),row.details))
    check(row)
    return result
  }
  const server=createServer(socket=>{
    sockets.add(socket);socket.setTimeout(timeoutMs,()=>socket.destroy())
    let buffer=Buffer.alloc(0),received=false
    socket.on('data',chunk=>{
      if(received){socket.destroy();return}
      buffer=Buffer.concat([buffer,chunk])
      if(buffer.length>limit){socket.destroy();return}
      const end=buffer.indexOf(10)
      if(end<0)return
      if(end!==buffer.length-1){socket.destroy();return}
      received=true;socket.pause()
      let frame
      try{frame=parseUnique(buffer.subarray(0,end).toString('utf8'))}catch{socket.destroy();return}
      const task=dispatch(frame).then(result=>{if(!socket.destroyed)socket.end(JSON.stringify({ok:true,result})+'\n')},error=>{
        try{sync(()=>onRejected(String(error.message)))}catch{}
        if(!socket.destroyed)socket.end(JSON.stringify({ok:false})+'\n')
      })
      work.add(task);void task.finally(()=>work.delete(task))
    })
    socket.on('error',()=>{});socket.on('close',()=>sockets.delete(socket))
  })
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(address,resolve)})
  return Object.freeze({
    begin(prompt,{expectedSessionId,signal}={}){
      if(closed)throw new Error('Hook supervisor closed')
      const details=Object.freeze({prompt,expectedSessionId}),token=host.begin(prompt,{signal}),nonce=fresh()
      if(closed){host.cancel(token);throw new Error('Hook supervisor closed during submission')}
      const row={details,token,closed:false,started:false,submitted:false,stopped:false}
      invocations.set(nonce,row)
      return Object.freeze({env:Object.freeze({MEMORY_GUARD_CODEX_PIPE:address,MEMORY_GUARD_CODEX_INVOCATION:nonce}),
        beforeRead(options={}){check(row);if(!row.started||!row.submitted)throw new Error('Native submission hook unconfirmed');return host.beforeRead({...options,currentSubmission:row.token})},
        verifyModelRequest(request,headers){
          check(row)
          if(!row.started||!row.submitted||!request||request.store!==false||!Array.isArray(request.input)||
              request.previous_response_id!=null||request.conversation!=null||!Array.isArray(headers))throw new Error('Expected full native input')
          const values=name=>headers.filter(value=>Array.isArray(value)&&value.length===2&&String(value[0]).toLowerCase()===name).map(value=>value[1])
          for(const name of ['thread-id','session-id']){
            const entries=values(name)
            if(entries.length!==1||entries[0]!==row.sessionId)throw new Error('Native model session mismatch')
          }
          const metadata=values('x-codex-turn-metadata')
          if(metadata.length!==1)throw new Error('Expected one native turn header')
          const turn=parseUnique(metadata[0])
          if(turn.thread_id!==row.sessionId||turn.session_id!==row.sessionId||turn.turn_id!==row.turnId||turn.root_turn_id!==row.turnId)throw new Error('Native model turn mismatch')
          for(const item of request.input){
            if(!item||typeof item!=='object'||Array.isArray(item)||typeof item.type!=='string'||!item.type||
                ['item_reference','compaction'].includes(item.type))throw new Error('Opaque native history rejected')
            if(item.type==='message'){
              if(!['system','developer','user','assistant'].includes(item.role)||!Array.isArray(item.content)||
                  item.content.some(part=>!part||typeof part!=='object'||Array.isArray(part)||typeof part.type!=='string'))throw new Error('Malformed native message')
            }else if(['user','developer'].includes(item.role))throw new Error('Malformed native role')
          }
          const user=request.input.findLast(value=>value.type==='message'&&value.role==='user')
          if(JSON.stringify(user?.content)!==JSON.stringify([{type:'input_text',text:row.details.prompt}]))throw new Error('Actual model prompt mismatch')
          return true
        },
        token,async recover(){check(row);return host.observe(token)},
        finish(){if(row.closed)return;row.closed=true;invocations.delete(nonce)},
        cancel(){if(row.closed)return;host.cancel(token);row.closed=true;invocations.delete(nonce)}})
    },
    close(){
      if(closing)return closing
      closed=true
      for(const row of invocations.values()){row.closed=true;host.cancel(row.token)}
      invocations.clear()
      for(const socket of sockets)socket.destroy()
      closing=(async()=>{await new Promise(resolve=>server.close(resolve));await Promise.allSettled([...work])})()
      return closing
    },status:()=>Object.freeze({closed,invocations:invocations.size,pending:work.size,connections:sockets.size}),
  })
}

export async function sendCodexOriginalHook(event,{env=process.env,timeoutMs=15000}={}) {
  const address=env.MEMORY_GUARD_CODEX_PIPE,nonce=env.MEMORY_GUARD_CODEX_INVOCATION
  if(typeof address!=='string'||!address||typeof nonce!=='string'||!/^[0-9a-f]{64}$/.test(nonce))throw new Error('Explicit hook supervisor unavailable')
  const data=Buffer.from(JSON.stringify({nonce,event})+'\n')
  if(data.length>limit)throw new Error('Hook frame too large')
  return new Promise((resolve,reject)=>{
    const socket=createConnection(address),timer=setTimeout(()=>{socket.destroy();reject(new Error('Hook supervisor timeout'))},timeoutMs)
    let buffer=Buffer.alloc(0),done=false
    socket.once('connect',()=>socket.write(data))
    socket.on('data',chunk=>{
      buffer=Buffer.concat([buffer,chunk])
      if(buffer.length>limit){socket.destroy();return}
      const end=buffer.indexOf(10)
      if(end<0)return
      try{
        if(end!==buffer.length-1)throw new Error()
        const result=parseUnique(buffer.subarray(0,end).toString('utf8'))
        if(result.ok!==true||!result.result)throw new Error()
        done=true;resolve(result.result)
      }catch{reject(new Error('Hook supervisor rejected event'))}
      finally{clearTimeout(timer);socket.destroy()}
    })
    socket.on('error',()=>{clearTimeout(timer);reject(new Error('Hook supervisor transport unavailable'))})
    socket.on('close',()=>{clearTimeout(timer);if(!done)reject(new Error('Hook supervisor completion unavailable'))})
  })
}

export async function codexOriginalHook(event) {
  if(process.env.HINDSIGHT_DISABLE_HOOKS)throw new Error('Codex original lifecycle disabled')
  return sendCodexOriginalHook(event)
}
