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
  const projectHost=createDshProjectHost({readPlugin:officialReadPlugin,identity,
    projects:[{project:projectA,bank:projectA,cwd:cwdA,scopeStamp:stampA,worker:{
      pythonExecutable:workerConfig.pythonExecutable,workerFile:workerConfig.workerFile,
      bootstrap:workerConfig.bootstrap,cwd:workerRoot,env,timeoutMs:15000,
      options:{...workerConfig.options,root:workerRoot,repository:workerConfig.repository??repo,cwd:cwdA,gateway_home:home}}}],
    isPrimary(agent){return activePolicy&&agent.session.header.cwd===cwdA&&!agent.session.header.parentSession},
    isCurrent(binding){
      permissionChecks++
      return activePolicy&&canonical(ctx.agents.get(binding.sessionId))===canonical(binding.agent)&&
        canonical(binding.controller)===originalServices.controller
    },
    isAuthorized(admission,binding){return activePolicy&&admission.session_id===binding.sessionId&&admission.scope_identity===binding.scopeStamp},
    isReadAuthorized({call},binding){return activePolicy&&canonical(call.agent)===canonical(binding.agent)},
    reviewOriginal(value){
      const record=value.content.some(part=>/^driver \/ version = [67]$/.test(part.text??'')||part.text==='之前driver版本记错了，正确是7。'||part.text==='之前driver版本记错了，正确是8。')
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
      capabilities.set(sessionId,capability)
      seen.push({session:sessionId,source:options.source,enrollment:seen.length+1})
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
    assert.ok(values.length<=1)
    return values[0]??'unknown'
  }
  async function submit(agent,requestId,body) {
    assert.deepEqual(await ownerPrompt({sessionId:agent.id,requestId,mode:'queue',content:text(body),clientTimeZone:'UTC'},new AbortController().signal),{accepted:true})
    await agent.whenIdle()
    await ctx.sessions.flush(agent.session)
  }
  await submit(preexisting.agent,'same55','driver / version = 6')
  await waitForStoredOriginals([{sessionId:preexisting.agent.id,requestId:'same55'}])
  await submit(agentB,'same55','driver / version = 6')
  await new Promise(resolve=>setTimeout(resolve,50))
  assert.ok(rpc.some(row=>row.session===preexisting.agent.id&&row.operation==='prepare'))
  assert.ok(rpc.some(row=>row.session===agentB.id&&row.operation==='prepare'))
  for(const agent of [preexisting.agent,agentB]) {
    assert.ok(rpc.some(row=>row.session===agent.id&&row.operation==='read-context'))
    assert.ok(rpc.some(row=>row.session===agent.id&&row.operation==='read-revision'))
  }
  await submit(preexisting.agent,'query655','driver 当前版本号是多少？')
  const input6=receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall')
  assert.equal(evidenceValue(input6),'6')
  const oldId=preexisting.agent.id
  await waitForStoredOriginals([{sessionId:oldId,requestId:'same55'},{sessionId:agentB.id,requestId:'same55'}])
  await snapshotPublicLog('a_before_disposal',preexisting.agent)
  await preexisting.dispose()
  await new Promise(resolve=>setTimeout(resolve,20))
  assert.ok(closedCapabilities.includes(oldId))
  assert.ok(ctx.agents.get(agentB.id))
  // A cold owner prompt must resume and enroll through the retained real
  // invocation. The test does not call agents.resume or bind a lifecycle.
  const coldRequest={sessionId:oldId,requestId:'cold55',mode:'queue',content:text('之前driver版本记错了，正确是7。')}
  const coldResults=await Promise.all([ownerPrompt(structuredClone(coldRequest),new AbortController().signal),
    ownerPrompt(structuredClone(coldRequest),new AbortController().signal)])
  assert.deepEqual(coldResults,[{accepted:true},{accepted:true}])
  const resumed=ctx.agents.get(oldId)
  assert.ok(resumed);assert.notEqual(resumed,preexisting.agent)
  await resumed.whenIdle();await ctx.sessions.flush(resumed.session)
  await new Promise(resolve=>setTimeout(resolve,50))
  assert.equal(seen.filter(row=>row.session===oldId).length,2)
  assert.ok(rpc.some(row=>row.session===oldId&&row.operation==='prepare'&&row.request==='cold55'))
  receipt.coldConcurrentRetry={results:coldResults,requestId:'cold55',
    preparedOriginals:receipt.preparations.filter(row=>row.admission.request_id==='cold55').length,
    actualMessages:receipt.actualUsers.filter(row=>row.requestId==='cold55').length}
  assert.equal(receipt.coldConcurrentRetry.preparedOriginals,1)
  assert.equal(receipt.coldConcurrentRetry.actualMessages,1)
  await submit(resumed,'query755','driver 当前版本号是多少？')
  const input7=receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall')
  assert.equal(evidenceValue(input7),'7')
  await waitForStoredOriginals([{sessionId:oldId,requestId:'cold55'}])
  assert.equal(pairs.size,0)
  const {createCorrectionProgressCommand}=await load('correction_progress_command')
  async function progressRead(label,expected){
  const progressCommand=createCorrectionProgressCommand({capability:capabilities.get(agentB.id),
    scope:{client:'dsh',project:projectA,home,branch:'',zone:''},query:'查看当前更正进度',
    call:{agent:agentB},isCurrent:()=>activePolicy&&canonical(ctx.agents.get(agentB.id))===canonical(agentB)})

    // Finish earlier retain metadata traces before the read-only comparison.
    await capabilities.get(agentB.id).request('status',{}, {signal:new AbortController().signal})
    const before=await request('fixture','snapshot-progress74',{})
    const modelBefore=receipt.scriptedCalls
    const value=await progressCommand.read()
    assert.equal(value.status,expected)
    if(expected==='ok'){
      assert.equal(value.progress.更正已保存,true)
      assert.equal(value.progress.旧结论已停用,true)
      assert.equal(value.progress.关联页面,1)
      assert.equal(value.progress.本地回读通过,0)
      assert.equal(value.progress.允许执行,false)
      assert.match(value.text,/关联页面本地核验 0\/1/)
    }else assert.equal(value.progress,null)
    const after=await request('fixture','snapshot-progress74',{})
    assert.deepEqual(after,before)
    assert.equal(receipt.scriptedCalls,modelBefore)
    receipt.latestProgressReads??=[]
    receipt.latestProgressReads.push({label,result:value,before,after,sdkModelBefore:modelBefore,sdkModelAfter:receipt.scriptedCalls})
  }
  await progressRead('first-correction','ok')
  await submit(agentB,'sibling-current755','driver 当前版本号是多少？')
  const sibling7=receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall')
  assert.equal(evidenceValue(sibling7),'7')
  timeoutNextContext=true
  const priorEnrollments=seen.length
  await submit(agentB,'timeout55','driver 当前版本号是多少？')
  assert.match(receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall').content[0].text,/本端项目记忆查询超时/)
  await submit(agentB,'reauthorized55','driver 当前版本号是多少？')
  assert.equal(evidenceValue(receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall')),'7')
  assert.equal(seen.length,priorEnrollments+1)
  receipt.timeoutClosedAndOwnerReauthorized=true
  const workerPidBefore=projectWorkerState().pid
  assert.equal(projectHost.status().workers.length,1)
  assert.equal(projectWorkerState().state,'running')
  const countBeforeUnload=rpc.length
  const busyAtUnload=await hold(agentB)
  await includeHandle.dispose()
  assert.equal(projectHost.status().sessions,0)
  assert.equal(projectHost.status().pendingReadPairs,0)
  busyAtUnload.release.resolve()
  await busyAtUnload.work
  receipt.busyAgentUnloadRevokedBeforeMaintenanceCompleted=true
  assert.ok(ctx.agents.get(agentB.id))
  await submit(agentB,'after-unload55','driver / version = 6')
  await new Promise(resolve=>setTimeout(resolve,30))
  assert.equal(rpc.length,countBeforeUnload)
  assert.equal(receipt.inputs.at(-1).some(row=>row.source?.form==='recall'),false)
  receipt.busyAgentNextStepRetiredRecall=true
  assert.equal(canonical(ctx.agents),originalServices.agents)
  assert.equal(canonical(ctx.sessions),originalServices.sessions)
  assert.equal(canonical(ctx.sessionController),originalServices.controller)
  assert.equal(projectWorkerState().pid,workerPidBefore)
  receipt.unloadRetiredRecall=true
  receipt.sharedWorkerPid=workerPidBefore;receipt.sharedProjectWorkers=projectHost.status().workers.length
  receipt.permissionChecks=permissionChecks;receipt.sameController=true
  receipt.bootstrap=workerConfig.bootstrap;receipt.engineFixture=workerConfig.label
  loaded=undefined
  includeHandle=ctx.plugin(Include,{path:profile})
  await includeHandle.await();await ctx.loader.await()
  for(let n=0;n<1500&&!loaded;n++)await new Promise(resolve=>setTimeout(resolve,10))
  assert.equal(loaded?.plugin,'hindsight-memory-guard')
  await submit(agentB,'after-reload55','driver 当前版本号是多少？')
  assert.equal(evidenceValue(receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall')),'7')
  assert.equal(projectWorkerState().pid,workerPidBefore)
  await submit(agentB,'new-correction74','之前driver版本记错了，正确是8。')
  await waitForStoredOriginals([{sessionId:agentB.id,requestId:'new-correction74'}])
  await progressRead('second-correction','ok')
  const correction=receipt.preparations.find(row=>row.admission.request_id==='new-correction74')
  assert.ok(correction)
  const withdrawn=await request('fixture','withdraw-original73',{turnId:correction.source.turn_id})
  assert.equal(withdrawn.blocked,true)
  await submit(agentB,'after-withdraw73','driver 当前版本号是多少？')
  const withdrawnRecall=receipt.inputs.at(-1).findLast(row=>row.source?.form==='recall')
  assert.equal(evidenceValue(withdrawnRecall),'unknown')
  assert.match(withdrawnRecall.content[0].text,/待核验/)
  receipt.withdrawalReadbackUnknown=true
  await progressRead('private-latest-correction','unknown')
  activePolicy=false
  const beforeRevokedRpc=rpc.length
  await submit(agentB,'after-revoke73','driver 当前版本号是多少？')
  assert.equal(rpc.length,beforeRevokedRpc)
  assert.equal(receipt.inputs.at(-1).some(row=>row.source?.form==='recall'&&/"值"/.test(row.content[0]?.text??'')),false)
  receipt.revokedOwnerNoNewRpc=true
  await includeHandle.dispose()
  receipt.pluginReloadPreservedWorkerAndCorrection=true
  await snapshotPublicLog('a_after_resume',resumed)
  await snapshotPublicLog('b_final',agentB)
  assert.equal(receipt.publicLogs.a_before_disposal.sessionId,receipt.publicLogs.a_after_resume.sessionId)
  assert.notEqual(oldId,agentB.id)
  assert.equal(receipt.publicLogs.a_before_disposal.users.some(row=>row.requestId==='cold55'),false)
  assert.equal(receipt.publicLogs.a_after_resume.users.filter(row=>row.requestId==='cold55').length,1)
  assert.equal(receipt.publicLogs.b_final.users.some(row=>row.requestId==='cold55'),false)
  receipt.sameRequestBindings=[receipt.publicLogs.a_after_resume,receipt.publicLogs.b_final].map(log=>{
    const users=log.users.filter(row=>row.requestId==='same55')
    assert.equal(users.length,1)
    return {sessionId:log.sessionId,project:log.project,scopeStamp:log.scopeStamp,...users[0]}
  })
  assert.notEqual(receipt.sameRequestBindings[0].messageId,receipt.sameRequestBindings[1].messageId)
  receipt.uniqueSessionCount=2
  receipt.agentInstanceCount=3
  const expectedInputs=new Map([['same55','initial'],['query655','6'],['cold55','6'],['query755','7'],
    ['sibling-current755','7'],['timeout55','timeout'],['reauthorized55','7'],['after-unload55','absent'],['after-reload55','7'],['after-withdraw73','unknown'],['after-revoke73','revoked'],['new-correction74','7']])
  receipt.inputChecks=receipt.inputs.map((messages,index)=>{
    const user=messages.findLast(message=>message.source?.kind==='user')
    const actual=receipt.actualUsers.filter(row=>row.messageId===user.id)
    assert.equal(actual.length,1)
    const requestId=user.source.rpcId,expected=expectedInputs.get(requestId)
    assert.ok(expected)
    const recalls=messages.filter(message=>message.source?.kind==='plugin:hindsight'&&message.source.form==='recall')
    const retired=messages.filter(message=>message.source?.kind==='plugin:hindsight'&&message.source.form==='retired-recall')
    for(const message of retired)assert.deepEqual(message.content,text('此前召回上下文已停用。'))
    let value
    if(expected==='revoked'){assert.ok(recalls.every(row=>!row.content[0]?.text.includes('\"值\"')));value='revoked'}
    else if(expected==='absent'){assert.equal(recalls.length,0);value='absent'}
    else {
      assert.equal(recalls.length,1)
      if(expected==='timeout'){
        assert.match(recalls[0].content[0].text,/本端项目记忆查询超时/)
        assert.doesNotMatch(recalls[0].content[0].text,/"值"/)
        value='timeout'
      } else {value=evidenceValue(recalls[0]);if(expected==='initial'){assert.ok(['6','unknown'].includes(value))}else assert.equal(value,expected)}
    }
    return {index,sessionId:actual[0].sessionId,messageId:user.id,requestId,value,
      activeRecallCount:recalls.length,retiredRecallCount:retired.length}
  })
  assert.equal(receipt.inputChecks.length,13)
  assert.equal(receipt.inputChecks.filter(row=>row.requestId==='same55')[0].value,'unknown')
  assert.equal(receipt.inputChecks.filter(row=>row.requestId==='same55').length,2)
  for(const requestId of expectedInputs.keys())assert.equal(receipt.inputChecks.filter(row=>row.requestId===requestId).length,requestId==='same55'?2:1)
  assert.equal(pairs.size,0)
  assert.equal(projectHost.status().pendingReadPairs,0)
  assert.equal(projectHost.status().sessions,0)
  receipt.projectHostModule=hostModule
  receipt.projectHostStatusBeforeClose=projectHost.status()
  await projectHost.close()
  assert.equal(readFileSync(join(root,'actual-worker/worker-closed'),'utf8'),'closed')
  receipt.workerClosed=true
  receipt.loaderVersion=JSON.parse(readFileSync(join(sdk,'cordis-plugin-loader/package.json'),'utf8')).version
  receipt.includeVersion=JSON.parse(readFileSync(join(sdk,'cordis-plugin-include/package.json'),'utf8')).version
  receipt.entry=pluginFile;receipt.profile=profile;receipt.seen=seen;receipt.storageRpc=rpc
  receipt.closedCapabilities=closedCapabilities
  receipt.pairedReads=closedPairs;receipt.pendingReadPairs=projectHost.status().pendingReadPairs
  receipt.currentInputValues=[evidenceValue(input6),evidenceValue(input7)]
  assert.equal(receipt.existingContextReused,true)
  receipt.parentCreatedOwnerFixture=true
  receipt.pluginCreatedContext=false;receipt.pluginCreatedOwner=false
  receipt.pythonWorker=true;receipt.storageStandin=false;receipt.formalDesktopLoaded=false
  receipt.status='passed'
  await loaderHandle.dispose()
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
