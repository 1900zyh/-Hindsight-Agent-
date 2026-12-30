// Optional offline test. Set DSH_SDK_ROOT to the installation's absolute
// node_modules/@deepseek-ai directory. Never load the host or a user profile.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { isAbsolute, join, resolve } from 'node:path'
import { setImmediate } from 'node:timers/promises'
import test from 'node:test'
import { pathToFileURL } from 'node:url'
import plugin, { createRuntime } from '../plugin.mjs'

const root = process.env.DSH_SDK_ROOT
const services = ['dsh-session', 'dsh-session-projection', 'dsh-agent',
  'dsh-system-prompt', 'dsh-tools', 'dsh-agent-loop']

async function sdk() {
  const modules = {}
  for (const name of ['cordis', 'dsh-llm', 'dsh-api-session-controller', ...services]) {
    const entry = pathToFileURL(join(root, name, 'lib', 'index.js'))
    modules[name] = await import(entry.href)
  }
  return modules
}

// Use the published Cordis entry point with only its file I/O and Python
// boundary mocked. No real runtime.json, marker, process or memory backend.
function fixturePlugin(requests) {
  const { apply } = createRuntime({
    io: {
      async readFile() {
        return JSON.stringify({ python: resolve('mock-python'), script: resolve('mock-hook.py') })
      },
    },
    execute(_file, _args, _options, callback) {
      const stdin = new EventEmitter()
      stdin.end = data => {
        const payload = JSON.parse(data)
        requests.push(payload)
        callback(null, payload.event === 'prompt' ? '{"context":"fixture preference"}' : '{}')
      }
      return { stdin }
    },
  })
  return { ...plugin, apply }
}

test('offline DSH desktop admission, real Cordis inbox and final turn outcomes', {
  skip: !root && 'set DSH_SDK_ROOT to an installed @deepseek-ai directory',
  timeout: 15000,
}, async t => {
  assert.ok(isAbsolute(root), 'DSH_SDK_ROOT must be an absolute path')
  let modules
  try {
    modules = await sdk()
  } catch (error) {
    if (['MODULE_NOT_FOUND', 'ERR_MODULE_NOT_FOUND'].includes(error.code)) {
      t.skip('DSH SDK or one of its local dependencies is absent')
      return
    }
    throw error
  }
  const { Context } = modules.cordis
  const { createUserMessage } = modules['dsh-llm']
  const { SessionController } = modules['dsh-api-session-controller']
  const ctx = new Context()
  t.after(() => ctx.fiber.dispose())
  const requests = []
  const outcomes = []
  const modelInputs = []
  let finish = 'stop'
  // Mount only in-memory services. No adapters, persistence, transport or tools.
  ctx.provide('llm', {
    async prepareCall(config) {
      return {
        config, adapterDefaults: {},
        async *stream({ messages }) {
          modelInputs.push(messages)
          if (finish === 'error') throw new Error('simulated model failure')
          yield { type: 'block-start', index: 0, blockType: 'text' }
          yield { type: 'text-delta', index: 0, text: 'ok' }
          yield { type: 'block-end', index: 0, block: { type: 'text', text: 'ok' } }
          yield { type: 'finish', reason: { kind: finish } }
        },
      }
    },
  })
  for (const key of services) await ctx.plugin(modules[key].default).await()
  ctx.tools.setExecutor({
    describe: () => ({ schemas: [] }),
    execute: () => assert.fail('unexpected tool call'),
  })
  const text = value => [{ type: 'text', text: value }]
  // Simulate the separate project-memory plugin as a sibling waterfall listener.
  ctx.on('agent/pre-step', async (_payload, next) => {
    const decision = await next()
    const recall = createUserMessage({ content: text('project memory'),
      source: { kind: 'plugin:hindsight', form: 'recall' } })
    return { ...decision, messages: [...decision.messages, recall] }
  }, { prepend: true })
  ctx.on('session/event', (_session, event) => {
    if (event.type === 'turn/end') outcomes.push(event.data.reason.kind)
  })
  await ctx.plugin(fixturePlugin(requests)).await()
  const cwd = resolve('offline-workspace')
  const agent = await ctx.agentLoop.create('offline-session', { provider: 'fixture', model: 'fake' }, { cwd })

  // Exercise the actual desktop source construction without starting its RPC
  // server. The command stub delivers the same text-only followup as the host.
  async function desktopPrompt(requestId) {
    const endpoint = {
      ctx: { invocation: { peer: { principal: { kind: 'owner' } } } },
      commands: {
        prompt({ content }, source) {
          assert.equal(source.kind, 'user')
          assert.equal(source.rpcId, requestId)
          assert.equal(source.form, undefined)
          agent.followup(createUserMessage({ content, source }))
          return { accepted: true }
        },
      },
    }
    await SessionController.prototype.prompt.call(endpoint, {
      sessionId: agent.id, requestId, mode: 'queue', clientTimeZone: 'UTC', content: text('owner input'),
    }, new AbortController().signal)
    await agent.whenIdle()
    await setImmediate() // session/event observers are not awaited by the loop
  }

  await desktopPrompt('rpc-1')
  assert.deepEqual(outcomes, ['completed'])
  const base = { origin: 'user', harness: 'dsh', session_id: agent.id, turn_id: '1-1', cwd }
  assert.deepEqual(requests, [
    { ...base, event: 'prompt', prompt: 'owner input' }, { ...base, event: 'stop' },
  ])
  const inputs = modelInputs[0].filter(message => message.role === 'user')
  assert.deepEqual(inputs.map(m => m.source.kind), ['user', 'plugin:hindsight', 'plugin:' + plugin.name])
  assert.deepEqual(inputs.at(-1).content, text('fixture preference'))

  // DSH may label command-generated content 'user' with no desktop RPC.
  for (const source of [{ kind: 'user' }, { kind: 'schedule' }, { kind: 'goal' },
    { kind: 'plugin:fixture', form: 'recall' }]) {
    agent.followup(createUserMessage({ content: text('automatic'), source }))
    await agent.whenIdle()
  }
  assert.equal(requests.length, 2)
  assert.deepEqual(outcomes, Array(5).fill('completed'))

  finish = 'max-tokens'
  await desktopPrompt('rpc-2')
  finish = 'error'
  await desktopPrompt('rpc-3')
  assert.deepEqual(outcomes.slice(-2), ['max-tokens', 'error'])
  assert.deepEqual(requests.slice(2).map(r => r.event), ['prompt', 'prompt'])

  // The first stopping boundary can still admit another step. Cancelling at
  // the second boundary must not produce a successful preference submission.
  finish = 'stop'
  let boundaries = 0
  const remove = ctx.on('agent/turn-stopping', ({ agent }) => {
    if (++boundaries === 1) {
      agent.steer(createUserMessage({ content: text('continue'), source: { kind: 'goal' } }))
    } else {
      agent.cancel({ kind: 'user' })
    }
  })
  await desktopPrompt('rpc-4')
  remove()
  assert.equal(boundaries, 2)
  assert.equal(outcomes.at(-1), 'aborted')
  assert.deepEqual(requests.slice(4).map(r => r.event), ['prompt'])
  await desktopPrompt('rpc-5')
  assert.equal(outcomes.at(-1), 'completed')
  assert.deepEqual(requests.slice(5).map(r => r.event), ['prompt', 'stop'])
})
