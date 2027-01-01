// A trusted supervisor supplies actual submissions, fixed scope and storage.
// This module installs no hook, endpoint, Context, CLI or owner identity.
import { createHash, randomUUID } from 'node:crypto'
import { isAbsolute } from 'node:path'

const sha = value => createHash('sha256').update(value, 'utf8').digest('hex')
const uuid = value => typeof value === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value)
const string = value => typeof value === 'string' && value.trim() === value && value.length > 0
const clone = value => structuredClone(value)
async function waitFor(promise,signal) {
  signal?.throwIfAborted()
  if(!signal)return promise
  let cancel
  try{return await Promise.race([promise,new Promise((_,reject)=>{
    cancel=()=>reject(new Error('Codex supervisor wait cancelled'))
    signal.addEventListener('abort',cancel,{once:true})
    if(signal.aborted)cancel()
  })])}finally{signal.removeEventListener('abort',cancel)}
}
function synchronous(callback) {
  const value = callback()
  if (value && typeof value.then === 'function') {
    Promise.resolve(value).catch(() => {})
    throw new TypeError('Expected synchronous supervisor policy')
  }
  return value
}

export function createCodexOriginalHost({ binding, isCurrent, approveSession, readTranscript,
  foldTranscript, request, reviewOriginal, onFailure = () => {}, recoverySession, approveRecovery }) {
  if (!binding || Object.keys(binding).sort().join(',') !== 'bank,client,cwd,project,scopeStamp' ||
      binding.client !== 'codex' || !isAbsolute(binding.cwd) ||
      ['bank','project','cwd','scopeStamp'].some(key => !string(binding[key])) ||
      !/^[0-9a-f]{64}$/.test(binding.scopeStamp) ||
      [isCurrent,approveSession,readTranscript,foldTranscript,request,reviewOriginal,onFailure].some(value => typeof value !== 'function')) {
    throw new TypeError('Expected explicit Codex supervisor bindings')
  }
  if((recoverySession!==undefined||approveRecovery!==undefined)&&
      (typeof recoverySession!=='function'||typeof approveRecovery!=='function'))throw new TypeError('Expected both trusted startup recovery policies')
  const fixed = Object.freeze(clone(binding)), submissions = new Map(), turns = new Map(), active = new Set()
  let closed = false, generation = 0
  let recoveryFlight, recoveryAbort
  let recoveryRequired = typeof recoverySession==='function'||typeof approveRecovery==='function'
  const report = code => { try { synchronous(() => onFailure(code)) } catch {} }
  function current(row, signal) {
    const local=()=>!closed&&!signal?.aborted&&!row?.abort.signal.aborted&&(!row||row.generation===generation)
    if(!local())throw new Error('Codex supervisor permission unavailable')
    const allowed=synchronous(() => isCurrent(fixed,row?Object.freeze({submissionId:row.id,sessionId:row.sessionId,
      turnId:row.turnId,promptDigest:row.digest}):null))
    if(allowed!==true||!local())throw new Error('Codex supervisor permission unavailable')
  }
  async function rpc(row, operation, payload, signal) {
    current(row,signal)
    const result = await request(operation, clone(payload), { signal, binding:fixed })
    current(row,signal)
    return result
  }
  function begin(prompt, { signal } = {}) {
    current(null,signal)
    if (typeof prompt !== 'string' || !prompt.trim() || Buffer.byteLength(prompt) > 1048576) throw new TypeError('Expected actual plain-text owner submission')
    const token = Object.freeze({}), abort = new AbortController(), cancel = () => abort.abort()
    signal?.addEventListener('abort',cancel,{once:true})
    const row = { id:randomUUID(),prompt,digest:sha(prompt),generation,abort,token,state:'submitted',
      release:() => signal?.removeEventListener('abort',cancel),sessionId:null,turnId:null,transcript:null,
      prepared:null,qualification:null,observation:null }
    submissions.set(token,row)
    return token
  }
  function get(token, signal) {
    const row = submissions.get(token)
    if (!row) throw new Error('Unknown Codex submission')
    current(row,signal)
    return row
  }
  function payloadFor(row) {
    return { client:'codex',project:fixed.project,bank:fixed.bank,scope_identity:fixed.scopeStamp,
      submission_id:row.id,session_id:row.sessionId,native_turn_id:row.turnId,prompt_digest:row.digest }
  }
  function acceptHook(token, event, { signal } = {}) {
    const row = get(token,signal), snapshot = clone(event)
    if (row.prepared) {
      if (JSON.stringify(snapshot) !== JSON.stringify(row.hook)) throw new Error('Codex hook replay changed')
      return row.prepared
    }
    if (!snapshot || snapshot.hook_event_name !== 'UserPromptSubmit' || snapshot.cwd !== fixed.cwd ||
        snapshot.prompt !== row.prompt || !uuid(snapshot.session_id) || !uuid(snapshot.turn_id) ||
        !string(snapshot.transcript_path) || !isAbsolute(snapshot.transcript_path) ||
        snapshot.agent_id !== undefined || snapshot.agent_type !== undefined || snapshot.parent_thread_id !== undefined ||
        snapshot.parent_session_id !== undefined || snapshot.is_subagent !== undefined) throw new Error('Unverified Codex hook source')
    // This callback must consult the supervisor's own session registry. The
    // absence of agent fields and the event's approval mode grant no rights.
    if (synchronous(() => approveSession(Object.freeze(clone(snapshot)),fixed)) !== true) throw new Error('Codex primary session unavailable')
    current(row,signal)
    const key = JSON.stringify([snapshot.session_id,snapshot.turn_id])
    if (turns.has(key)) throw new Error('Codex turn is already bound to another submission')
    row.sessionId=snapshot.session_id;row.turnId=snapshot.turn_id;row.transcript=snapshot.transcript_path;row.hook=snapshot
    turns.set(key,row)
    const prepareSignal=signal?AbortSignal.any([signal,row.abort.signal]):row.abort.signal
    row.prepared = (async () => {
      const approval = synchronous(() => reviewOriginal(row.prompt,Object.freeze(payloadFor(row)),fixed))
      current(row,prepareSignal)
      const restrictive=approval?.policy?.record===false||approval?.policy?.withdrawn===true||
        approval?.policy?.subagent===true||approval?.policy?.temporary===true
      const result = await rpc(row,restrictive?'excluded':'prepare',{...payloadFor(row),text:row.prompt,approval:clone(approval)},prepareSignal)
      if(result?.submission_id!==row.id||result.native_turn_id!==row.turnId||result.prompt_digest!==row.digest)throw new Error('Codex preparation binding mismatch')
      if(result?.status==='excluded'&&(approval?.policy?.record===false||approval?.policy?.withdrawn===true||
          approval?.policy?.subagent===true||approval?.policy?.temporary===true)){
        row.state='excluded'
        return clone(result)
      }
      if (!['prepared','duplicate'].includes(result?.status) || result.submission_id !== row.id ||
          result.native_turn_id !== row.turnId || result.prompt_digest !== row.digest) throw new Error('Codex preparation unconfirmed')
      row.state='prepared'
      return clone(result)
    })()
    active.add(row.prepared)
    void row.prepared.finally(() => active.delete(row.prepared)).catch(() => { row.state='review';report('codex_preparation_unconfirmed') })
    return row.prepared
  }
  async function qualify(row, signal) {
    current(row,signal)
    if (!row.prepared) throw new Error('Codex original is unprepared')
    await row.prepared
    current(row,signal)
    const rows = await readTranscript(row.transcript, { signal, binding:fixed, sessionId:row.sessionId })
    current(row,signal)
    const folded = await foldTranscript(rows,{ session_id:row.sessionId,cwd:fixed.cwd,turn_id:row.turnId,
      prompt_digest:row.digest,owner_primary:true },{ signal })
    current(row,signal)
    if (folded?.state !== 'consumed' || folded.text !== row.prompt || sha(folded.text) !== row.digest ||
        !uuid(folded.message_id)) throw new Error('Codex original consumption unavailable')
    const result = await rpc(row,'qualify',{...payloadFor(row),observation:clone(folded)},signal)
    if (result?.qualified !== true || result.submission_id !== row.id) throw new Error('Codex qualification unconfirmed')
    row.state='qualified'
    return folded
  }
  function observe(token, { signal } = {}) {
    const row = get(token,signal)
    if (row.observation) return row.observation
    if(row.state==='excluded')return Promise.resolve({status:'excluded',stored:false,submission_id:row.id})
    // Each observation owns one cancellation signal. A later caller can await
    // its result and cannot replace the first caller's operation binding.
    const combined = signal ? AbortSignal.any([signal,row.abort.signal]) : row.abort.signal
    row.qualification = qualify(row,combined)
    void row.qualification.catch(() => {})
    row.observation = (async () => {
      const folded = await row.qualification
      const result = await rpc(row,'observe',{...payloadFor(row),observation:clone(folded)},combined)
      if (result?.stored !== true || result.submission_id !== row.id) throw new Error('Codex original handoff unconfirmed')
      row.state='stored'
      return clone(result)
    })()
    active.add(row.observation)
    const work=row.observation
    void work.finally(() => active.delete(work)).catch(() => {
      row.state='review'
      if(row.observation===work){row.observation=null;row.qualification=null}
      report('codex_observation_unconfirmed')
    })
    return work
  }
  async function beforeRead({ signal,currentSubmission } = {}) {
    current(null,signal)
    if(recoveryRequired)throw new Error('Codex startup recovery remains unconfirmed')
    if(currentSubmission!==undefined)get(currentSubmission,signal)
    // A submitted prompt need not have a hook yet. Once preparation begins,
    // local qualification must complete before current evidence can be read.
    for (const row of submissions.values()) {
      if (row.token===currentSubmission || !row.prepared || ['stored','excluded'].includes(row.state)) continue
      // Cancellation can race actual native consumption. A prepared original
      // without a confirmed local review remains a read barrier after cancel.
      current(row,signal)
      if (!row.qualification) throw new Error('Codex consumed original review is pending')
      await waitFor(row.qualification,signal)
      current(row,signal)
    }
    current(null,signal)
  }
  function cancel(token) {
    const row = submissions.get(token)
    if (!row) return
    row.abort.abort();row.release()
    if(!['stored','excluded'].includes(row.state))row.state='cancelled'
  }
  function recoverPending({ signal } = {}) {
    current(null,signal)
    if(typeof recoverySession!=='function'||typeof approveRecovery!=='function')throw new TypeError('Expected trusted startup recovery registry')
    if(recoveryFlight)throw new Error('Codex startup recovery already active')
    recoveryRequired=true
    const abort=new AbortController(),cancel=()=>abort.abort()
    recoveryAbort=abort
    signal?.addEventListener('abort',cancel,{once:true})
    const live=()=>current(null,abort.signal)
    const work=Promise.resolve().then(async()=>{
      live()
      const discovered=await rpc(null,'pending',{},abort.signal)
      if(discovered?.status!=='ok'||!Array.isArray(discovered.items))throw new Error('Codex preparation discovery unconfirmed')
      const ids=new Set(),keys=new Set(),items=clone(discovered.items)
      for(const admission of items){
        if(!admission||Object.keys(admission).sort().join(',')!=='bank,client,native_turn_id,project,prompt_digest,scope_identity,session_id,submission_id'||
            admission.client!=='codex'||admission.project!==fixed.project||admission.bank!==fixed.bank||admission.scope_identity!==fixed.scopeStamp||
            !uuid(admission.submission_id)||!uuid(admission.session_id)||!uuid(admission.native_turn_id)||!/^[0-9a-f]{64}$/.test(admission.prompt_digest))throw new Error('Codex recovery descriptor mismatch')
        const key=JSON.stringify([admission.session_id,admission.native_turn_id])
        if(ids.has(admission.submission_id)||keys.has(key))throw new Error('Duplicate Codex recovery descriptor')
        ids.add(admission.submission_id);keys.add(key)
      }
      const outcomes=[]
      for(const admission of items){
        live()
        const session=synchronous(()=>recoverySession(Object.freeze(clone(admission)),fixed))
        if(!session||Object.keys(session).sort().join(',')!=='cwd,session_id,transcript_path'||session.session_id!==admission.session_id||
            session.cwd!==fixed.cwd||!string(session.transcript_path)||!isAbsolute(session.transcript_path))throw new Error('Trusted Codex recovery session unavailable')
        const registration=Object.freeze(clone(session))
        const authorized=()=>{
          live()
          if(synchronous(()=>approveRecovery(Object.freeze(clone(admission)),registration,fixed))!==true)throw new Error('Codex recovery authorization unavailable')
          live()
        }
        authorized()
        const key=JSON.stringify([admission.session_id,admission.native_turn_id]),previous=turns.get(key)
        if(previous){
          if(previous.id!==admission.submission_id||previous.digest!==admission.prompt_digest)throw new Error('Conflicting Codex recovery admission')
          // Existing live submissions keep their original cancellation state.
          // Only a newly constructed host can re-admit a cancelled preparation.
          current(previous,abort.signal)
        }
        const rows=await readTranscript(registration.transcript_path,{signal:abort.signal,binding:fixed,sessionId:admission.session_id})
        authorized()
        const folded=await foldTranscript(rows,{session_id:admission.session_id,cwd:fixed.cwd,turn_id:admission.native_turn_id,
          prompt_digest:admission.prompt_digest,owner_primary:true},{signal:abort.signal})
        authorized()
        if(folded?.state!=='consumed'||typeof folded.text!=='string'||sha(folded.text)!==admission.prompt_digest||!uuid(folded.message_id))throw new Error('Recovered Codex consumption unconfirmed')
        const token=Object.freeze({}),row=previous??{id:admission.submission_id,prompt:folded.text,digest:admission.prompt_digest,generation,
          abort:new AbortController(),token,state:'recovered',release(){},sessionId:admission.session_id,turnId:admission.native_turn_id,
          transcript:registration.transcript_path,prepared:Promise.resolve({status:'recovered'}),qualification:null,observation:null}
        if(!previous){submissions.set(token,row);turns.set(key,row)}
        const check=()=>{authorized();current(row,abort.signal)}
        check()
        const qualifyWork=(async()=>{
          const result=await rpc(row,'qualify',{...admission,observation:clone(folded)},abort.signal)
          check()
          if(result?.qualified!==true||result.submission_id!==row.id)throw new Error('Recovered Codex qualification unconfirmed')
          row.state='qualified';return folded
        })()
        row.qualification=qualifyWork;void qualifyWork.catch(()=>{})
        await qualifyWork;check()
        // Observe delegates to the existing durable outbox. Its review/stored
        // states reconcile independently and never opt into retry_absent.
        const result=await rpc(row,'observe',{...admission,observation:clone(folded)},abort.signal)
        check()
        if(result?.stored!==true||result.submission_id!==row.id)throw new Error('Recovered Codex handoff unconfirmed')
        row.state='stored';row.observation=Promise.resolve(clone(result))
        outcomes.push({submission_id:row.id,session_id:row.sessionId,native_turn_id:row.turnId,status:result.status,stored:true})
      }
      live();recoveryRequired=false
      return outcomes
    })
    recoveryFlight=work;active.add(work)
    void work.finally(()=>{active.delete(work);signal?.removeEventListener('abort',cancel);if(recoveryFlight===work){recoveryFlight=null;recoveryAbort=null}})
      .catch(()=>report('codex_startup_recovery_unconfirmed'))
    return work
  }
  async function close() {
    if (!closed) {
      closed=true;generation++
      recoveryAbort?.abort()
      for (const row of submissions.values()) { row.abort.abort();row.release() }
    }
    await Promise.allSettled([...active])
  }
  return Object.freeze({ begin,acceptHook,observe,beforeRead,cancel,close,recoverPending,
    status:() => Object.freeze({ closed,pending:active.size,recoveryRequired,submissions:[...submissions.values()].map(row=>
      Object.freeze({ submissionId:row.id,sessionId:row.sessionId,turnId:row.turnId,state:row.state })) }) })
}
