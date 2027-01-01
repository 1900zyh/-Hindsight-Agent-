// Offline SDK route for pg_prompt only. The caller blocks network and stages
// the pinned plugin, with HOME, profile, configuration and cwd in the fixture.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { isAbsolute, join } from 'node:path'
import { performance } from 'node:perf_hooks'
import { setImmediate } from 'node:timers/promises'
import { pathToFileURL } from 'node:url'

const services = ['dsh-session-data-persisted', 'dsh-session-store', 'dsh-session-projection', 'dsh-agent',
  'dsh-system-prompt', 'dsh-tools', 'dsh-tool-registry-native', 'dsh-agent-loop']
const text = value => [{ type: 'text', text: value }]

export function checkMemoryMessages(messages) {
  const owned = messages.filter(row => row.source?.kind === 'plugin:hindsight')
  const injections = owned.filter(row => row.source.form === 'recall')
  for (const retired of owned.filter(row => row.source.form !== 'recall')) {
    assert.deepEqual(retired.source, { kind: 'plugin:hindsight', form: 'retired-recall' })
    assert.equal(retired.role, 'user')
    assert.deepEqual(retired.content, text('此前召回上下文已停用。'))
  }
  return injections
}

export function checkInput(messages, id, query) {
  const latest = messages.findLast(row => row.source?.kind === 'user')
  assert.equal(latest?.source.rpcId, id)
  assert.deepEqual(latest.content, text(query))
  const injections = checkMemoryMessages(messages)
  assert.equal(injections.length, 1, 'missing or repeated recall at model input')
  const [message] = injections
  assert.ok(messages.indexOf(message) > messages.indexOf(latest))
  assert.equal(message.role, 'user')
  assert.equal(message.source.form, 'recall')
  assert.equal(message.content.length, 1)
  const [part] = message.content
  assert.equal(part.type, 'text')
  assert.ok(typeof part.text === 'string' && part.text.length > 0)
  return part.text
}

export async function createSession(root, entry, cwd) {
  assert.ok(isAbsolute(root))
  const modules = {}, versions = {}
  for (const key of ['cordis', 'dsh-llm', 'dsh-api-session-controller', ...services]) {
    const pkg = JSON.parse(readFileSync(join(root, key, 'package.json'), 'utf8'))
    assert.equal(pkg.name, '@deepseek-ai/' + key)
    versions[key] = pkg.version
    modules[key] = await import(pathToFileURL(join(root, key, 'lib', 'index.js')).href)
  }
  const { createUserMessage } = modules['dsh-llm']
  const { SessionController } = modules['dsh-api-session-controller']
  const { apply } = await import(pathToFileURL(entry).href)
  const ctx = new modules.cordis.Context()
  const close = () => ctx.fiber.dispose()
  const calls = [], outcomes = []
  try {
    ctx.provide('llm', {
      async prepareCall(config) {
        return {
          config, adapterDefaults: {},
          async *stream({ messages }) {
            calls.push({ at: performance.now(), messages: structuredClone(messages) })
            yield { type: 'block-start', index: 0, blockType: 'text' }
            yield { type: 'text-delta', index: 0, text: 'ok' }
            yield { type: 'block-end', index: 0, block: { type: 'text', text: 'ok' } }
            yield { type: 'finish', reason: { kind: 'stop' } }
          },
        }
      },
    })
    for (const key of services) {
      const service = modules[key]
      await ctx.plugin(service.default ?? service, key === 'dsh-tool-registry-native' ? { allow: [] } : {}).await()
    }
    ctx.on('session/event', (_, event) => {
      if (event.type === 'turn/end') outcomes.push(event.data.reason.kind)
    })
    await ctx.plugin({ name: 'hindsight', apply }).await()
    assert.equal(ctx.get('sessionPersistence'), undefined)
    const open = () => ctx.agents.create({ meta: { cwd }, agentOptions: { provider: 'fixture', model: 'fake' } })
    const original = await open()
    const history = []
    async function submit(id, query, fresh = false) {
      const { agent } = fresh ? await open() : original
      assert.equal(agent.id === original.agent.id, !fresh)
      const endpoint = {
        ctx: { invocation: { peer: { principal: { kind: 'owner' } } } },
        commands: {
          prompt({ content }, source) {
            assert.equal(source.kind, 'user')
            assert.equal(source.rpcId, id)
            agent.followup(createUserMessage({ content, source }))
            return { accepted: true }
          },
        },
      }
      const start = performance.now()
      await SessionController.prototype.prompt.call(endpoint, {
        sessionId: agent.id, requestId: id, mode: 'queue', clientTimeZone: 'UTC', content: text(query),
      }, new AbortController().signal)
      await agent.whenIdle()
      await setImmediate()
      assert.deepEqual(outcomes.splice(0), ['completed'])
      assert.equal(calls.length, 1)
      const { at, messages } = calls.pop()
      const users = messages.filter(m => m.source?.kind === 'user')
      const prompts = fresh ? [] : history
      prompts.push({ id, content: text(query) })
      assert.deepEqual(users.map(m => ({ id: m.source.rpcId, content: m.content })), prompts)
      return { id, ms: at - start, context: checkInput(messages, id, query), versions }
    }
    return { submit, close }
  } catch (error) {
    await close()
    throw error
  }
}
