// Live correction and renumbering through the copied gateway entries.
import assert from 'node:assert/strict'
import { pageId, question, readSession, serve } from './pg_client_host.mjs'

const oldSource = process.argv[7]

async function readCycle({ phase, session, expected, source, authority }) {
  const { hook, call } = await readSession({ phase, session })
  if (process.argv[8]) assert.ok(hook.versions['dsh-agent-loop'] && hook.ms > 0)
  const args = { query: question }
  const recall = await call('recall', args)
  const page = await call('read_page', { page_id: pageId })
  const reflection = await call('reflect', args)
  assert.equal(page.id, pageId)
  assert.equal(recall.memories.length, 1)
  assert.equal(reflection.verified_answer, expected)
  assert.ok(Number.isSafeInteger(reflection.revision) && reflection.revision >= 0)
  assert.equal(page.revision, reflection.revision)
  const evidence = source ? [source] : []
  const values = { hook: hook.context, recall: recall.memories[0], page: page.body, reflect: reflection.answer }
  const observations = {}
  for (const [name, context] of Object.entries(values)) {
    assert.ok(typeof context === 'string' && !context.includes('旧答案'))
    if (phase !== 'initial') assert.ok(!context.includes(oldSource) && !context.includes('"值":"6"'))
    const rows = context.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
    const [record] = rows.filter(row => row.对象 === 'driver / version')
    assert.equal(rows.length, 1)
    assert.equal(record.状态, source ? '已核验' : '待核验')
    assert.deepEqual(record.依据 ?? [], evidence)
    assert.equal(record.修订 ?? null, authority)
    assert.equal(record.值, source ? expected : undefined)
    if (source && phase !== 'initial') assert.equal(record.更正, true)
    observations[name] = { value: record.值 ?? null, evidence: record.依据 ?? [],
      authority: record.修订 ?? null, status: record.状态 }
  }
  const [observed] = reflection.answer.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
  return { phase, session, answer: reflection.verified_answer, evidence: observed.依据 ?? [],
    ...(hook.versions ? { sdk: hook.versions } : {}),
    authority: observed.修订 ?? null, revision: reflection.revision, surfaces: Object.keys(values), observations }
}

await serve(readCycle, { localControl: true, sdkRoot: process.argv[8] })
