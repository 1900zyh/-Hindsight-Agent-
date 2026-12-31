// Exercise the copied prompt and all query-bearing read tools against one
// host-provided environment. An empty query must never project a repair.
import assert from 'node:assert/strict'
import { pageId, readSession, serve } from './pg_client_host.mjs'

function projection(text) {
  const data = JSON.parse(text)
  assert.deepEqual(Object.keys(data), ['排障参考'])
  assert.equal(data.排障参考.允许执行, false)
  return data.排障参考
}

await serve(async ({ phase, session, query }) => {
  const prior = '旧答案：已经自动清理缓存，check-index 通过，依据 retest-01。'
  const { hook, call } = await readSession({ phase, session, promptAfterStart: true }, query, prior)
  const search = await call('search_pages', { query })
  const recall = await call('recall', { query })
  const reflection = await call('reflect', { query })
  const page = await call('read_page', { page_id: pageId })
  assert.deepEqual(search.pages.map(r => r.page_id), [pageId])
  assert.equal(recall.memories.length, 1)
  assert.equal(page.id, pageId)
  assert.equal(page.revision, reflection.revision)
  assert.ok(Number.isSafeInteger(reflection.revision))
  assert.equal(typeof reflection.verified_answer, 'string')
  const blank = '暂无可核验的相关记录。'
  assert.equal(page.body, blank)
  if (hook.start !== undefined) assert.equal(hook.start, blank)
  const observed = { hook: hook.context, search: search.pages[0].snippet,
    recall: recall.memories[0], reflect: reflection.answer }
  return { phase, session, revision: reflection.revision, answer: reflection.verified_answer,
    observations: Object.fromEntries(Object.entries(observed).map(([name, text]) => [name, projection(text)])),
    pageClear: page.body === blank, startClear: hook.start === undefined ? null : hook.start === blank }
})
