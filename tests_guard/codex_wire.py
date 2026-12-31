"""Offline diagnostic for Codex CLI 0.177.4 and the staged UserPromptSubmit hook.

Run python -B -m tests_guard.codex_wire [--package DIR] [--codex EXE].
The loopback Responses stub records requests and emits only canned replies.
This documents a known replay limitation. It does not test model behavior.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from uuid import UUID


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / 'memory_guard' / 'bridge'
VERSION = '0.177.4'
PACKAGE_VERSION = '0.10.1'
VALUES = ['6', '7', 'unknown']
PROMPTS = [f'fixture-{i} driver version?' for i in range(3)]


def require(condition, code):
    if not condition:
        raise ValueError(code)


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        count = len(self.server.requests)
        size = int(self.headers.get('Content-Length', 0))
        if (self.path != '/v1/responses' or not 0 < size <= 2 ** 20 or count >= getattr(self.server, 'limit', 5)
                or self.headers.get('Authorization') or self.headers.get('Cookie')):
            self.send_error(400)
            return
        body = json.loads(self.rfile.read(size))
        if body.get('model') != 'fixture' or body.get('stream') is not True:
            self.send_error(400)
            return
        self.server.requests.append(body['input'])
        reply = f'fixture-answer-{count}'
        item = dict(type='message', status='completed', role='assistant', id=f'msg_{count}',
                    content=[dict(type='output_text', text=reply, annotations=[])])
        response = dict(id=f'resp_{count}', status='completed', output=[item])
        events = [
            dict(type='response.created', response=dict(response, status='in_progress', output=[])),
            dict(type='response.output_item.added', output_index=0, item=dict(item, status='in_progress', content=[])),
            dict(type='response.output_text.delta', output_index=0, content_index=0, item_id=item['id'], delta=reply),
            dict(type='response.output_item.done', output_index=0, item=item),
            dict(type='response.completed', response=response),
        ]
        data = ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def isolated_env(home, node):
    # No inherited Codex settings, Node preloads, user site, tokens or cloud credentials.
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT') if k in os.environ}
    paths = [node.parent, Path(sys.executable).parent]
    if os.name == 'nt':
        system = Path(env['SYSTEMROOT']) / 'System32'
        paths.extend([system, system / 'WindowsPowerShell/v1.0'])
        if shell := shutil.which('pwsh.exe'):
            paths.append(Path(shell).parent)
    else:
        paths.extend(os.defpath.split(os.pathsep))
    env['PATH'] = os.pathsep.join(map(str, paths))
    for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMPDIR', 'TMP', 'TEMP'):
        env[key] = str(home)
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        env[key] = 'http://127.0.0.1:1'
    env.update(CODEX_HOME=str(home / 'codex'), NO_PROXY='127.0.0.1', CI='1',
               MEMORY_GUARD_HOME=str(home), MEMORY_GUARD_ENABLED='1', MEMORY_GUARD_PYTHON=sys.executable,
               HINDSIGHT_CONFIG=str(home / 'fixture.json'), GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
               PYTHONNOUSERSITE='1', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
    return env


def run(args, cwd, env, payload=None):
    proc = subprocess.run(args, cwd=cwd, env=env, timeout=30, capture_output=True, check=True,
                          input=b'' if payload is None else json.dumps(payload).encode())
    return proc.stdout.decode('utf-8').strip()


def configure(home, work, env, node, package, port):
    run([node, BRIDGE / 'stage.mjs', package, work / 'staged'], work, env)
    identity = run([node, BRIDGE / 'identity.mjs', 'codex', 'wire', work], work, env)
    config = dict(autoInject='recall', mapPathToBank={str(work): 'wire'}, memoryGuardIdentities={'wire': identity})
    (home / 'fixture.json').write_text(json.dumps(config), encoding='utf-8')
    (work / 'offline.mjs').write_text('import { Socket } from "node:net"; '
                                      'globalThis.fetch = Socket.prototype.connect = () => process.exit(89);')
    command = 'node --import ./offline.mjs ./staged/dist/codex-hook.js'
    hooks = {'UserPromptSubmit': [{'hooks': [{'type': 'command', 'command': command}]}]}
    cli = home / 'codex'
    (cli / 'hooks.json').write_text(json.dumps({'hooks': hooks}), encoding='utf-8')
    (cli / 'config.toml').write_text(f"""
model = 'fixture'
model_provider = 'fixture'
check_for_update_on_startup = false
[analytics]
enabled = false
[features]
hooks = true
[model_providers.fixture]
name = 'fixture'
base_url = 'http://127.0.0.1:{port}/v1'
wire_api = 'responses'
request_max_retries = 0
stream_max_retries = 0
supports_websockets = false
""", encoding='utf-8')


def record(i, env):
    changes = [dict(action='fact', kind='world', value='6'), dict(action='correct', kind='user', value='7'),
               dict(action='remove_source', kind='user')]
    event = dict(client='codex', project='wire', claim=dict(subject='driver', attribute='version'),
                 source='wire-original' if i == 0 else 'wire-correction', event_id=f'wire-{i}',
                 expected=i, **changes[i])
    result = run([sys.executable, '-B', '-m', 'memory_guard', 'ingest'], ROOT, env, event)
    require(json.loads(result) == {'revision': i + 1}, 'ingest')


def inspect_request(items, expected):
    # Select only synthetic messages, then check role, content and order. Never print the payload.
    observed = []
    for item in items:
        if item.get('type') != 'message':
            continue
        for part in item['content']:
            text = part.get('text', '')
            if text.startswith('fixture-'):
                observed.append((item['role'], text))
            elif 'driver / version' in text:
                row, = [json.loads(line) for line in text.splitlines() if line.startswith('{')]
                value = row.get('值', 'unknown')
                require(row['状态'] == ('待核验' if value == 'unknown' else '已核验'), 'status')
                require(row['对象'] == 'driver / version', 'subject')
                if value == 'unknown':
                    require(not {'值', '依据', '修订', '更正'}.intersection(row), 'unverified evidence')
                else:
                    source, revision = {'6': ('wire-original', 'wire-0'), '7': ('wire-correction', 'wire-1')}[value]
                    require(row.get('依据') == [source] and row.get('修订') == revision
                            and row.get('更正', False) is (value == '7'), 'evidence mismatch')
                observed.append((item['role'], value))
    require(observed == expected, 'wire-history')
    return [value for role, value in observed if role == 'developer']


def probe(codex, package, server, home):
    node = Path(shutil.which('node')).resolve()
    work = home / 'work'
    work.mkdir()
    (home / 'codex').mkdir()
    env = isolated_env(home, node)
    require(run([codex, '--version'], work, env) == f'codex-cli {VERSION}', 'cli-version')
    configure(home, work, env, node, package, server.server_port)
    # Trust is invocation-local. Only the generated home and reviewed stage are used.
    cmd = [codex, 'exec', '--skip-git-repo-check', '--json', '--dangerously-bypass-hook-trust']
    fresh, resumed, history, sessions = [], [], [], set()
    original = None
    for i, value in enumerate(VALUES):
        record(i, env)
        for resume in ([False, True] if i else [False]):
            before = len(server.requests)
            args = ['resume', original] if resume else []
            output = run([*cmd, *args, PROMPTS[i]], work, env)
            events = [json.loads(line) for line in output.splitlines()]
            require(events[-1]['type'] == 'turn.completed' and len(server.requests) == before + 1, 'turn')
            sid, = [str(UUID(e['thread_id'])) for e in events if e['type'] == 'thread.started']
            require(sid == original if resume else sid not in sessions, 'thread')
            sessions.add(sid)
            original = original or sid
            expected = (history if resume else []) + [('user', PROMPTS[i]), ('developer', value)]
            values = inspect_request(server.requests[-1], expected)
            (resumed if resume else fresh).append(values)
            if sid == original:
                history = expected + [('assistant', f'fixture-answer-{before}')]
    return dict(cli=VERSION, package=PACKAGE_VERSION, hook='UserPromptSubmit', provider='loopback-stub',
                requests=len(server.requests), modelCalls=0, fresh=fresh, resumed=resumed,
                userAndAssistantHistoryPreserved=True, staleOnResume=any(len(row) > 1 for row in resumed))


def main(operation=probe):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path, default=os.getenv('MEMORY_GUARD_TEST_PACKAGE') or
                        Path.home() / '.hindsight/coding-agents')
    parser.add_argument('--codex', type=Path)
    args = parser.parse_args()
    codex = args.codex
    if not codex:
        npm = Path(os.environ['APPDATA']) / 'npm-global/node_modules/@openai/codex/node_modules/@openai'
        codex, = npm.glob('codex-win32-x64/vendor/*/bin/codex.exe')
    with tempfile.TemporaryDirectory(prefix='guard-wire-') as temp, HTTPServer(('127.0.0.1', 0), Responses) as server:
        server.requests = []
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            return operation(codex.resolve(strict=True), args.package.resolve(strict=True), server, Path(temp).resolve())
        finally:
            server.shutdown()
            worker.join()


if __name__ == '__main__':
    try:
        print(json.dumps(main()))
    except Exception as error:
        print(json.dumps({'error': type(error).__name__}))
        sys.exit(1)
