// Local channel lifetime checks with synthetic trusted callbacks and scope.
import assert from 'node:assert/strict'
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { identity } from '../memory_guard/bridge/identity.mjs'

const bounded = { timeout: 7000 }
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done }); return { promise, resolve } }
let sequence = 0
async function fixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'guard-dsh-host-read-')), cwd = join(root, 'work')
  mkdirSync(cwd)
  const config = join(root, 'synthetic.json')
  writeFileSync(config, JSON.stringify({ mapPathToBank: { [cwd]: 'synthetic-project' },
    harnesses: { dsh: { memoryGuardIdentities: {
      'synthetic-project': identity('dsh', 'synthetic-project', cwd),
    } } } }))
  const previous = process.env
  process.env = { ...previous, MEMORY_GUARD_HOME: root, HINDSIGHT_CONFIG: config, MEMORY_GUARD_ENABLED: '1' }
  t.after(() => { process.env = previous; rmSync(root, { recursive: true, maxRetries: 4 }) })
  const host = await import('../memory_guard/bridge/host.mjs?read-lifetime-' + ++sequence)
  t.after(() => host.close())
  const reflect = host.readTools({ string: () => ({}) }, 'dsh', () => cwd)
    .find(tool => tool.name === 'hindsight_reflect')
  return { host, reflect }
}
const context = () => ({ revision: 7, context: 'SYNTHETIC-CURRENT', method: 'record', answer: '7' })
const revision = () => ({ revision: 7, context: '' })
const assertRejected = result => {
  assert.equal(result.isError, true)
  assert.equal(JSON.stringify(result).includes('SYNTHETIC-CURRENT'), false)
  assert.equal(JSON.stringify(result).includes('verified_answer'), false)
}

test('host close while revision callback ignores cancellation cannot deliver prior context', bounded, async t => {
  const { host, reflect } = await fixture(t), entered = deferred(), release = deferred()
  let signal
  host.bind(async (_, operation, query, options) => {
    if (operation === 'context') return context()
    signal = options.signal; entered.resolve(); await release.promise
    return revision()
  })
  const reading = reflect.handler({ query: 'version' })
  try {
    await entered.promise
    host.close()
    assert.equal(signal.aborted, true)
    release.resolve()
    assertRejected(await reading)
    assertRejected(await reflect.handler({ query: 'version' }))
  } finally { release.resolve() }
})

test('host close during context rejects late success before a revision lookup', bounded, async t => {
  const { host, reflect } = await fixture(t), entered = deferred(), release = deferred(), calls = []
  host.bind(async (_, operation, query, { signal }) => {
    calls.push(operation); entered.resolve(signal); await release.promise
    return operation === 'context' ? context() : revision()
  })
  const reading = reflect.handler({ query: 'version' })
  try {
    const signal = await entered.promise
    host.close(); release.resolve()
    assert.equal(signal.aborted, true)
    assertRejected(await reading)
    assert.deepEqual(calls, ['context'])
  } finally { release.resolve() }
})

test('a callback closing its channel before returning a revision cannot publish', bounded, async t => {
  const { host, reflect } = await fixture(t)
  host.bind((_, operation) => {
    if (operation === 'context') return context()
    host.close()
    return revision()
  })
  assertRejected(await reflect.handler({ query: 'version' }))
})

test('read timeout aborts the active callback and late success cannot revive the channel', bounded, async t => {
  const { host, reflect } = await fixture(t), entered = deferred(), release = deferred()
  let calls = 0
  host.bind(async (_, operation, query, { signal }) => {
    calls++; entered.resolve(signal); await release.promise
    return operation === 'context' ? context() : revision()
  })
  const reading = reflect.handler({ query: 'version' })
  try {
    const signal = await entered.promise
    assertRejected(await reading)
    assert.equal(signal.aborted, true)
    release.resolve()
    await new Promise(resolve => setImmediate(resolve))
    assertRejected(await reflect.handler({ query: 'version' }))
    assert.equal(calls, 1)
  } finally { release.resolve() }
})

test('successful context revision pairs have separate signals and retain the channel', bounded, async t => {
  const { host, reflect } = await fixture(t), signals = [], operations = []
  host.bind((_, operation, query, { signal }) => {
    assert.equal(signal.aborted, false)
    signals.push(signal); operations.push(operation)
    return operation === 'context' ? context() : revision()
  })
  for (let index = 0; index < 2; index++) {
    const result = await reflect.handler({ query: 'version' })
    assert.equal(result.isError, undefined)
    assert.equal(JSON.parse(result.content[0].text).verified_answer, '7')
  }
  assert.deepEqual(operations, ['context', 'revision', 'context', 'revision'])
  assert.equal(new Set(signals).size, 4)
  assert.ok(signals.every(signal => signal.aborted))
})

test('closed host cannot bind a new reader or invoke the previous callback', bounded, async t => {
  const { host, reflect } = await fixture(t)
  let calls = 0
  host.bind(() => { calls++; return context() })
  host.close()
  assert.throws(() => host.bind(() => revision()))
  assertRejected(await reflect.handler({ query: 'version' }))
  assert.equal(calls, 0)
})
