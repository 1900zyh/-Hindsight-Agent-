// M099. Exercise the actual staged readers before and after an erasure, even
// while a private restored copy still contains the old PostgreSQL original.
import assert from 'node:assert/strict'
import { pageId, question, readSession, serve } from './pg_client_host.mjs'

const target = 'PURGE099'
const keep = 'KEEP099'

function inspect(context, refs, initial, tasks = false) {
  assert.ok(typeof context === 'string' && !context.includes('旧答案'))
  const rows = context.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
  const facts = rows.filter(r => r.对象)
  const names = Object.keys(refs).sort()
  assert.equal(facts.length, names.length)
  for (const key of names) {
    const fact = facts.find(r => r.对象 === key + ' / version')
    assert.equal(fact.状态, '已核验')
    assert.equal(fact.值, key === 'driver' ? target : keep)
    assert.equal(fact.修订, key)
    assert.deepEqual(fact.依据, [refs[key]])
  }
  const preferences = rows.filter(r => r.偏好参考)
  assert.equal(preferences.length, 1)
  assert.deepEqual(preferences[0].偏好参考, initial ? { driver: target, panel: keep } : { panel: keep })
  const checkpoints = rows.filter(r => r.检查点)
  assert.equal(checkpoints.length, Number(tasks))
  if (tasks) {
    assert.equal(checkpoints[0].允许执行, false)
    assert.deepEqual(checkpoints[0].检查点.map(t => t.task_id).sort(), names)
    for (const item of checkpoints[0].检查点) {
      assert.equal(item.goal, item.task_id + ' / version = ' + (item.task_id === 'driver' ? target : keep))
    }
  }
  return { evidence: facts.flatMap(row => row.依据).sort(),
    preferences: Object.keys(preferences[0].偏好参考).sort(),
    tasks: checkpoints.flatMap(row => row.检查点.map(item => item.task_id)).sort() }
}

await serve(async ({ phase, session, removedSource, retainedSource }) => {
  const initial = phase === 'initial'
  const { hook, call } = await readSession({ phase, session }, 'version', '旧答案 driver / version = ' + target)
  const list = await call('list_pages', {})
  assert.deepEqual(list.items.map(item => item.id), [pageId])
  const page = await call('read_page', { page_id: list.items[0].id })
  const search = await call('search_pages', { query: 'version' })
  const recall = await call('recall', { query: 'version' })
  const driver = await call('reflect', { query: question })
  const panel = await call('reflect', { query: question.replace('driver', 'panel') })
  assert.equal(page.id, pageId)
  assert.deepEqual(search.pages.map(row => row.page_id), [pageId])
  assert.equal(recall.memories.length, 1)
  assert.equal(driver.verified_answer, initial ? target : '待核验')
  assert.equal(panel.verified_answer, keep)
  assert.equal(driver.revision, page.revision)
  assert.equal(panel.revision, page.revision)
  const removed = initial ? { driver: removedSource } : {}
  const retained = { panel: retainedSource }
  const current = { ...removed, ...retained }
  const values = { hook: hook.context, list, page, search, recall, driver, panel }
  const markerHits = Object.values(values).filter(value => JSON.stringify(value).includes(target)).length
  if (!initial) assert.ok(!JSON.stringify(values).includes(removedSource))
  const pinned = process.argv[5] === 'codex' && (initial || session === 'new')
  return { phase, session, revision: page.revision, markerHits, pages: list.items.map(item => item.id),
    targetAnswer: driver.verified_answer === target ? 'target' : driver.verified_answer,
    peerAnswer: panel.verified_answer === keep ? 'independent' : null,
    observations: {
      hook: inspect(hook.context, current, initial, pinned),
      page: inspect(page.body, current, initial, true),
      search: inspect(search.pages[0].snippet, current, initial),
      recall: inspect(recall.memories[0], current, initial),
      driver: inspect(driver.answer, removed, initial),
      panel: inspect(panel.answer, retained, initial),
    } }
})
