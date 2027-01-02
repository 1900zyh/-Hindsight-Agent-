import { testSocketEnv, testWorkerFile } from './windows_test_sockets.mjs'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdtempSync, mkdirSync, readFileSync, existsSync, rmSync } from 'node:fs'
import { rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { createInterface } from 'node:readline'
import { once } from 'node:events'
import { pathToFileURL } from 'node:url'
const here = dirname(fileURLToPath(import.meta.url))
const python = process.env.MEMORY_GUARD_PYTHON
if (!python) throw new Error('MEMORY_GUARD_PYTHON must identify the selected test interpreter')
const repository = process.env.MEMORY_GUARD_TEST_REPOSITORY || dirname(here)
const { createProjectWorker } = await import(pathToFileURL(process.env.MEMORY_GUARD_BRIDGE_FILE || join(repository, 'memory_guard/bridge/project_worker.mjs')).href)
const { preparedMessageDigest } = await import(pathToFileURL(join(repository, 'memory_guard/bridge/dsh_recovery.mjs')).href)
const binding = { client: 'dsh', project: 'synthetic-project', bank: 'synthetic-bank', scope_identity: 'synthetic-scope' }
const bounded = { timeout: 15000 }
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
async function until(predicate) {
  const deadline = Date.now() + 5000
  while (!predicate()) { if (Date.now() > deadline) throw new Error('Synthetic checkpoint timeout'); await wait(5) }
}
function fixture(t, options = {}, authorizeHook = () => {}) {
  const root = mkdtempSync(join(tmpdir(), 'guard-project-worker-'))
  const env=testSocketEnv({})
  for (const key of ['SYSTEMROOT', 'WINDIR', 'PATH', 'PATHEXT', 'COMSPEC']) if (process.env[key]) env[key] = process.env[key]
  for (const key of ['HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP']) env[key] = root
  let allowed = true, checks = 0
  const worker = createProjectWorker({ pythonExecutable: python, workerFile: process.env.MEMORY_GUARD_WORKER_FILE || testWorkerFile(repository,join(repository, 'memory_guard/dsh_worker.py')),
    bootstrap: join(here, 'dsh_worker_factory.py'), cwd: root, env, binding, options: { root, repository, ...options }, timeoutMs: 5000,
    authorizeRequest() { checks++; authorizeHook(worker, checks); return allowed && !(options.deny_response && checks === 4) },
  })
  t.after(async () => { await worker.close(); await rm(root, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 }) })
  const scope = { client: 'dsh', project: binding.project, home: join(root, 'gateway'), branch: '', zone: '' }
  const pairs = new Map(); let pairSequence = 0
  const read = (channel, operation, query = '') => {
    if (operation === 'context') {
      if (pairs.has(channel)) worker.discardPair(channel, pairs.get(channel))
      const pair = `synthetic-pair-${++pairSequence}`
      pairs.set(channel, pair); worker.registerPair(channel, pair)
    }
    return worker.request('read', { scope, operation, query, pair: pairs.get(channel) }, { channel })
  }
  return { worker, root, read, scope, pairs, revoke() { allowed = false; worker.invalidate() }, grant() { allowed = true }, checks: () => checks }
}

test('real Python worker starts actual bound storage and answers independent read pairs', bounded, async t => {
  const f = fixture(t)
  assert.deepEqual(await f.worker.start(), binding, f.worker.diagnostic())
  assert.notEqual(f.worker.status().pid, process.pid)
  f.worker.openChannel(1); f.worker.openChannel(2)
  const [a,b] = await Promise.all([f.read(1, 'context', 'driver 当前版本号是多少？'), f.read(2, 'context', 'driver 当前版本号是多少？')])
  assert.match(a.context, /6/)
  assert.equal(a.context, b.context)
  const [ra,rb] = await Promise.all([f.read(1, 'revision'), f.read(2, 'revision')])
  assert.equal(ra.revision, a.revision); assert.equal(rb.revision, b.revision)
  assert.equal(f.checks() >= 12, true)
  await f.worker.close()
  assert.equal(readFileSync(join(f.root, 'worker-closed'),'utf8'), 'closed')
})

test('permission inquiry is serviced while its own status request is still pending', bounded, async t => {
  const f = fixture(t, { probe_permission: true })
  await f.worker.start()
  const result = await f.worker.request('status')
  assert.equal(result.status, 'ok', f.worker.diagnostic())
  assert.equal(f.checks() >= 4, true)
})

test('one read channel closes without discarding a sibling pending context', bounded, async t => {
  const f = fixture(t)
  await f.worker.start(); f.worker.openChannel(1); f.worker.openChannel(2)
  await Promise.all([f.read(1, 'context', 'driver'), f.read(2, 'context', 'driver')])
  f.worker.closeChannel(1)
  await assert.rejects(f.read(1, 'revision'))
  const result = await f.read(2, 'revision')
  assert.equal(typeof result.revision, 'number')
  assert.throws(() => f.worker.openChannel(1))
})

test('delivered invalidation cancels work and a new request needs a fresh generation', bounded, async t => {
  const f = fixture(t, { status_delay: 5 })
  await f.worker.start()
  const pending = f.worker.request('status'); const rejected = assert.rejects(pending)
  await until(() => existsSync(join(f.root, 'status-entered')))
  f.revoke(); await rejected
  await until(() => existsSync(join(f.root, 'status-finished')))
  assert.equal(readFileSync(join(f.root,'status-finished'),'utf8'), 'False')
  await assert.rejects(f.worker.request('pending'))
  f.grant()
  assert.deepEqual(await f.worker.request('pending'), { status: 'ok', items: [] })
})

test('explicit cancellation interrupts only its request and permits a later status', bounded, async t => {
  const f = fixture(t, { status_delay: 0.05 }), abort = new AbortController()
  await f.worker.start()
  const pending = f.worker.request('status', {}, { signal: abort.signal }); const rejected = assert.rejects(pending)
  await until(() => existsSync(join(f.root, 'status-entered')))
  abort.abort(); await rejected
  await until(() => existsSync(join(f.root, 'status-finished')))
  assert.equal(readFileSync(join(f.root,'status-finished'),'utf8'), 'False')
  assert.equal((await f.worker.request('pending')).status, 'ok')
})

test('prepared user correction qualifies locally and affects both existing read channels', bounded, async t => {
  const f = fixture(t)
  await f.worker.start(); f.worker.openChannel(1); f.worker.openChannel(2)
  const before = await f.read(1, 'context', 'driver 当前版本号是多少？')
  assert.match(before.context, /6/)
  const text = '之前driver版本记错了，正确是7。'
  const admission = { session_id: 'session', message_id: 'message', request_id: 'correct', owner: true, primary_session: true, scope_identity: binding.scope_identity }
  const message = { id: 'message', role: 'user', content: [{ type:'text', text }], source: { kind:'user', rpcId:'correct' } }
  const source = { source_client:'dsh', session_client:'dsh', project:binding.project, turn_id:JSON.stringify(['session','message']), role:'user', text, key:'', context:'', version:'v1', origin:'user_turn', sources:[], sensitive:[], record:true, withdrawn:false, subagent:false, temporary:false, project_only:false, quoted:false, chunked:false }
  const digest = preparedMessageDigest(message)
  const prepared = await f.worker.request('prepare', { source, admission, message_digest:digest })
  assert.equal(prepared.status,'prepared',f.worker.diagnostic())
  const observation = { sequence:prepared.sequence, turn_id:source.turn_id, source_version:'v1', admission, message_digest:digest, state:'consumed', text, durable:true, session_id:'session', publicRead:true, observed_sequence:2, eventCount:3, inheritedEventCount:0 }
  const correction = await f.worker.request('qualify',observation)
  assert.equal(correction.qualified,true,f.worker.diagnostic())
  await assert.rejects(f.read(1,'revision'))
  for(const channel of [1,2]) {
    const current = await f.read(channel,'context','driver 当前版本号是多少？')
    assert.match(current.context,/7/); assert.doesNotMatch(current.context,/"值":"6"/)
    await f.read(channel,'revision')
  }
  const duplicate = await f.worker.request('qualify',observation)
  assert.equal(duplicate.revision,correction.revision)
  assert.equal((await f.worker.request('status')).counts.stored,0)
})

test('close before startup completes reaps only the created worker', bounded, async t => {
  const f = fixture(t, { startup_delay: 2 })
  const startup = f.worker.start(); const rejected = assert.rejects(startup)
  await until(() => f.worker.status().pid !== null)
  await f.worker.close(); await rejected
  assert.equal(f.worker.status().state,'closed')
})

test('parent denies a new request without the worker treating startup ready as permission', bounded, async t => {
  const f = fixture(t)
  await f.worker.start()
  f.revoke()
  const checks = f.checks()
  await assert.rejects(f.worker.request('status'))
  assert.equal(existsSync(join(f.root,'status-entered')),false)
  assert.equal(f.checks(),checks + 1)
  f.grant()
  assert.equal((await f.worker.request('status')).status,'ok')
})

test('a child exiting during an outstanding request invalidates its process and leaves no success', bounded, async t => {
  const f = fixture(t, { exit_on_status:true })
  await f.worker.start()
  await assert.rejects(f.worker.request('status'))
  await until(() => f.worker.status().state==='closed')
  await assert.rejects(f.worker.request('pending'))
})

async function rawWorker(t, overrides = {}, expected = 'ready') {
  const root=mkdtempSync(join(tmpdir(),'guard-worker-raw-'))
  const child=spawn(python,['-I','-B','-X','utf8',process.env.MEMORY_GUARD_WORKER_FILE || testWorkerFile(repository,join(repository,'memory_guard/dsh_worker.py')),'--bootstrap',join(here,'dsh_worker_factory.py')],{cwd:root,windowsHide:true,stdio:['pipe','pipe','pipe']})
  const terminal=once(child,'exit'), rows=createInterface({input:child.stdout})[Symbol.asyncIterator]()
  const nonce=randomBytes(32).toString('hex')
  let error=''
  child.stderr.on('data',chunk=>{error+=chunk.toString()})
  t.after(async()=>{if(child.exitCode===null)child.kill();await terminal;rmSync(root,{recursive:true,force:true,maxRetries:10,retryDelay:50})})
  child.stdin.write(JSON.stringify({kind:'init',seq:1,nonce,maxFrame:1048576,binding,options:{root,repository,status_delay:3},...overrides})+'\n')
  const ready=JSON.parse((await rows.next()).value)
  assert.equal(ready.kind,expected,error)
  return {child,root,terminal,rows,nonce,error:()=>error}
}

test('parent input EOF during an active operation cancels the worker and closes its owned factory', bounded, async t=>{
  const f=await rawWorker(t)
  f.child.stdin.write(JSON.stringify({kind:'request',seq:2,nonce:f.nonce,id:1,epoch:1,operation:'status',payload:{}})+'\n')
  const check=JSON.parse((await f.rows.next()).value)
  assert.equal(check.kind,'permission-request')
  f.child.stdin.write(JSON.stringify({kind:'permission-result',seq:3,nonce:f.nonce,checkId:check.checkId,requestId:1,epoch:1,allowed:true})+'\n')
  await until(()=>existsSync(join(f.root,'status-entered')))
  f.child.stdin.end()
  const [code]=await f.terminal
  assert.equal(code,0,f.error())
  assert.equal(readFileSync(join(f.root,'status-finished'),'utf8'),'False')
  assert.equal(readFileSync(join(f.root,'worker-closed'),'utf8'),'closed')
})

test('wrong process nonce is terminal and cannot run a requested operation', bounded, async t=>{
  const f=await rawWorker(t)
  f.child.stdin.write(JSON.stringify({kind:'request',seq:2,nonce:'0'.repeat(64),id:1,epoch:1,operation:'status',payload:{}})+'\n')
  const [code]=await f.terminal
  assert.equal(code,1,f.error())
  assert.equal(existsSync(join(f.root,'status-entered')),false)
  assert.equal(readFileSync(join(f.root,'worker-closed'),'utf8'),'closed')
})

test('parent response rejection discards only its own unsent read pair and next question recovers', bounded, async t=>{
  const f=fixture(t,{deny_response:true})
  await f.worker.start(); f.worker.openChannel(1)
  await assert.rejects(f.read(1,'context','driver'))
  const current=await f.read(1,'context','driver 当前版本号是多少？')
  assert.match(current.context,/6/)
  assert.equal((await f.read(1,'revision')).revision,current.revision)
})

test('closing a never-started instance is idempotent and cannot start it later', bounded, async t=>{
  const f=fixture(t)
  await f.worker.close(); await f.worker.close()
  assert.equal(f.worker.status().state,'closed')
  assert.equal(f.worker.status().pid,null)
  await assert.rejects(f.worker.start())
})

test('discard before context creates a permanent tombstone and cannot revive the old pair', bounded, async t=>{
  const f=fixture(t)
  await f.worker.start(); f.worker.openChannel(1)
  f.worker.discardPair(1,'retired-before-register')
  assert.throws(()=>f.worker.registerPair(1,'retired-before-register'))
  await assert.rejects(f.worker.request('read',{scope:f.scope,operation:'context',query:'driver',pair:'retired-before-register'},{channel:1}))
  const current=await f.read(1,'context','driver')
  assert.equal((await f.read(1,'revision')).revision,current.revision)
})

test('late discard of an old token preserves a newer pair in the same channel', bounded, async t=>{
  const f=fixture(t)
  await f.worker.start(); f.worker.openChannel(1)
  await f.read(1,'context','driver')
  const old=f.pairs.get(1)
  f.worker.discardPair(1,old)
  const current=await f.read(1,'context','driver')
  f.worker.discardPair(1,old)
  assert.equal((await f.read(1,'revision')).revision,current.revision)
})

test('discard during context immediately rejects it and delivered Python permission is false', bounded, async t=>{
  const f=fixture(t,{read_delay:3})
  await f.worker.start(); f.worker.openChannel(1)
  const pending=f.read(1,'context','driver'), rejected=assert.rejects(pending)
  await until(()=>existsSync(join(f.root,'read-entered')))
  f.worker.discardPair(1,f.pairs.get(1)); await rejected
  await until(()=>existsSync(join(f.root,'read-finished')))
  assert.equal(readFileSync(join(f.root,'read-finished'),'utf8'),'False')
})

test('concurrent request on one channel cannot discard the active response pair', bounded, async t=>{
  const f=fixture(t)
  await f.worker.start(); f.worker.openChannel(1); f.worker.registerPair(1,'one-pair')
  const payload={scope:f.scope,operation:'context',query:'driver',pair:'one-pair'}
  const results=await Promise.allSettled([f.worker.request('read',payload,{channel:1}),f.worker.request('read',payload,{channel:1})])
  assert.equal(results.filter(row=>row.status==='fulfilled').length,1)
  const context=results.find(row=>row.status==='fulfilled').value
  const revision=await f.worker.request('read',{...payload,operation:'revision',query:''},{channel:1})
  assert.equal(revision.revision,context.revision)
})

test('startup binding failure exits cleanly while the parent stdin stays open', bounded, async t=>{
  const f=await rawWorker(t,{binding:{...binding,project:'foreign'}},'fatal')
  const [code]=await f.terminal
  assert.equal(code,1,f.error())
  assert.doesNotMatch(f.error(),/Fatal Python error|_enter_buffered_busy/)
  assert.equal(readFileSync(join(f.root,'worker-closed'),'utf8'),'closed')
})

test('EOF after a partial frame is terminal protocol failure with owned cleanup', bounded, async t=>{
  const f=await rawWorker(t)
  f.child.stdin.end('{"kind":"request",')
  const [code]=await f.terminal
  assert.equal(code,1,f.error())
  assert.equal(readFileSync(join(f.root,'worker-closed'),'utf8'),'closed')
})

test('a completed pair token cannot be reused for another context', bounded, async t=>{
  const f=fixture(t)
  await f.worker.start(); f.worker.openChannel(1)
  const first=await f.read(1,'context','driver'); await f.read(1,'revision')
  await assert.rejects(f.worker.request('read',{scope:f.scope,operation:'context',query:'driver',pair:f.pairs.get(1)},{channel:1}))
  const next=await f.read(1,'context','driver')
  assert.equal(next.revision,first.revision)
  assert.equal((await f.read(1,'revision')).revision,next.revision)
})

for (const checkpoint of [1, 2, 3, 4]) test(`synchronous authorization callback invalidation at check ${checkpoint} cannot deliver success`, bounded, async t=>{
  const f=fixture(t,{},(worker,checks)=>{if(checks===checkpoint)worker.invalidate()})
  await f.worker.start()
  await assert.rejects(f.worker.request('status'))
  if(checkpoint<=2) assert.equal(existsSync(join(f.root,'status-entered')),false)
  if(checkpoint===2) await assert.rejects(f.worker.request('pending'))
  else assert.equal((await f.worker.request('pending')).status,'ok')
})
