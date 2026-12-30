'use strict'

// A disposable control-plane directory, a loopback port selected by the OS,
// and a Python fixture that cannot open a network socket or user database.
const assert = require('node:assert/strict')
const { execFileSync } = require('node:child_process')
const fs = require('node:fs/promises')
const http = require('node:http')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')
const { setTimeout: wait } = require('node:timers/promises')

const worker = String.raw`
import json, os, sys, time
from pathlib import Path

def audit(event, args):
    if event in ('socket.connect', 'sqlite3.connect', 'subprocess.Popen'):
        raise AssertionError('fixture is offline')
sys.addaudithook(audit)
owner, directory = sys.argv[1:]
assert sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.utf8_mode
assert Path(directory) == Path.cwd() / owner
assert owner in ('codex', 'dsh')
assert not os.environ.get('DSH_TEST_FIXTURE_SENTINEL')
data = json.loads(sys.stdin.buffer.read())
assert not {'owner', 'script', 'python', 'moduleDir', 'csrf'}.intersection(data)
mode = Path('mode').read_text() if Path('mode').is_file() else 'ok'
if mode == 'conflict':
    print(json.dumps({'ok':False,'error':'conflict','detail':'private-fixture'}))
    sys.exit(0)
if mode == 'error':
    print(json.dumps({'ok':False,'error':'private-fixture'}))
    sys.exit(0)
if mode == 'malformed':
    print('private-fixture')
if mode == 'exit':
    sys.exit('private-fixture')
if mode == 'large':
    print('x' * 1100000)
if mode == 'slow':
    Path('started').touch()
    time.sleep(0.7)
if mode == 'timeout':
    time.sleep(30)
result = {'ok':True, 'owner':owner if mode != 'foreign' else 'codex',
          'summary':{'action':data['action']}, 'extra':'private-fixture'}
if data['action'] != 'summary':
    result['items'] = [data]
print(json.dumps(result, ensure_ascii=False))
`

const version = '2026-01-01T15:22:17.123456+08:00'
const id = 'a'.repeat(32)
const create = { action: 'save', scope: '写作', text: '用简洁的句子。', localOnly: true }
const actions = [create, { ...create, id, version }, { action: 'remove', id, version },
  { action: 'toggle', enabled: false }, { action: 'sync' }, { action: 'extract' },
  { action: 'extract', mode: 'full' }, { action: 'extract', mode: 'incremental' }]
const api = '/api/local-preferences/'

async function fixture(t) {
  const base = await fs.realpath(os.tmpdir())
  const dir = await fs.mkdtemp(path.join(base, 'dsh api 测试 & '))
  const file = path.join(dir, 'local-api.cjs')
  const script = path.join(dir, 'synthetic worker.py')
  const config = path.join(dir, 'private-config.json')
  const mode = value => fs.writeFile(path.join(dir, 'mode'), value)
  let server
  t.after(async () => {
    if (server?.listening) await new Promise(resolve => server.close(resolve))
    delete require.cache[file]
    assert.equal(await fs.realpath(dir), dir)
    assert.equal(path.dirname(dir), base)
    await fs.rm(dir, { recursive: true, force: true })
  })
  await fs.copyFile(path.join(__dirname, '..', 'dashboard', 'local-api.cjs'), file)
  await fs.writeFile(script, worker)
  const executable = process.env.DSH_TEST_PYTHON || (process.platform === 'win32' ? 'python.exe' : 'python3')
  const python = await fs.realpath(execFileSync(executable, ['-I', '-B', '-X', 'utf8', '-c',
    'import sys; print(sys.executable)'], { encoding: 'utf8', windowsHide: true, timeout: 8000 }).trim())
  const specs = {}
  for (const owner of ['codex', 'dsh']) {
    const moduleDir = path.join(dir, owner)
    await fs.mkdir(moduleDir)
    specs[owner] = { python, script, moduleDir }
  }
  await fs.writeFile(config, JSON.stringify(specs))
  const { handle } = require(file)
  server = http.createServer(async (req, res) => {
    if (await handle(req, res)) return
    res.writeHead(404)
    res.end('{}')
  })
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  const { port } = server.address()
  const host = '127.0.0.1:' + port
  const headers = { host, origin: 'http://' + host, 'sec-fetch-site': 'same-origin',
    'x-preferences-client': 'dashboard-v3', 'content-type': 'application/json; charset=utf-8' }
  async function request(owner, data, overrides = {}) {
    const raw = overrides.raw || Buffer.from(JSON.stringify(data), 'utf8')
    const h = { ...headers, 'content-length': raw.length, ...overrides.headers }
    if (overrides.csrf) h['x-preferences-csrf'] = overrides.csrf
    for (const key in h) if (h[key] == null) delete h[key]
    return new Promise((resolve, reject) => {
      const req = http.request({ host: '127.0.0.1', port, agent: false, path: api + owner,
        method: overrides.method || 'POST', headers: h }, res => {
        let payload = ''
        res.setEncoding('utf8')
        res.on('error', reject)
        res.on('data', piece => { payload += piece })
        res.on('end', () => {
          try {
            if (res.statusCode !== 404) {
              assert.match(res.headers['cache-control'], /no-store/)
              assert.equal(res.headers['access-control-allow-origin'], undefined)
              assert.equal(res.headers['cross-origin-resource-policy'], 'same-origin')
              assert.match(res.headers['content-type'], /^application\/json/)
              assert.equal(payload.includes('private-fixture'), false)
              assert.equal(payload.includes('synthetic worker.py'), false)
            }
            resolve({ status: res.statusCode, body: JSON.parse(payload) })
          } catch (err) { reject(err) }
        })
      })
      req.on('error', reject)
      req.setTimeout(22000, () => req.destroy(new Error('fixture timed out')))
      req.end(raw)
    })
  }
  return { handle, request, mode, config, specs, dir, port, headers }
}

function denied(response, status, error) {
  assert.deepEqual(response, { status, body: { ok: false, error } })
}

test('owner-specific read and write flow with strict stdin and isolated interpreters', async t => {
  const { request, port } = await fixture(t)
  const keys = {}
  for (const owner of ['dsh', 'codex']) {
    const { status, body } = await request(owner, { action: 'summary' })
    assert.equal(status, 200)
    assert.match(body.csrf, /^[0-9a-f]{64}$/)
    assert.deepEqual(body, { ok: true, owner, summary: { action: 'summary' }, csrf: body.csrf })
    keys[owner] = body.csrf
    const host = 'localhost:' + port
    const list = await request(owner, { action: 'list' }, { headers: { host, origin: 'http://' + host } })
    assert.deepEqual(list.body, { ok: true, owner, summary: { action: 'list' }, items: [{ action: 'list' }], csrf: body.csrf })
  }
  assert.notEqual(keys.dsh, keys.codex)
  for (const owner of ['codex', 'dsh']) {
    const other = owner === 'codex' ? 'dsh' : 'codex'
    for (const data of actions) {
      for (const csrf of ['', 'not-a-token', keys[other]]) denied(await request(owner, data, { csrf }), 403, 'csrf')
      const response = await request(owner, data, { csrf: keys[owner] })
      assert.deepEqual(response, { status: 200, body: { ok: true, owner, items: [data],
        summary: { action: data.action }, csrf: keys[owner] } })
    }
  }
})

test('only exact local requests can reach either profile, other routes still use the host', async t => {
  const { request, handle, port, headers } = await fixture(t)
  const data = { action: 'summary' }
  for (const url of ['/', '/api/banks', api + 'other', api + 'dsh/', api + 'codex?args', api + 'codex%2Fa']) {
    assert.equal(await handle({ url }, {}), false)
  }
  for (const method of ['GET', 'OPTIONS', 'PUT']) denied(await request('dsh', data, { method }), 403, 'forbidden')
  for (const invalid of [
    { origin: null }, { origin: 'null' }, { origin: 'http://localhost:' + port },
    { host: 'example.invalid:' + port, origin: 'http://example.invalid:' + port },
    { host: '127.0.0.1:1', origin: 'http://127.0.0.1:1' },
    { 'sec-fetch-site': 'cross-site' }, { 'sec-fetch-site': null },
    { 'x-preferences-client': null }, { 'x-preferences-client': 'bad' }, { 'x-forwarded-host': headers.host },
  ]) denied(await request('codex', data, { headers: invalid }), 403, 'forbidden')
  const peer = { remoteAddress: '127.0.0.1', localAddress: '127.0.0.1', localPort: port }
  for (const change of [{ remoteAddress: '192.0.2.1' }, { localAddress: '0.0.0.0' }, { localPort: port + 1 }]) {
    const res = { writeHead(status) { this.status = status }, end(data) { this.data = JSON.parse(data) } }
    assert.equal(await handle({ url: api + 'codex', method: 'POST', headers,
      socket: { ...peer, ...change }, rawHeaders: [] }, res), true)
    assert.deepEqual(res.data, { ok: false, error: 'forbidden' })
  }
})

test('actions have closed schemas, bounded sizes, strict JSON and required edit versions', async t => {
  const { request } = await fixture(t)
  for (const body of [null, 0, [], {}, { action: 'unknown' }, { action: 'list', owner: 'codex' },
    { action:'extract',mode:'all' }, { action:'extract',mode:null }, { action:'extract',mode:'full',force:true },
    { ...create, python: 'private-fixture' }, { ...create, moduleDir: 'private-fixture' }, { ...create, script: 'private-fixture' },
    { ...create, text: '中'.repeat(121) }, { ...create, text: 'a\nb' }, { ...create, scope: ' ' },
    { ...create, localOnly: 'false' }, { ...create, id }, { ...create, version }, { ...create, id, version: 'bad' },
    { action: 'remove' }, { action: 'remove', id, version: false }, { action: 'remove', id: 'xyz', version },
    { action: 'toggle', enabled: 0 }, { action: 'summary', path: 'private-fixture' }]) {
    denied(await request('dsh', body), 400, 'invalid')
  }
  const data = { action: 'summary' }
  for (const raw of [Buffer.from('{invalid'), Buffer.from([0xff, 0xff])]) {
    denied(await request('dsh', data, { raw }), 400, 'invalid')
  }
  for (const headers of [{ 'content-type': 'text/plain' }, { 'content-type': null },
    { 'content-encoding': 'gzip' }, { 'content-length': null, 'transfer-encoding': 'chunked' }]) {
    denied(await request('dsh', data, { headers }), 400, 'invalid')
  }
  denied(await request('dsh', data, { raw: Buffer.alloc(4097) }), 413, 'invalid')
})

test('private config, subprocess failures and foreign responses cannot leak details', async t => {
  const { request, mode, config, specs } = await fixture(t)
  const read = () => request('dsh', { action: 'summary' })
  for (const failure of ['malformed', 'error', 'exit', 'large', 'foreign']) {
    await mode(failure)
    denied(await read(), 503, 'unavailable')
  }
  await mode('conflict')
  denied(await read(), 409, 'conflict')
  await mode('ok')
  for (const spec of [{ script: 'private-fixture' }, { python: 'python' }, { moduleDir: '.' }, { unexpected: 1 }]) {
    await fs.writeFile(config, JSON.stringify({ dsh: { ...specs.dsh, ...spec } }))
    denied(await read(), 503, 'unavailable')
  }
  await fs.unlink(config)
  denied(await read(), 503, 'unavailable')
})

test('a concurrent write to the same profile is refused and the slot recovers', async t => {
  const { request, mode, dir } = await fixture(t)
  const { body } = await request('dsh', { action: 'list' })
  const write = () => request('dsh', create, { csrf: body.csrf })
  await mode('slow')
  const prior = write()
  for (let i = 0; i < 100; i++) {
    if (await fs.stat(path.join(dir, 'started')).catch(() => null)) break
    await wait(20)
  }
  denied(await write(), 429, 'busy')
  assert.equal((await prior).status, 200)
  await mode('ok')
  assert.equal((await write()).status, 200)
})

test('a stalled worker is killed after the 15-second deadline', { timeout: 27000 }, async t => {
  const { request, mode } = await fixture(t)
  await mode('timeout')
  denied(await request('codex', { action: 'summary' }), 504, 'timeout')
})
