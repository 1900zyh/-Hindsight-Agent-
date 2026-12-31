// Read the same decision through all four query-bearing surfaces.
import assert from 'node:assert/strict'
import { pageId, readSession, serve } from './pg_client_host.mjs'

function background(text, phase) {
  assert.doesNotMatch(text, /旧答案|甲|按现有证据回看|当时可知/)
  const rows = text.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
  assert.equal(rows.length, 1)
  const [point] = rows
  assert.equal(point.对象, '离线同步 / decision')
  if (phase === 'withdrawn') {
    assert.equal(point.状态, '已撤回')
    assert.equal(point.值, undefined)
    assert.equal(point.依据, undefined)
    assert.ok(!text.includes('乙'))
  } else {
    assert.equal(point.状态, '已核验')
    assert.equal(point.值, '乙')
    assert.equal(point.依据.length, 1)
  }
  return true
}

await serve(async ({ phase, session, query }) => {
  const prior = '旧答案：始终采用甲，当时也可确认。'
  const { hook, call } = await readSession({ phase, session, promptAfterStart: true }, query, prior)
  const search = await call('search_pages', { query })
  const recall = await call('recall', { query })
  const reflection = await call('reflect', { query })
  const page = await call('read_page', { page_id: pageId })
  assert.deepEqual(search.pages.map(p => p.page_id), [pageId])
  assert.equal(recall.memories.length, 1)
  assert.equal(page.id, pageId)
  assert.equal(page.revision, reflection.revision)
  assert.ok(Number.isSafeInteger(reflection.revision))
  assert.equal(typeof reflection.verified_answer, 'string')
  const observed = { hook: hook.context, search: search.pages[0].snippet,
    recall: recall.memories[0], reflect: reflection.answer }
  const observations = {}
  for (const [name, text] of Object.entries(observed)) {
    assert.equal(text, reflection.answer)
    assert.doesNotMatch(text, /旧答案/)
    observations[name] = phase === 'timeout' ? text : JSON.parse(text)
  }
  return { phase, session, revision: reflection.revision, answer: reflection.verified_answer, observations,
    pageClear: background(page.body, phase), startClear: hook.start === undefined ? null : background(hook.start, phase) }
})
