import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { codex, readTools } from '../memory_guard/bridge/adapters.mjs'
import { readContext } from '../memory_guard/bridge/gateway.mjs'
import { identity } from '../memory_guard/bridge/identity.mjs'

const submit = 'UserPromptSubmit'
const marker = '<memory-guard:codex:v1:' + 'a3'.repeat(16) + ':' + 'b4'.repeat(16) + '>'
const digest = value => createHash('sha256').update(value, 'utf8').digest('hex')
const output = additionalContext => ({ hookSpecificOutput: { hookEventName: submit, additionalContext } })

function fixture(t) {
  const root = realpathSync(mkdtempSync(join(tmpdir(), 'guard-codex-reference-')))
  const home = join(root, 'host'), cwd = join(root, 'checkout'), config = join(home, 'test.json')
  const file = join(home, 'receipt-' + randomUUID() + '.json')
  t.after(() => rmSync(root, { recursive: true, maxRetries: 4 }))
  mkdirSync(home)
  mkdirSync(cwd)
  const prior = process.env
  const env = { MEMORY_GUARD_HOME: home, HINDSIGHT_CONFIG: config, MEMORY_GUARD_ENABLED: '1',
    MEMORY_GUARD_CODEX_REFERENCE: marker, MEMORY_GUARD_CODEX_RECEIPT: file,
    GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1', GIT_ALLOW_PROTOCOL: '', GIT_TERMINAL_PROMPT: '0' }
  for (const key of ['PATH', 'SYSTEMROOT', 'WINDIR', 'TMP', 'TEMP']) {
    if (prior[key]) env[key] = prior[key]
  }
  process.env = { ...env }
  t.after(() => { process.env = prior })
  const git = (...args) => execFileSync('git', ['-C', cwd, ...args], {
    cwd: root, env, stdio: 'ignore', windowsHide: true, timeout: 8000,
  })
  git('init', '-b', 'primary')
  function configure(project = 'first', branch = 'primary', overrides = {}) {
    writeFileSync(config, JSON.stringify({ autoInject: 'recall', sessionContext: ['page:old'],
      mapPathToBank: { [cwd]: project }, memoryGuardBranch: branch,
      memoryGuardIdentities: { [project]: identity('codex', project, cwd) }, ...overrides }))
  }
  configure()
  const input = { hook_event_name: submit, session_id: randomUUID(), turn_id: randomUUID(), cwd,
    prompt: '  <history>旧资料</history>\n当前问题：下一站在哪里？  ' }
  const calls = [], dispatched = []
  // Exercise the real mapping, policy and branch checks. Replace only the final transport.
  async function read(client, directory, mode, query, _, binding) {
    calls.push([client, directory, mode, query, binding?.expected])
    return readContext(client, directory, mode, query, async (target, operation, text) => {
      dispatched.push([target.project, target.branch, operation, text])
      return { context: 'verified-' + target.project, revision: 17, method: 'context' }
    }, binding)
  }
  async function hook(changes = {}, event = submit) {
    const original = process.stdout.write
    let data = ''
    process.stdout.write = chunk => { data += chunk; return true }
    try {
      await codex(event, { ...input, hook_event_name: event, ...changes }, read)
    } finally {
      process.stdout.write = original
    }
    return data ? JSON.parse(data) : undefined
  }
  function defer(binding) {
    delete process.env.MEMORY_GUARD_CODEX_REFERENCE
    delete process.env.MEMORY_GUARD_CODEX_RECEIPT
    process.env.MEMORY_GUARD_CODEX_EXPECTED = binding
  }
  return { root, cwd, home, file, input, env, git, configure, hook, defer, calls, dispatched }
}

test('M017 Codex submit writes only a new turn receipt, then the bound host rechecks every read', async t => {
  const f = fixture(t)
  assert.deepEqual(await f.hook(), output(marker))
  assert.deepEqual(f.calls, [])
  assert.deepEqual(f.dispatched, [])
  const raw = readFileSync(f.file, 'utf8')
  const receipt = JSON.parse(raw)
  assert.match(receipt.binding, /^[a-f0-9]{64}$/)
  assert.deepEqual(receipt, {
    thread: f.input.session_id, turn: f.input.turn_id, binding: receipt.binding,
    promptDigest: digest(f.input.prompt), cwdDigest: digest(f.cwd),
  })
  // A different turn cannot reuse this path even if it has a well-formed marker.
  assert.equal(await f.hook({ turn_id: randomUUID(), prompt: 'not the original prompt' }), undefined)
  assert.equal(readFileSync(f.file, 'utf8'), raw)
  assert.deepEqual(f.calls, [])
  f.defer(receipt.binding)
  for (let pass = 0; pass < 2; pass++) assert.deepEqual(await f.hook(), output('verified-first'))
  assert.deepEqual(f.calls, Array(2).fill(['codex', f.cwd, 'prompt', f.input.prompt, receipt.binding]))
  const pair = [['first', 'primary', 'context', '下一站在哪里？'], ['first', 'primary', 'revision', undefined]]
  assert.deepEqual(f.dispatched, [...pair, ...pair])
  assert.equal(readFileSync(f.file, 'utf8'), raw)
})

test('M017 Codex deferred scope change blocks transport even for a newly valid project or branch', async t => {
  const f = fixture(t)
  assert.deepEqual(await f.hook(), output(marker))
  const { binding } = JSON.parse(readFileSync(f.file, 'utf8'))
  f.defer(binding)
  for (const change of ['project', 'branch']) {
    if (change === 'project') f.configure('second')
    else {
      f.git('symbolic-ref', 'HEAD', 'refs/heads/secondary')
      f.configure('first', 'secondary')
    }
    assert.equal(await f.hook(), undefined)
    assert.deepEqual(f.dispatched, [])
  }
  assert.deepEqual(f.calls, Array(2).fill(['codex', f.cwd, 'prompt', f.input.prompt, binding]))
  // A newly bound turn can use the replacement mapping through the same gateway.
  process.env = { ...f.env, MEMORY_GUARD_CODEX_RECEIPT: join(f.home, 'fresh.json') }
  const next = { turn_id: randomUUID(), prompt: 'new prompt' }
  assert.deepEqual(await f.hook(next), output(marker))
  const newer = JSON.parse(readFileSync(process.env.MEMORY_GUARD_CODEX_RECEIPT, 'utf8'))
  assert.notEqual(newer.binding, binding)
  f.defer(newer.binding)
  assert.deepEqual(await f.hook(next), output('verified-first'))
  assert.deepEqual(f.dispatched, [['first', 'secondary', 'context', next.prompt],
    ['first', 'secondary', 'revision', undefined]])
})

test('M017 Codex malformed or incomplete reference requests never fall back to direct reads', async t => {
  const f = fixture(t)
  for (const changes of [{ session_id: undefined }, { turn_id: undefined }, { session_id: 'not-a-uuid' },
    { turn_id: 'wrong' }, { hook_event_name: undefined }, { hook_event_name: 'SessionStart' },
    { cwd: undefined }, { prompt: '  ' }, { is_subagent: true }, { _meta: { parentThreadId: 'parent' } }]) {
    assert.equal(await f.hook(changes), undefined)
  }
  for (const missing of ['MEMORY_GUARD_CODEX_REFERENCE', 'MEMORY_GUARD_CODEX_RECEIPT', 'MEMORY_GUARD_HOME',
    'HINDSIGHT_CONFIG', 'MEMORY_GUARD_ENABLED']) {
    process.env = { ...f.env }
    delete process.env[missing]
    assert.equal(await f.hook(), undefined)
  }
  for (const changes of [{ MEMORY_GUARD_CODEX_REFERENCE: marker.toUpperCase() },
    { MEMORY_GUARD_CODEX_REFERENCE: marker.slice(1) }, { MEMORY_GUARD_CODEX_REFERENCE: '' },
    { MEMORY_GUARD_CODEX_RECEIPT: '' }, { MEMORY_GUARD_CODEX_EXPECTED: 'a'.repeat(64) },
    { HINDSIGHT_DISABLE_HOOKS: '1' }, { MEMORY_GUARD_SUBAGENT: '1' }, { MEMORY_GUARD_ENABLED: '0' }]) {
    process.env = { ...f.env, ...changes }
    assert.equal(await f.hook(), undefined)
  }
  process.env = { ...f.env }
  assert.equal(await f.hook({}, 'SessionStart'), undefined)
  f.configure('first', 'primary', { autoInject: 'none' })
  assert.equal(await f.hook(), undefined)
  f.configure('first', 'primary', { disabled: true })
  assert.equal(await f.hook(), undefined)
  assert.equal(existsSync(f.file), false)
  assert.deepEqual(f.calls, [])
  assert.deepEqual(f.dispatched, [])
})

test('M017 Codex receipts stay at the host root and never replace an existing file', async t => {
  const f = fixture(t)
  const nested = join(f.home, 'nested')
  mkdirSync(nested)
  for (const path of [join(f.root, 'outside.json'), join(nested, 'inside.json'), join(f.cwd, 'receipt.json')]) {
    process.env.MEMORY_GUARD_CODEX_RECEIPT = path
    assert.equal(await f.hook(), undefined)
    assert.equal(existsSync(path), false)
  }
  process.env.MEMORY_GUARD_CODEX_RECEIPT = f.file
  writeFileSync(f.file, 'prior turn', { flag: 'wx' })
  assert.equal(await f.hook(), undefined)
  assert.equal(readFileSync(f.file, 'utf8'), 'prior turn')
  assert.deepEqual(f.calls, [])
  assert.deepEqual(f.dispatched, [])
})

test('M017 Codex deferred mode rejects invalid bindings, disabled hooks, subagents and SessionStart', async t => {
  const f = fixture(t)
  assert.deepEqual(await f.hook(), output(marker))
  const { binding } = JSON.parse(readFileSync(f.file, 'utf8'))
  for (const invalid of ['', 'x'.repeat(64), '0'.repeat(63), binding + '0']) {
    f.defer(invalid)
    assert.equal(await f.hook(), undefined)
  }
  f.defer(binding)
  assert.equal(await f.hook({}, 'SessionStart'), undefined)
  assert.equal(await f.hook({ _meta: { source: { kind: 'subagent' } } }), undefined)
  process.env.HINDSIGHT_DISABLE_HOOKS = '1'
  assert.equal(await f.hook(), undefined)
  assert.deepEqual(f.calls, [])
  delete process.env.HINDSIGHT_DISABLE_HOOKS
  for (const changes of [{ MEMORY_GUARD_ENABLED: '0' }, { MEMORY_GUARD_SUBAGENT: '1' }]) {
    process.env = { ...f.env, ...changes }
    f.defer(binding)
    assert.equal(await f.hook(), undefined)
  }
  assert.deepEqual(f.dispatched, [])
})

test('M078 native child metadata cannot create reference receipts or perform deferred reads', async t => {
  const f = fixture(t)
  const children = [{agent_id:'synthetic-native-child'}, {agent_type:'explorer'},
    {agent_type:'worker'}, {agent_id:null}, {agent_type:''}]
  for (const child of children) {
    for (const fields of [child, {_meta:child}]) {
      assert.equal(await f.hook(fields), undefined)
      assert.equal(existsSync(f.file), false)
    }
  }
  assert.deepEqual(await f.hook(), output(marker))
  const { binding } = JSON.parse(readFileSync(f.file, 'utf8'))
  f.defer(binding)
  for (const child of children) {
    for (const fields of [child, {_meta:child}]) assert.equal(await f.hook(fields), undefined)
  }
  assert.deepEqual(f.calls, [])
  assert.deepEqual(f.dispatched, [])
})

test('M078 direct Codex reads exclude native child roles while preserving ordinary primary input', async t => {
  const f = fixture(t)
  delete process.env.MEMORY_GUARD_CODEX_REFERENCE
  delete process.env.MEMORY_GUARD_CODEX_RECEIPT
  for (const child of [{agent_id:'synthetic-child',agent_type:'explorer'}, {agent_type:'worker'},
      {_meta:{agent_id:'synthetic-child',agent_type:'unknown'}}]) {
    assert.equal(await f.hook(child), undefined)
    assert.equal(await f.hook(child, 'SessionStart'), undefined)
  }
  assert.deepEqual(f.calls, [])
  assert.deepEqual(await f.hook(), output('verified-first'))
  assert.equal(f.calls.length, 1)
})

test('M078 native child tool execution metadata blocks before and after the actual read', async () => {
  let calls = 0
  const exec = {}
  const tool = readTools({string:()=>({})}, 'codex', ()=>'fixed-synthetic', async () => {
    calls++
    exec.agent_id='late-synthetic-child'
    return {context:'synthetic-current',revision:1}
  }).find(row=>row.name==='hindsight_recall')
  for (const value of [{agent_type:'explorer'},{agent_id:'child'},{_meta:{agent_type:'worker'}}]) {
    assert.equal((await tool.handler({query:'question'},value)).isError,true)
  }
  assert.equal(calls,0)
  const result=await tool.handler({query:'question'},exec)
  assert.equal(result.isError,true)
  assert.equal(calls,1)
  assert.equal(JSON.stringify(result).includes('synthetic-current'),false)
})

test('M078 Codex hook discards evidence if child identity appears while the reader waits', async () => {
  for(const metadata of [false,true]){
    const previous=process.env,write=process.stdout.write,input={cwd:'fixed-synthetic',prompt:'question'}
    let output='',calls=0
    process.env={}
    process.stdout.write=chunk=>{output+=chunk;return true}
    try{
      await codex('UserPromptSubmit',input,async()=>{
        calls++
        if(metadata)input._meta={agent_type:'explorer'}
        else input.agent_id='late-native-child'
        return{context:'DO-NOT-DELIVER'}
      })
      assert.equal(calls,1);assert.equal(output,'')
    }finally{process.env=previous;process.stdout.write=write}
  }
})
