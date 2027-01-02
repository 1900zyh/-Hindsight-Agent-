import { testSocketEnv, testWorkerFile } from './windows_test_sockets.mjs'
// Two real primary SDK sessions share one staged public controller and worker.
// The resumed A Agent retains A's original session ID. All data is synthetic.
import assert from 'node:assert/strict'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { Socket } from 'node:net'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'

const [root, upstream, sdk, repo, projectA, projectB, workerConfigFile] = process.argv.slice(2)
assert.equal(process.argv.length, 9)
const initialEnv = process.env, initialCwd = process.cwd()
const oldFetch = globalThis.fetch, oldConnect = Socket.prototype.connect
const receipt = { synthetic: true, providers: 'scripted', realModelCalls: 0, networkAttempts: 0,
  scriptedCalls: 0, status: 'running', actualCommands: false, sameController: false,
  memoryFailures: { a: [], b: [] }, actualUsers: [], publicLogs: {}, stages: {}, versions: {} }
const text = value => [{ type: 'text', text: value }]
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })
const pending = new Map(), handles = [], holds = [], lifecycles = []
let serial = 0, ctx, controllerPlugin, complete = false; const allProjectHosts=[]
function emit(value) { process.stdout.write(JSON.stringify(value) + '\n') }
function rejectPending() {
  for (const row of pending.values()) { clearTimeout(row.timer); row.reject(new Error('Parent channel unavailable')) }
  pending.clear()
}
lines.on('line', line => {
  try {
    const value = JSON.parse(line), row = pending.get(value.id)
    if (!row || value.type !== 'storage-result' || !value.result) throw new Error()
    pending.delete(value.id); clearTimeout(row.timer); row.resolve(value.result)
  } catch { rejectPending() }
})
lines.on('close', () => { if (!complete) rejectPending() })
function request(slot, operation, payload, { signal } = {}) {
  if (signal?.aborted) return Promise.reject(new Error('Memory operation cancelled'))
  const id = ++serial
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { pending.delete(id); reject(new Error('Storage response timed out')) }, 30000)
    pending.set(id, { resolve, reject, timer })
    emit({ type: 'storage', id, slot, operation, payload })
  }).then(result => { signal?.throwIfAborted(); return result })
}
try {
  const cwdA = join(root, 'checkout-a'), cwdB = cwdA, home = join(root, 'home')
  for (const path of [cwdA, cwdB, home]) mkdirSync(path, { recursive: true })
  const config = join(home, 'synthetic.json')
  process.chdir(root)
  process.env={...testSocketEnv({}), SYSTEMROOT: initialEnv.SYSTEMROOT, WINDIR: initialEnv.WINDIR, PATH: initialEnv.PATH,
    HOME: home, USERPROFILE: home, APPDATA: home, LOCALAPPDATA: home, TEMP: root, TMP: root, TMPDIR: root,
    HINDSIGHT_CONFIG: config, MEMORY_GUARD_HOME: home, MEMORY_GUARD_ENABLED: '1' }
  globalThis.fetch = Socket.prototype.connect = () => { receipt.networkAttempts++; throw new Error('Fixture network prohibited') }
  const load = name => import(pathToFileURL(join(repo, 'memory_guard/bridge', name + '.mjs')).href)
  const { identity } = await load('identity')
  const { stageHostCopy: stage } = await load('stage')
  const { stageDshController } = await load('dsh_controller_stage')
  const { createDshLifecycle } = await load('dsh_lifecycle')
  const { foldPreparedMessage } = await load('dsh_recovery')
  const stampA = identity('dsh', projectA, cwdA), stampB = identity('dsh', projectB, cwdB)
  writeFileSync(config, JSON.stringify({ autoInject: 'recall', sessionContext: [],
    mapPathToBank: { [cwdA]: projectA, [cwdB]: projectB },
    harnesses: { dsh: { memoryGuardIdentities: { [projectA]: stampA, [projectB]: stampB } } } }))
  stage(upstream, join(root, 'plugin'))
  const staged = stageDshController(join(sdk, 'dsh-api-session-controller'), join(root, 'controller.mjs'))
  receipt.controllerSourceSha256 = staged.sourceSha256
  receipt.controllerDependencies = staged.dependencies
  receipt.controllerStagedSha256 = staged.stagedSha256
  const services = ['dsh-session-persistence-jsonl', 'dsh-session-data-persisted', 'dsh-session-store',
    'dsh-session-projection', 'dsh-session-query', 'dsh-agent', 'dsh-system-prompt', 'dsh-tools',
    'dsh-tool-registry-native', 'dsh-agent-loop']
  const modules = {}
  for (const name of ['cordis', ...services]) {
    receipt.versions[name] = JSON.parse(readFileSync(join(sdk, name, 'package.json'), 'utf8')).version
    modules[name] = await import(pathToFileURL(join(sdk, name, 'lib/index.js')).href)
  }
  ctx = new modules.cordis.Context()
  ctx.provide('llm', { async prepareCall(selection) { return { config: selection, adapterDefaults: {},
    async *stream({ messages }) {
      assert.ok(messages.some(row => row.source?.kind === 'user'))
      receipt.scriptedCalls++; receipt.inputs ??= []; receipt.inputs.push(structuredClone(messages))
      yield { type: 'block-start', index: 0, blockType: 'text' }
      yield { type: 'text-delta', index: 0, text: 'scripted-ok' }
      yield { type: 'block-end', index: 0, block: text('scripted-ok')[0] }
      yield { type: 'finish', reason: { kind: 'stop' } }
    } } } })
  for (const name of services) {
    const module = modules[name]
    await ctx.plugin(module.default ?? module, name === 'dsh-session-persistence-jsonl' ?
      { root: join(root, 'sessions'), compression: 'none' } : name === 'dsh-tool-registry-native' ? { allow: [] } : {}).await()
  }
  ctx.provide('attachments', { imageLimits: { maxImageBytes: 1048576, maxImagesPerMessage: 1, maxMessageImageBytes: 1048576, maxImagePixels: 1048576, maxImageDimension: 1024, mediaTypes: ['image/png'] }, admitPromptContent: async content => content })
  ctx.provide('fileUploads', { registerAgentResolver() { return () => {} }, retirePrompt() {},
    bindPrompt() { return { commit() {}, [Symbol.dispose]() {} } } })
  ctx.provide('agentDefaultModel', { currentSelection: () => ({ provider: 'fixture', model: 'scripted' }) })
  ctx.provide('remoteAccess', { allows: () => true })
  ctx.provide('typert', { resources: { register() {} }, lookups: { configure() {} }, contexts: { configureHost() {} } })
  ctx.provide('typertGateway', {})
  ctx.provide('workspaceRegistry', { archivedSessionIds: [] })
  ctx.on('agent/error', ({ error }) => { process.stderr.write((error?.stack ?? 'Agent error') + '\n'); receipt.agentError = true })
  ctx.on('session/event', (session, event) => {
    if (event.type === 'user/message' && event.data.source.kind === 'user') receipt.actualUsers.push({
      sessionId: session.id, messageId: event.data.id, requestId: event.data.source.rpcId, seq: event.seq,
      source: structuredClone(event.data.source),
      text: event.data.content.map(part => part.text).join('\n') })
  })
  const { apply } = await import(pathToFileURL(join(root, 'plugin/dist/dsh.js')).href)
  const officialReadPlugin = { name: 'hindsight', apply }
  const { SessionController } = await import(pathToFileURL(staged.output).href)
  controllerPlugin = ctx.plugin(SessionController, {})
  await controllerPlugin.await()
  const controller = ctx.sessionController
  receipt.actualCommands = controller.commands.constructor.name === 'SessionCommandController'
  const owner = ctx.extend({ invocation: { peer: { principal: { kind: 'owner' } } } })
  receipt.agentDisposedEvents = []
  ctx.on('agent/disposed', event => { receipt.agentDisposedEvents.push(event.agent.id) })
  async function hold(agent) {
    const entered = Promise.withResolvers(), release = Promise.withResolvers()
    const work = agent.runMaintenance(async () => { entered.resolve(); await release.promise })
    const row = { release, work }; holds.push(row); await entered.promise; return row
  }

  const { Loader } = await import(pathToFileURL(join(sdk, 'cordis-plugin-loader/lib/index.js')).href)
  const { Include } = await import(pathToFileURL(join(sdk, 'cordis-plugin-include/lib/index.js')).href)

  const workerConfig=JSON.parse(readFileSync(workerConfigFile,'utf8'))
  assert.equal(projectA,projectB)
  const hostModule=workerConfig.hostModule??join(repo,'memory_guard/bridge/dsh_project_host.mjs')
  const {createDshProjectHost}=await import(pathToFileURL(hostModule).href)
  const seen=[],closedCapabilities=[],rpc=[],pairs=new Map(),capabilities=new Map()
  receipt.storageRpc=rpc;receipt.seen=seen
  let pairSequence=0,closedPairs=0,permissionChecks=0,timeoutNextContext=false
  let loaded,loadedContext,activePolicy=true
  const preexisting=await ctx.agents.create({meta:{cwd:cwdA},agentOptions:{provider:'fixture',model:'scripted'}})
  handles.push(preexisting)
  const canonical=value=>value?.[Symbol.for('cordis.original')]??value
  const originalServices={agents:canonical(ctx.agents),sessions:canonical(ctx.sessions),controller:canonical(controller)}
  receipt.ownerPrompts=[]
  receipt.preparations=[]
  receipt.observedOriginals=[]
  async function waitForStoredOriginals(expected) {
    const deadline=Date.now()+10000
    while(!expected.every(({sessionId,requestId})=>receipt.observedOriginals.some(row=>
      row.sessionId===sessionId&&row.requestId===requestId&&row.result.stored===true))) {
      if(Date.now()>=deadline)throw new Error('Actual original storage receipt unavailable')
      await new Promise(resolve=>setTimeout(resolve,5))
    }
  }
  async function ownerPrompt(requestValue,signal) {
    assert.equal(owner.sessionController.ctx.invocation.peer.principal.kind,'owner')
    const row={request:structuredClone(requestValue),ownerInvocationFixture:true,
      controllerReused:canonical(owner.sessionController)===originalServices.controller}
    receipt.ownerPrompts.push(row)
    const result=await owner.sessionController.prompt(requestValue,signal)
    row.result=structuredClone(result)
    return result
  }
  async function snapshotPublicLog(label,agent) {
    assert.equal(await ctx.sessions.flush(agent.session),true)
    const handle=await ctx.sessionPersistence.open(agent.id,'read')
    try {
      const read=await handle.read()
      const log=structuredClone({header:handle.header,inheritedEventCount:handle.inheritedEventCount,
        eventState:read.eventState,events:read.events})
      assert.equal(log.header.id,agent.id)
      assert.equal(log.header.cwd,agent.session.header.cwd)
      assert.equal(log.inheritedEventCount,0)
      assert.equal(log.events.length,agent.session.seq)
      assert.ok(log.events.every((event,index)=>event.seq===index))
      const users=log.events.filter(event=>event.type==='user/message'&&event.data.source.kind==='user')
        .map(event=>({seq:event.seq,messageId:event.data.id,requestId:event.data.source.rpcId,
          source:event.data.source,text:event.data.content.map(part=>part.text??'').join('\n')}))
      const expected=receipt.actualUsers.filter(row=>row.sessionId===agent.id)
      assert.deepEqual(users.map(row=>row.messageId),expected.map(row=>row.messageId))
      for(const row of users) {
        const calls=receipt.ownerPrompts.filter(call=>call.request.sessionId===agent.id&&call.request.requestId===row.requestId)
        assert.equal(calls.length,row.requestId==='cold55'?2:1)
        for(const call of calls){
          assert.deepEqual(call.result,{accepted:true})
          assert.equal(call.controllerReused,true)
        }
        assert.equal(row.source.principal,undefined)
      }
      const preparations=receipt.preparations.filter(row=>row.admission.session_id===agent.id)
      const consumed=preparations.map(payload=>{
        const folded=foldPreparedMessage(log,{...payload.admission,source_version:payload.source.version,
          message_digest:payload.message_digest})
        assert.equal(folded.state,'consumed')
        return {requestId:payload.admission.request_id,messageId:payload.admission.message_id,
          turnId:payload.source.turn_id,state:folded.state,sequence:folded.sequence}
      })
      receipt.publicLogs[label]={sessionId:agent.id,project:projectA,scopeStamp:identity('dsh',projectA,log.header.cwd),
        complete:true,readAccess:'read',users,consumed,...log}
    } finally { await handle.close() }
  }
  const workerRoot=join(root,'actual-worker');mkdirSync(workerRoot,{recursive:true})
  const env=testSocketEnv({})
  for(const key of ['SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC'])if(initialEnv[key])env[key]=initialEnv[key]
  for(const key of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'])env[key]=workerRoot
  const manifest=join(workerRoot,'trusted-sources.json')
  writeFileSync(manifest,JSON.stringify({format:'trusted-dsh-source-manifest-v1',
    binding:{client:'dsh',project:projectA,bank:projectA,scope_identity:stampA},
    mappings:[{event_id:'trusted-initial',original:'driver / version = 6',revision:'v1',
      claim:{subject:'driver',attribute:'version'},value:'6',fact_text:workerConfig.autoReview?'':'The driver version is 6.',action:'fact',expected:0},
      {event_id:'trusted-correction',original:'之前driver版本记错了，正确是7。',revision:'v1',
      claim:{subject:'driver',attribute:'version'},value:'7',fact_text:workerConfig.autoReview?'':'The driver version is 7.',action:'correct',expected:1}]}))
  const projectHost=createDshProjectHost({readPlugin:officialReadPlugin,identity,
    projects:[{project:projectA,bank:projectA,cwd:cwdA,scopeStamp:stampA,worker:{
      pythonExecutable:workerConfig.pythonExecutable,workerFile:workerConfig.workerFile,
      bootstrap:workerConfig.bootstrap,cwd:workerRoot,env,timeoutMs:15000,
      options:{root:workerRoot,gateway_home:home,manifest,engine_factory:workerConfig.engineFactory,engine_options:workerConfig.options,...(workerConfig.autoReview?{source_review_factory:workerConfig.reviewFactory,source_review_options:{}}:{}),...(workerConfig.progress?{progress_binding:{event_id:'trusted-correction',query:'查看本次更正进度',branch:''}}:{})}}}],
    isPrimary(agent){return activePolicy&&agent.session.header.cwd===cwdA&&!agent.session.header.parentSession},
    isCurrent(binding){
      permissionChecks++
      return activePolicy&&canonical(ctx.agents.get(binding.sessionId))===canonical(binding.agent)&&
        canonical(binding.controller)===originalServices.controller
    },
    isAuthorized(admission,binding){return activePolicy&&admission.session_id===binding.sessionId&&admission.scope_identity===binding.scopeStamp},
    isReadAuthorized({call},binding){return activePolicy&&canonical(call.agent)===canonical(binding.agent)},
    reviewOriginal(value){
      const record=value.content.some(part=>/^driver \/ version = [67]$/.test(part.text??'')||part.text==='之前driver版本记错了，正确是7。')
      return {policy:{record,withdrawn:false,subagent:false,temporary:false,project_only:false,quoted:false,chunked:false,sensitive:[]},
        provenance:{version:'v1',context:'',sources:[]},topic:null}
    },
    onFailure(code){receipt.pluginFailures??=[];receipt.pluginFailures.push(code)},
    onLoaded(value){
      loaded=value;loadedContext=value.context
      assert.equal(canonical(value.context.agents),originalServices.agents)
      assert.equal(canonical(value.context.sessions),originalServices.sessions)
      assert.equal(canonical(value.context.sessionController),originalServices.controller)
      receipt.existingContextReused=true
    },
  })
  allProjectHosts.push(projectHost)
  const projectWorkerState=()=>{
    const state=projectHost.status()
    assert.equal(state.workers.length,1)
    return state.workers[0]
  }
  // This wrapper observes real host calls and injects one explicit timeout.
  // Worker creation, channels, authorization and opaque pairs stay in the host.
  ctx.provide('memoryGuardHost',{...projectHost,
    async openSession(options){
      const capability=await projectHost.openSession(options)
      const sessionId=options.agent.id
      seen.push({session:sessionId,source:options.source,enrollment:seen.length+1})
      if(workerConfig.progress)capabilities.set(sessionId,capability)
      let capabilityClosed=false
      return {...capability,
        async request(operation,payload,details){
          rpc.push({session:sessionId,operation,request:payload.admission?.request_id})
          if(operation==='prepare')receipt.preparations.push(structuredClone(payload))
          const result=await capability.request(operation,payload,details)
          if(operation==='observe')receipt.observedOriginals.push({sessionId,
            requestId:payload.admission?.request_id,messageId:payload.admission?.message_id,
            turnId:payload.turn_id,sourceVersion:payload.source_version,result:structuredClone(result)})
          return result
        },
        async read(scope,operation,query,details){
          const {signal,pair}=details
          if(operation==='context'){
            assert.equal(pairs.has(pair),false)
            pairs.set(pair,{id:++pairSequence,session:sessionId})
          }
          const descriptor=pairs.get(pair)
          assert.equal(descriptor.session,sessionId)
          rpc.push({session:sessionId,operation:'read-'+operation,pair:descriptor.id})
          if(operation==='context'&&timeoutNextContext){
            timeoutNextContext=false
            await new Promise((_,reject)=>{
              signal.addEventListener('abort',()=>reject(new Error('Explicit synthetic timeout cancelled')),{once:true})
              signal.throwIfAborted()
            })
          }
          return capability.read(scope,operation,query,details)
        },
        onPairClosed(execution){
          if(pairs.delete(execution.pair))closedPairs++
          return capability.onPairClosed(execution)
        },
        async close(){
          if(capabilityClosed)return
          capabilityClosed=true
          await capability.close()
          closedCapabilities.push(sessionId)
        },
      }
    },
  })
  const loaderHandle=ctx.plugin(Loader,{baseUrl:pathToFileURL(root+'/').href})
  await loaderHandle.await()
  const profile=join(root,'isolated-profile.json')
  const pluginFile=join(repo,'memory_guard/bridge/dsh_plugin.mjs')
  writeFileSync(profile,JSON.stringify([{id:'memory-guard-test',name:pluginFile}]))
  let includeHandle=ctx.plugin(Include,{path:profile})
  await includeHandle.await()
  await ctx.loader.await()
  for(let n=0;n<1500&&!loaded;n++) await new Promise(resolve=>setTimeout(resolve,10))
  assert.equal(loaded?.plugin,'hindsight-memory-guard')
  assert.equal(seen.length,1)
  assert.equal(seen[0].session,preexisting.agent.id)
  const created=await owner.sessionController.create({cwd:cwdB})
  const agentB=ctx.agents.get(created.sessionId)
  assert.ok(agentB)
  assert.equal(seen.length,2)
  assert.equal(seen[1].session,agentB.id)
  function evidenceValue(message){
    const rows=message.content[0].text.split(String.fromCharCode(10))
    const values=rows.flatMap(line=>{try{const value=JSON.parse(line);return typeof value?.值==='string'?[value.值]:[]}catch{return []}})
    assert.equal(values.length,1)
    return values[0]
  }
  async function submit(agent,requestId,body) {
    assert.deepEqual(await ownerPrompt({sessionId:agent.id,requestId,mode:'queue',content:text(body),clientTimeZone:'UTC'},new AbortController().signal),{accepted:true})
    await agent.whenIdle()
    await ctx.sessions.flush(agent.session)
  }
  await submit(preexisting.agent,'initial68','driver / version = 6')
  await waitForStoredOriginals([{sessionId:preexisting.agent.id,requestId:'initial68'}])
  await submit(preexisting.agent,'query68','driver 当前版本号是多少？')
  const first=evidenceValue(receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall'))
  assert.equal(first,'6')
  await submit(preexisting.agent,'correct68','之前driver版本记错了，正确是7。')
  await waitForStoredOriginals([{sessionId:preexisting.agent.id,requestId:'correct68'}])
  await submit(preexisting.agent,'same68','driver 当前版本号是多少？')
  const same=evidenceValue(receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall'))
  await submit(agentB,'new68','driver 当前版本号是多少？')
  const fresh=evidenceValue(receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall'))
  assert.equal(same,'7');assert.equal(fresh,'7')
  if(workerConfig.progress){
    const {createCorrectionProgressCommand}=await load('correction_progress_command')
    const command=createCorrectionProgressCommand({capability:capabilities.get(agentB.id),
      scope:{client:'dsh',project:projectA,home,branch:'',zone:''},query:'查看本次更正进度',
      call:{agent:agentB},isCurrent:()=>activePolicy&&canonical(ctx.agents.get(agentB.id))===canonical(agentB)})
    const before=await request('a','snapshot-local',{})
    const modelCount=receipt.scriptedCalls
    const displayed=await command.read()
    assert.equal(displayed.status,'ok')
    assert.equal(displayed.progress.更正已保存,true)
    assert.equal(displayed.progress.旧结论已停用,true)
    assert.equal(displayed.progress.关联页面,1)
    assert.equal(displayed.progress.本地回读通过,0)
    assert.ok(displayed.progress.原因.length)
    assert.ok(displayed.text.includes('关联页面本地核验 0/1'))
    assert.equal(receipt.scriptedCalls,modelCount)
    const after=await request('a','snapshot-local',{})
    assert.deepEqual(after,before)
    receipt.progressEntry={...displayed,queryModelCalls:receipt.scriptedCalls-modelCount,queryStorageUnchanged:true,
      sdkModelCountBefore:modelCount,sdkModelCountAfter:receipt.scriptedCalls,storageBefore:before,storageAfter:after}
    emit({type:'progress-display',text:displayed.text})
  }
  const deleted=await request('a','delete-current',{})
  assert.equal(deleted.deleted,true)
  await submit(agentB,'removed68','driver 当前版本号是多少？')
  const missing=receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall').content[0].text
  assert.match(missing,/待核验/);assert.doesNotMatch(missing,/"值"/)
  const previous=rpc.length
  activePolicy=false
  await submit(agentB,'revoked68','driver / version = 6')
  await new Promise(resolve=>setTimeout(resolve,30))
  assert.equal(rpc.length,previous)
  const revoked=receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall').content[0].text
  assert.match(revoked,/查询失败|读取受限/);assert.doesNotMatch(revoked,/\"值\"/)
  receipt.factoryValues=[first,same,fresh]
  receipt.deletedSourceUnknown=true;receipt.revokedNoRpc=true
  receipt.sharedWorkerPid=projectWorkerState().pid
  await projectHost.close()
  receipt.closedFactory=JSON.parse(readFileSync(join(workerRoot,'factory-close.json'),'utf8'))
  assert.equal(receipt.closedFactory.production_installed,false)
  assert.equal(receipt.closedFactory.closed,true)
  assert.equal(receipt.closedFactory.revision,2)
  assert.equal(receipt.closedFactory.source_review.attempts,workerConfig.autoReview?2:0)
  if(workerConfig.autoReview)assert.ok(receipt.closedFactory.source_review.cache_hits>0)
  receipt.status='passed'
  await includeHandle.dispose();await loaderHandle.dispose()
} catch(error) { receipt.status='failed';receipt.error=String(error?.stack??error);process.stderr.write(receipt.error+'\n');process.exitCode=1 }
finally {
  await Promise.allSettled(allProjectHosts.map(host=>host.close()))
  receipt.projectHostFinalStates=allProjectHosts.map(host=>host.status())
  for(const row of holds) row.release.resolve()
  await Promise.allSettled(holds.map(row=>row.work))
  if(controllerPlugin) await controllerPlugin.dispose()
  for(const handle of handles) await handle.dispose()
  if(ctx) await ctx.fiber.dispose()
  process.chdir(initialCwd);process.env=initialEnv
  globalThis.fetch=oldFetch;Socket.prototype.connect=oldConnect
  complete=true;rejectPending();lines.close();process.stdin.pause()
  emit({type:'done',receipt})
}
