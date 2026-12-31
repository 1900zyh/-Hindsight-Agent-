// Explicit offline regression, independent of the PostgreSQL and timing suites.
// node tests_guard/dsh_steps.mjs <node_modules/@deepseek-ai> <coding-agents 0.10.1>
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs'
import { Socket } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
import { QueryFailure } from '../memory_guard/bridge/gateway.mjs'
import { bind } from '../memory_guard/bridge/host.mjs'
import { identity } from '../memory_guard/bridge/identity.mjs'
import { stageHostCopy } from '../memory_guard/bridge/stage.mjs'
import { checkInput } from './pg_dsh_sdk.mjs'

const services = ['dsh-session-data-persisted', 'dsh-session-store', 'dsh-session-projection', 'dsh-agent',
  'dsh-system-prompt', 'dsh-tools', 'dsh-tool-registry-native', 'dsh-agent-loop']
const query = 'driver 当前版本号是多少？'
const version = number => 'driver / version = ' + number
const tool = { type: 'tool-call', name: 'fixture_tick', id: 'tick', arguments: '{}' }
const text = value => [{ type: 'text', text: value }]

async function probe(root, entry, cwd) {
  const modules = {}, versions = {}
  for (const key of ['cordis', 'dsh-llm', ...services]) {
    const pkg = JSON.parse(readFileSync(join(root, key, 'package.json'), 'utf8'))
    assert.equal(pkg.name, '@deepseek-ai/' + key)
    versions[key] = pkg.version
    modules[key] = await import(pathToFileURL(join(root, key, 'lib', 'index.js')).href)
  }
  const { apply } = await import(pathToFileURL(entry).href)
  const ctx = new modules.cordis.Context()
  let run
  bind(({ client, project }, operation, question) => {
    const { revision, trace, fail } = run
    trace.push([client, project, revision, operation, question])
    if (operation === 'revision') return { revision, context: '' }
    if (fail && revision === 7) throw new Error('simulated read failure')
    return { revision, context: version(revision), method: 'context', answer: '' }
  })
  try {
    ctx.provide('llm', {
      async prepareCall(config) {
        return {
          config, adapterDefaults: {},
          async *stream({ messages }) {
            run.inputs.push(structuredClone(messages))
            if (run.inputs.length === 1) {
              yield { type: 'block-start', index: 0, blockType: 'tool-call' }
              yield { type: 'tool-call-delta', index: 0, id: tool.id, name: tool.name, argumentsDelta: tool.arguments }
              yield { type: 'block-end', index: 0, block: tool }
              yield { type: 'finish', reason: { kind: 'tool-calls' } }
              return
            }
            yield { type: 'block-start', index: 0, blockType: 'text' }
            yield { type: 'text-delta', index: 0, text: 'ok' }
            yield { type: 'block-end', index: 0, block: text('ok')[0] }
            yield { type: 'finish', reason: { kind: 'stop' } }
          },
        }
      },
    })
    for (const key of services) {
      const service = modules[key]
      const config = key === 'dsh-tool-registry-native' ? { allow: [tool.name] } : {}
      await ctx.plugin(service.default ?? service, config).await()
    }
    assert.equal(ctx.get('sessionPersistence'), undefined)
    ctx.tools.register({
      name: tool.name, description: 'Advance the in-memory fixture.', parameters: { type: 'object', properties: {} },
      output: { schema: { type: 'string' }, render: (_args, result) => text(result) },
      async execute() { run.revision++; return 'tick complete' },
    })
    ctx.on('agent/pre-step', (step, next) => {
      const current = step.agent.session.deriveMessages()
      run.steps.push([step.turn, step.step, JSON.stringify(current).includes(version(6))])
      return next()
    })
    ctx.on('session/event', (_, event) => {
      if (event.type === 'turn/end') run.outcomes.push(event.data.reason.kind)
    })
    await ctx.plugin({ name: 'hindsight', apply }).await()
    const results = []
    for (const fail of [false, true]) {
      run = { fail, revision: 6, inputs: [], trace: [], steps: [], outcomes: [] }
      const { agent } = await ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'fake' } })
      const rpcId = fail ? 'read-failure' : 'correction'
      agent.followup(modules['dsh-llm'].createUserMessage({ source: { kind: 'user', rpcId }, content: text(query) }))
      await agent.whenIdle()
      assert.deepEqual(run.outcomes, ['completed'])
      assert.equal(run.inputs.length, 2)
      const [first, second] = run.inputs
      const before = checkInput(first, rpcId, query)
      assert.equal(before, version(6))
      assert.equal(run.revision, 7, 'fixture tool must execute exactly once')
      const calls = second.filter(row => row.role === 'assistant')
      const replies = second.filter(row => row.role === 'tool')
      assert.deepEqual(calls.map(row => row.content), [[tool]])
      assert.deepEqual(replies.map(row => [row.toolCallId, row.content]), [[tool.id, text('tick complete')]])
      const users = rows => rows.filter(row => row.source?.kind === 'user')
      assert.equal(users(first).length, 1)
      assert.deepEqual(users(second), users(first))
      const stale = JSON.stringify(second).includes(before)
      assert.equal(stale, false, 'old evidence reached second model input')
      assert.deepEqual(run.steps, [[1, 1, false], [1, 2, false]], 'downstream hooks must see no stale evidence')
      const context = revision => ['dsh', 'fixture', revision, 'context', query]
      const check = revision => ['dsh', 'fixture', revision, 'revision', undefined]
      assert.deepEqual(run.trace, [context(6), check(6), context(7), ...(fail ? [] : [check(7)])])
      const after = checkInput(second, rpcId, query)
      assert.equal(after, fail ? new QueryFailure().notice : version(7))
      if (fail) assert.match(after, /待核验/)
      results.push({ scenario: rpcId, modelCalls: run.inputs.length, toolCalls: replies.length, stale, before, after })
    }
    return { versions, results }
  } finally { await ctx.fiber.dispose() }
}

const [sdk, upstream = process.env.MEMORY_GUARD_TEST_PACKAGE] = process.argv.slice(2)
assert.ok(sdk && upstream, 'supply SDK root and reviewed coding-agents package')
const root = realpathSync(sdk), source = realpathSync(upstream), original = process.cwd()
const home = realpathSync(mkdtempSync(join(tmpdir(), 'dsh-steps-')))
try {
  const cwd = join(home, 'checkout'), plugin = join(home, 'plugin'), config = join(home, 'config.json')
  mkdirSync(cwd)
  process.chdir(cwd)
  process.env = { HOME: home, USERPROFILE: home, TEMP: home, TMP: home, TMPDIR: home,
    MEMORY_GUARD_HOME: home, HINDSIGHT_CONFIG: config, MEMORY_GUARD_ENABLED: '1' }
  let denied = 0
  globalThis.fetch = Socket.prototype.connect = () => { denied++; throw new Error('network prohibited') }
  stageHostCopy(source, plugin)
  writeFileSync(config, JSON.stringify({ autoInject: 'recall', mapPathToBank: { [cwd]: 'fixture' },
    harnesses: { dsh: { memoryGuardIdentities: { fixture: identity('dsh', 'fixture', cwd) } } } }))
  const report = await probe(root, join(plugin, 'dist', 'dsh.js'), cwd)
  assert.equal(denied, 0)
  console.log(JSON.stringify(report))
} finally {
  process.chdir(original)
  rmSync(home, { recursive: true, maxRetries: 4 })
}
