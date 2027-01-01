"""python -B -m tests_guard.codex_boundary [--codex EXE] [--package DIR]

Two private loopback endpoints. A serial test host owns each submitted turn,
re-reads the staged hook and forwards the resulting full input to a canned
Responses server. No production proxy, persistent binding or model is installed.
"""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from secrets import token_hex
import shutil
import sys
import threading
from pathlib import Path
from uuid import UUID

from memory_guard.codex_input import CodexThread, receipt
from memory_guard.ledger import Scope
from tests_guard import codex_wire as wire
from tests_guard.codex_wire import require


class Forward(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        try:
            size = int(self.headers.get('Content-Length', 0))
            require(self.path == '/v1/responses' and 0 < size <= 2 ** 20, 'request')
            require(not self.headers.get('Authorization') and not self.headers.get('Cookie'), 'credentials')
            request = json.loads(self.rfile.read(size))
            # One trusted binding per invocation. Never accept routing, ledger
            # paths, hook executables or credentials from the HTTP request.
            binding, server.binding = server.binding, None
            prepared = binding(request, self.headers)
            server.original = request['input']
            upstream = HTTPConnection('127.0.0.1', server.sink_port, timeout=10)
            try:
                upstream.request('POST', '/v1/responses', json.dumps(prepared), {'Content-Type': 'application/json'})
                response = upstream.getresponse()
                require(response.status == 200, 'stub')
                data = response.read()
            finally:
                upstream.close()
        except Exception:
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _exercise(codex, package, sink, host, home):
    sink.limit = 9
    host.sink_port = sink.server_port
    node = Path(shutil.which('node')).resolve()
    work = home / 'work'
    work.mkdir()
    cli = home / 'codex'
    cli.mkdir()
    env = wire.isolated_env(home, node)
    wire.configure(home, work, env, node, package, sink.server_port)
    cmd = [codex, 'exec', '--skip-git-repo-check', '--json', '--dangerously-bypass-hook-trust']
    threads, history, channels, results = {}, {}, {}, {}
    turns = set()
    # Pin independently before starting any thread, including the legacy one.
    gateway = (wire.BRIDGE / 'gateway.mjs').as_uri()
    project = wire.run([node, '--input-type=module', '-e',
                        'import {codexBinding} from ' + json.dumps(gateway) + '; '
                        'console.log(codexBinding(process.cwd()).binding)'], work, env)

    def read(prompt, binding=None):
        # Use the clean host environment, never the reference hook's output path.
        reader = dict(env, MEMORY_GUARD_CODEX_EXPECTED=binding) if binding else env
        output = wire.run([node, '--import', './offline.mjs', './staged/dist/codex-hook.js'], work, reader,
                          dict(cwd=str(work), hook_event_name='UserPromptSubmit', prompt=prompt))
        return json.loads(output)['hookSpecificOutput']['additionalContext']

    def submit(name, prompt, cli_env):
        before = len(sink.requests)
        args = ['resume', threads[name]] if name in threads else []
        events = [json.loads(s) for s in wire.run([*cmd, *args, prompt], work, cli_env).splitlines()]
        require(events[-1]['type'] == 'turn.completed' and len(sink.requests) == before + 1, 'turn')
        sid, = [str(UUID(e['thread_id'])) for e in events if e['type'] == 'thread.started']
        require(sid == threads[name] if args else sid not in threads.values(), 'thread')
        threads[name] = sid
        rows = history.setdefault(name, [])
        rows.append(('user', prompt))
        expected = list(rows)
        rows.append(('assistant', f'fixture-answer-{before}'))
        return expected

    # Independent legacy control using the unmodified staged UserPromptSubmit.
    # Only a previously attested message ID + exact text digest may be retired.
    wire.record(0, env)
    prompt = wire.PROMPTS[0]
    expected = submit('legacy', prompt, env)
    wire.inspect_request(sink.requests[-1], expected + [('developer', '6')])
    old = sink.requests[-1][-1]
    text = read(prompt)
    require(old['role'] == 'developer' and old['content'] == [dict(type='input_text', text=text)], 'legacy')
    legacy = {old['id']: receipt(text)}

    # The native hook now persists only a random, versioned reference. The
    # verified context is injected downstream of the CLI history store.
    config = cli / 'config.toml'
    config.write_text(config.read_text().replace(f':{sink.server_port}/', f':{host.server_port}/'))

    def turn(name, label, index):
        prompt = wire.PROMPTS[index]
        if name not in channels:
            channels[name] = CodexThread(str(work), project, thread=threads.get(name),
                                         legacy=legacy if name == 'legacy' else None)
        channel = channels[name]
        marker = channel.begin(prompt)
        path = home / ('turn-' + token_hex(16) + '.json')
        cli_env = dict(env, MEMORY_GUARD_CODEX_REFERENCE=marker, MEMORY_GUARD_CODEX_RECEIPT=str(path))

        def bind(request, headers):
            hook = json.loads(path.read_bytes())
            path.unlink()
            require(channel.thread or hook['thread'] not in threads.values(), 'reused thread')
            require(hook['turn'] not in turns, 'repeated turn')
            prepared = channel.prepare(request, headers, hook, read)
            turns.add(hook['turn'])
            return prepared

        host.binding = bind
        try:
            expected = submit(name, prompt, cli_env)
        finally:
            channel.finish()
        require(channel.thread == threads[name], 'CLI and hook thread')
        original = host.original
        forwarded = sink.requests[-1]
        require(host.binding is None and original[-1]['content'][0]['text'] == marker, 'hook')
        require('<memory-guard:codex:' not in json.dumps(forwarded), 'reference')
        require(('driver / version' in json.dumps(original)) == (name == 'legacy'), 'native-replay')
        if label == 'unavailable':
            notice = forwarded[-1]['content'][0]['text']
            require(forwarded[-1]['role'] == 'developer' and '本端项目记忆查询失败' in notice
                    and '待核验' in notice and 'driver / version' not in json.dumps(forwarded), 'outage')
            wire.inspect_request(forwarded, expected)
            results[label] = ['unavailable']
        else:
            results[label] = wire.inspect_request(forwarded, expected + [('developer', wire.VALUES[index])])

    turn('original', 'initial', 0)
    wire.record(1, env)
    turn('fresh7', 'freshCorrection', 1)
    turn('original', 'resumedCorrection', 1)
    turn('legacy', 'legacyCorrection', 1)
    ledger = Scope('codex', 'wire').directory(home)
    isolated = home / 'temporarily-unavailable'
    ledger.rename(isolated)
    try:
        turn('original', 'unavailable', 1)
    finally:
        isolated.rename(ledger)
    wire.record(2, env)
    turn('original', 'resumedRemoval', 2)
    turn('freshUnknown', 'freshRemoval', 2)
    turn('legacy', 'legacyRemoval', 2)
    return dict(cli=wire.VERSION, package=wire.PACKAGE_VERSION, provider='loopback-forwarder-and-stub',
                requests=len(sink.requests), turnsVerified=len(turns), modelCalls=0, outputs=results,
                userAndAssistantHistoryPreserved=True, legacyReceiptMatched=True)


def exercise(codex, package, sink, host, home, *, expected_cli=None):
    env = wire.isolated_env(home, Path(shutil.which('node')).resolve())
    with wire.verified_cli(codex, home, env, expected_cli) as identity:
        result = _exercise(codex, package, sink, host, home)
    result.update(wire.identity_receipt(identity, expected_cli))
    return result


def probe(codex, package, sink, home, *, expected_cli=None):
    with HTTPServer(('127.0.0.1', 0), Forward) as host:
        worker = threading.Thread(target=host.serve_forever, daemon=True)
        worker.start()
        try:
            return exercise(codex, package, sink, host, home, expected_cli=expected_cli)
        finally:
            host.shutdown()
            worker.join()


if __name__ == '__main__':
    try:
        print(json.dumps(wire.main(probe)))
    except Exception as error:
        print(json.dumps({'error': type(error).__name__}))
        sys.exit(1)
