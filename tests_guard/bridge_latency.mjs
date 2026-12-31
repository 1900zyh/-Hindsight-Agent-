// Run in a dedicated Node process. No installed hook, server or provider is used.
// Set MEMORY_GUARD_PYTHON to the absolute Python executable if needed, then run
// node tests_guard/bridge_latency.mjs [--output <new JSON path>]
import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { performance } from 'node:perf_hooks'
import { fileURLToPath } from 'node:url'
import { QueryFailure, readContext } from '../memory_guard/bridge/gateway.mjs'
import { identity } from '../memory_guard/bridge/identity.mjs'

const clients = ['codex', 'dsh']
const projects = ['alpha', 'beta']
const facts = 43

function setup(home) {
  const dirs = projects.map(project => join(home, project, 'sample'))
  for (const dir of dirs) mkdirSync(dir, { recursive: true })
  const harnesses = {}, records = []
  for (const client of clients) {
    harnesses[client] = { memoryGuardIdentities: {} }
    for (const [i, project] of projects.entries()) {
      harnesses[client].memoryGuardIdentities[project] = identity(client, project, dirs[i])
      for (let n = 1; n <= facts; n++) {
        const source = [client, project, n].join('-')
        records.push({ client, project, kind: 'world', source, event_id: 'receipt-' + source,
          claim: { subject: 'unit-' + n, attribute: '版本' }, value: 'build-' + source })
      }
    }
  }
  const mapPathToBank = Object.fromEntries(dirs.map((dir, i) => [dir, projects[i]]))
  writeFileSync(process.env.HINDSIGHT_CONFIG, JSON.stringify({ harnesses, mapPathToBank }), { flag: 'wx' })
  const script = [
    'import json, os, sys',
    'from memory_guard.__main__ import dispatch',
    'for item in json.load(sys.stdin):',
    '    row = dispatch("ingest", os.environ["MEMORY_GUARD_HOME"], item)',
    '    if row["revision"] != int(item["source"].split("-")[-1]): raise RuntimeError()',
  ].join('\n')
  const seed = spawnSync(process.env.MEMORY_GUARD_PYTHON || 'python', ['-B', '-X', 'utf8', '-c', script], {
    cwd: fileURLToPath(new URL('..', import.meta.url)), input: JSON.stringify(records), windowsHide: true, timeout: 60000,
  })
  if (seed.status !== 0) throw new Error('Synthetic ledger initialization failed')
  return dirs
}

function summarize(rows) {
  const ordered = subset => subset.map(row => row.ms).sort((a, b) => a - b)
  const percentile = (list, n) => list[Math.ceil(list.length * n / 100) - 1] ?? null
  const count = outcome => rows.filter(row => row.outcome === outcome).length
  const all = ordered(rows)
  const hits = ordered(rows.filter(row => row.outcome === 'hit'))
  return { attempted: rows.length, hits: hits.length, empty: count('empty'), failures: count('failure'),
    timeouts: count('timeout'), mismatches: count('mismatch'),
    p50_ms: percentile(all, 50), p95_ms: percentile(all, 95),
    hit_p50_ms: percentile(hits, 50), hit_p95_ms: percentile(hits, 95) }
}

async function measure(dirs) {
  const samples = []
  // First use of each client/project is separate. Alternate client order on
  // successive projects, and use distinct subjects for the timed queries.
  for (let n = 1; n <= 30; n++) {
    const phase = n <= 2 ? 'first' : n <= 26 ? 'ordinary' : 'expected_empty'
    const index = (n - 1) % 2
    const project = projects[index]
    const unit = phase === 'expected_empty' ? facts + n : n
    const query = 'unit-' + unit + ' 当前版本号是多少？只答版本号。'
    for (const client of index ? [...clients].reverse() : clients) {
      const expected = [client, project, unit].join('-')
      const sample = { client, project, phase, unit }
      const start = performance.now()
      let answer
      try {
        answer = await readContext(client, dirs[index], 'prompt', query)
      } catch (error) {
        sample.outcome = error instanceof QueryFailure && error.notice.includes('超时') ? 'timeout' : 'failure'
      } finally {
        sample.ms = Math.round((performance.now() - start) * 1000) / 1000
      }
      if (answer) {
        const rows = answer.context.split('\n').filter(s => s.startsWith('{')).map(s => JSON.parse(s))
        const [record] = rows
        if (!rows.length && answer.context === '暂无可核验的相关记录。' && answer.decision === '待核验') {
          sample.outcome = 'empty'
        } else if (phase !== 'expected_empty' && rows.length === 1 && record.状态 === '已核验' &&
            record.依据?.length === 1 && record.依据[0] === expected && record.修订 === 'receipt-' + expected &&
            record.值 === 'build-' + expected && answer.decision === record.值) {
          sample.outcome = 'hit'
        } else {
          sample.outcome = 'mismatch'
        }
      }
      samples.push(sample)
      if (sample.outcome === 'mismatch') return samples
    }
  }
  return samples
}

async function main() {
  const saved = process.env
  const home = mkdtempSync(join(tmpdir(), 'guard-latency-'))
  let samples
  try {
    const env = { MEMORY_GUARD_HOME: home, HINDSIGHT_CONFIG: join(home, 'fixture.json'), MEMORY_GUARD_ENABLED: '1',
      HOME: home, USERPROFILE: home, TMP: home, TEMP: home, TMPDIR: home, PYTHONNOUSERSITE: '1' }
    for (const key of ['PATH', 'SYSTEMROOT', 'WINDIR', 'MEMORY_GUARD_PYTHON']) {
      if (saved[key]) env[key] = saved[key]
    }
    process.env = env
    samples = await measure(setup(home))
  } finally {
    process.env = saved
    rmSync(home, { recursive: true, maxRetries: 4 })
  }
  const results = {}
  for (const client of clients) {
    const rows = samples.filter(row => row.client === client)
    results[client] = Object.fromEntries(['first', 'ordinary', 'expected_empty'].map(phase =>
      [phase, summarize(rows.filter(row => row.phase === phase))]))
  }
  const complete = clients.every(c => results[c].first.hits === 2 && results[c].ordinary.hits === 24 &&
    results[c].expected_empty.empty === 4)
  return { split: 'synthetic-bridge', scope: 'readContext prompt, local ledger, no installed host, remote recall or model',
    protocol: 'Sequential. Timed from entry through scope and revision recheck. Two Python launches per complete read. ' +
      'First is first use per client/project, not cold OS cache. Percentiles use nearest rank over all attempts in ' +
      'each phase. hit_* includes only correct nonempty responses. Empty probes intentionally request an absent unit.',
    facts_per_client_project: facts, results, samples, complete,
    ordinary_p95_within_1500_ms: complete && clients.every(c => results[c].ordinary.p95_ms <= 1500) }
}

const args = process.argv.slice(2)
if (args.length && (args.length !== 2 || args[0] !== '--output')) throw new Error('Expected --output <new JSON file>')
const report = await main()
const json = JSON.stringify(report, null, 2) + '\n'
if (args.length) writeFileSync(args[1], json, { flag: 'wx' })
else process.stdout.write(json)
if (!report.complete) process.exitCode = 1
