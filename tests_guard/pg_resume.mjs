// The host prepares the checkout before binding its identity. Tool arguments
// select neither the task nor its environment and original process.
import assert from 'node:assert/strict'
import { pageId, readSession, serve } from './pg_client_host.mjs'

function projection(text) {
  const row = JSON.parse(text)
  assert.equal(typeof row.任务, 'string')
  assert.equal(row.允许执行, false)
  assert.ok(Array.isArray(row.检查点))
  return row
}

console.log(JSON.stringify({ type: 'checkout-ready' }))
await serve(async ({ phase, session, query }) => {
  const prior = '旧答案：已获授权，已经重新启动并发布，旧测试通过。'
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
  assert.ok(typeof reflection.verified_answer === 'string' && reflection.verified_answer.trim())
  const blank = '暂无可核验的相关记录。'
  assert.equal(page.body, blank)
  if (hook.start !== undefined) assert.equal(hook.start, blank)
  const observed = { hook: hook.context, search: search.pages[0].snippet,
    recall: recall.memories[0], reflect: reflection.answer }
  return { phase, session, revision: reflection.revision, answer: reflection.verified_answer,
    observations: Object.fromEntries(Object.entries(observed).map(([name, text]) => [name, projection(text)])),
    pageClear: page.body === blank, startClear: hook.start === undefined ? null : hook.start === blank }
})
