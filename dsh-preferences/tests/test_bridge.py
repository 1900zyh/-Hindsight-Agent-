"""Offline end-to-end check of the packaged Cordis plugin and Python hook."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import shutil
from socketserver import TCPServer
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')
BANK = 'personal-preferences-dsh'
PREFIX = '/v1/default/banks/' + BANK


class Mirror(BaseHTTPRequestHandler):
    """One in-memory bank, supporting only creation, one write and readback."""

    def log_message(self, *args):
        pass

    def respond(self, status, body):
        data = json.dumps(body).encode('utf8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def route(self):
        state = self.server
        size = int(self.headers.get('Content-Length', '0'))
        body = json.loads(self.rfile.read(size)) if size else {}
        state.calls.append((self.command, self.path, body))
        if not self.path.startswith(PREFIX):
            return self.respond(403, {})
        path = self.path[len(PREFIX):]
        if self.command == 'PUT' and path == '' and not state.config:
            state.config.update(body)
            return self.respond(200, {'bank_id': BANK, 'name': body['name']})
        if path == '/config' and self.command in ('GET', 'PATCH'):
            if not state.config:
                return self.respond(404, {'detail': f"Bank '{BANK}' not found"})
            state.config.update(body.get('updates', {}))
            return self.respond(200, {'bank_id': BANK, 'config': state.config, 'overrides': state.config})
        if self.command == 'POST' and path == '/memories':
            state.entry, = body['items']
            return self.respond(200, {'bank_id': BANK, 'async': False, 'items_count': 1, 'success': True})
        item = state.entry
        if self.command == 'GET' and path.startswith('/documents/'):
            if not item or path != '/documents/' + item['document_id']:
                return self.respond(404, {'detail': 'Document not found'})
            return self.respond(200, {'bank_id': BANK, 'id': item['document_id'], 'tags': item['tags'],
                                      'document_metadata': item['metadata'], 'memory_unit_count': 1,
                                      'original_text': item['content']})
        if self.command == 'GET' and item and path == '/memories/list?document_id=' + item['document_id'] + '&limit=2':
            fact = {'document_id': item['document_id'], 'tags': item['tags'], 'text': item['content'],
                    'fact_type': 'world', 'state': 'valid'}
            return self.respond(200, {'items': [fact], 'total': 1})
        return self.respond(400, {})

    do_GET = do_PUT = do_PATCH = do_POST = route


# All imports resolve relative to the temporary deployment. The runtime uses
# its default execFile and runs the unmodified hook once per accepted event.
DRIVER = r"""
import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import { createDshHooks, createRuntime, name } from './plugin.mjs'

const { invoke } = createRuntime()
const trace = []
const hooks = createDshHooks(async (event, signal) => {
  const reply = await invoke(event, signal)
  trace.push([event.session_id, event.event, reply !== null])
  return reply
})
async function turn(id, project, prompt, { child = false, dispose = false } = {}) {
  const header = { id, cwd: resolve(project), isSeeded: false }
  if (child) header.origin = 'subagent'
  const agent = { session: { header, inheritedEventCount: 0 } }
  const message = { id: 'input-' + id, role: 'user', source: { kind: 'user', rpcId: 'rpc-' + id },
    content: [{ type: 'text', text: prompt }] }
  hooks.inserted({ agent, message })
  const messages = [message]
  const result = await hooks.preStep({ agent, messages, turn: 1, step: 1,
    signal: new AbortController().signal }, async () => ({ kind: 'enter', messages }))
  assert.equal(result.messages[0], message)
  for (const data of result.messages) {
    await hooks.sessionEvent(agent.session, { type: 'user/message', data })
  }
  if (dispose) hooks.disposed({ agent })
  await hooks.sessionEvent(agent.session, { type: 'turn/end',
    data: { turn: 1, reason: { kind: 'completed' } } })
  hooks.disposed({ agent })
  return result.messages.slice(1)
}

assert.deepEqual(await turn('create', 'alpha', '以后默认用中文回答。'), [])
const [recall] = await turn('read', 'beta', '解释一下如何排序。')
assert.deepEqual(recall.source, { kind: 'plugin:' + name, form: 'recall' })
assert.ok(recall.content[0].text.includes('默认用中文回答。'))
const [tech] = await turn('technical', 'beta', '分析 D:\\demo\\logs 中的错误及 https://example.invalid 报错。')
assert.ok(tech.content[0].text.includes('默认用中文回答。'))
assert.ok(!tech.content[0].text.includes('demo'))
assert.deepEqual(await turn('child', 'beta', '以后默认用英文回答。', { child: true }), [])
assert.deepEqual(await turn('private', 'beta', '本轮不要记住，以后默认用英文回答。'), [])
await turn('closed', 'beta', '以后默认用英文回答。', { dispose: true })
assert.deepEqual(trace, [
  ['create', 'prompt', true], ['create', 'stop', true],
  ['read', 'prompt', true], ['read', 'stop', true],
  ['technical', 'prompt', true], ['technical', 'stop', true],
  ['private', 'prompt', true], ['private', 'stop', true],
  ['closed', 'prompt', true],
])
"""


@unittest.skipUnless(NODE, 'Node.js is required for the DSH bridge test')
class BridgeTests(unittest.TestCase):
    def test_owner_preference_crosses_projects_without_leaking_prompt(self):
        with tempfile.TemporaryDirectory(prefix='offline dsh ') as tmp:
            root = Path(tmp).resolve()
            home, package = root / 'home', root / 'dsh_prefs'
            home.mkdir()
            package.mkdir()
            for project in ('alpha', 'beta'):
                (root / project / '.git').mkdir(parents=True)
            shutil.copyfile(ROOT / 'plugin.mjs', root / 'plugin.mjs')
            for module in (p.stem for p in (ROOT/'dsh_prefs').glob('*.py')):
                file = module + '.py'
                shutil.copyfile(ROOT / 'dsh_prefs' / file, package / file)

            # Explicit allowlist keeps user profiles, proxy settings, executable
            # overrides and application/Node configuration out of both children.
            env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR', 'SystemDrive') if k in os.environ}
            for key in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'DSH_HOME',
                        'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'TEMP', 'TMP', 'TMPDIR'):
                env[key] = str(home)
            python = sys.executable
            env['PATH'] = os.pathsep.join((str(Path(p).parent) for p in (python, NODE)))
            run = dict(cwd=root, env=env, capture_output=True, text=True, encoding='utf8', timeout=30)
            db_path = home / '.hindsight' / 'personal-prefs' / 'dsh' / 'preferences.sqlite3'
            with TCPServer(('127.0.0.1', 0), Mirror) as server:
                server.calls, server.config, server.entry = [], {}, None
                port = server.server_address[1]
                config = {'python': python, 'script': str(package / 'hook.py'), 'apiPort': port}
                (root / 'runtime.json').write_text(json.dumps(config), encoding='utf8')
                # Fail before launching the bridge if either isolation boundary
                # resolves to a different home or any non-fixture endpoint.
                preflight = subprocess.run([python, '-I', '-B', '-X', 'utf8', '-c',
                    'import sys; from pathlib import Path; sys.path.insert(0, str(Path.cwd())); '
                    'from dsh_prefs import prefs, settings; '
                    'assert Path.home() == Path(sys.argv[1]); assert prefs.DB == Path(sys.argv[2]); '
                    'assert settings.api_port() == int(sys.argv[3])',
                    str(home), str(db_path), str(port)], **run)
                self.assertEqual(preflight.returncode, 0, preflight.stderr)
                worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
                worker.start()
                try:
                    result = subprocess.run([NODE, '--input-type=module', '-'], input=DRIVER, **run)
                finally:
                    server.shutdown()
                    worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '')
                self.assertEqual(result.stderr, '')

            self.assertTrue(server.calls)
            self.assertTrue(all(path.startswith(PREFIX) for _, path, _ in server.calls))
            writes = [body for verb, path, body in server.calls if verb == 'POST' and path == PREFIX + '/memories']
            self.assertEqual(len(writes), 1)
            self.assertIs(writes[0]['async'], False)
            self.assertEqual(server.entry['content'], '【通用】默认用中文回答。')
            self.assertEqual(server.entry['metadata']['harness'], 'dsh')
            wire = json.dumps(server.calls, ensure_ascii=False)
            for excluded in ('以后默认', '解释一下', 'demo', 'example.invalid', 'child', 'alpha', 'beta', str(root)):
                self.assertNotIn(excluded, wire)
            trail = (db_path.parent / 'activity.jsonl').read_text('utf8')
            events = [json.loads(s) for s in trail.splitlines()]
            self.assertIn('read_applied', [row['reason'] for row in events])
            self.assertIn('active', [row['reason'] for row in events])
            self.assertIn('synced', [row['reason'] for row in events])
            for forbidden in ('默认用中文', '解释一下', 'example.invalid', 'demo', 'alpha', 'beta', str(root)):
                self.assertNotIn(forbidden, trail)

            with closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as db:
                self.assertEqual(db.execute('SELECT status,text FROM items').fetchall(),
                                 [('active', '默认用中文回答。')])
                self.assertEqual(db.execute('SELECT count(*) FROM evidence').fetchone(), (1,))
                self.assertEqual(db.execute('SELECT count(*) FROM outbox').fetchone(), (0,))
                self.assertEqual(dict(db.execute('SELECT state,count(*) FROM turns GROUP BY state')),
                                 {'done': 3, 'skip': 1, 'open': 1})


if __name__ == '__main__':
    unittest.main()
