"""M079. Real preference adapters and retain dispatch against one loopback stub.

Run the copied clients in a clean interpreter so their module-relative settings,
home directory and Hindsight's process-wide extension have no live counterparts.
"""
import asyncio
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import shutil
from socketserver import TCPServer
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = ('__init__', 'llm', 'settings', 'prefs', 'activity', 'detect', 'matching', 'syncer', 'bank')


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        content = request['messages'][-1]['content']
        if content.startswith('{'):
            content = json.loads(content)['messages'][0]['text']
        self.server.calls.append((self.path, request['model'], content))
        reply = dict(id='fixture', object='chat.completion', created=1, model=request['model'],
                     choices=[dict(index=0, finish_reason='stop',
                                   message=dict(role='assistant', content='{"preferences":[]}'))],
                     usage=dict(prompt_tokens=1, completion_tokens=1, total_tokens=2))
        body = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def exercise(port):
    root = Path.cwd().resolve()
    if (not root.name.startswith('guard-route-') or Path(__file__).resolve() != root / 'worker.py'
            or Path.home().resolve() != root or not 1 <= port <= 65535
            or any((root / item).exists() for item in ('run', '.env', '.hindsight'))):
        raise ValueError('expected an unused disposable worker directory')
    sys.path.insert(0, str(root))
    sys.modules['win32cred'] = None
    sys.modules['keyring'] = None

    def isolate(event, args):
        if event == 'socket.connect' and args[1][:2] != ('127.0.0.1', port):
            import socket
            if sys._getframe(1).f_code is not getattr(socket.socketpair, '__code__', None):
                raise PermissionError('unexpected connection')
        if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
            raise PermissionError('external DNS disabled')
        if event == 'sqlite3.connect':
            raise PermissionError('database access disabled')
        if event == 'open' and isinstance(args[0], str):
            p = Path(args[0])
            if (p.name in {'.env', 'model-settings.json', 'llm-settings.json', 'llm-settings-runtime.json'}
                    and not p.resolve().is_relative_to(root)):
                raise PermissionError('external settings disabled')

    sys.addaudithook(isolate)
    from manager import llm_settings as settings
    from personal_prefs import llm as codex
    from dsh_prefs import llm as dsh, prefs
    from hindsight_api import __version__
    from hindsight_api.engine.llm_trace import operation_run
    from hindsight_api.engine.llm_wrapper import LLMProvider
    from hindsight_api.extensions.llm_request import install_llm_request_extension

    if __version__ != '1.4.1' or settings.ROOT != root or not prefs.DB.is_relative_to(root):
        raise ValueError('wrong runtime or settings root')
    settings.atomic(prefs.DB.parent / 'model-settings.json', {'module': settings.__file__})
    endpoint = f'http://127.0.0.1:{port}'
    # Only the test manager's summary enumerates profiles. Omit presets that
    # would query the user's credential store during that enumeration.
    settings.PRESETS.clear()
    state = settings.load()
    state['profiles'] = {k: dict(model=k, label=k, credential='none', base_url=endpoint + '/' + k)
                         for k in ('code-pref', 'dsh-first', 'dsh-next', 'shared-retain')}
    state.update(preferences='code-pref', dsh_preferences='dsh-first')
    state['project_models']['retain'] = 'shared-retain'
    settings.atomic(settings.state_path(), state)

    class Engine:
        _llm_request_extension = None
        _ext_ctx = object()

    entry = SimpleNamespace(MemoryEngine=Engine)
    settings.install(entry)
    entry.MemoryEngine()

    async def requests():
        caller = LLMProvider(provider='openai', model='unrouted', base_url=endpoint + '/unrouted',
                             api_key='local-no-key', max_retries=0, timeout=5)
        try:
            for round_no in range(2):
                if round_no:
                    settings.save(dict(scope='dsh_preferences', target='global', profile='dsh-next',
                                       revision=state['revision']))
                    latest = settings.load()
                    if latest['revision'] == state['revision'] or latest != dict(
                            state, revision=latest['revision'], dsh_preferences='dsh-next'):
                        raise AssertionError('unexpected change to the model selections')
                for client, adapter in [('codex', codex), ('dsh', dsh)]:
                    result = adapter.extract([dict(id='a' * 64, text=client + '-preference')])
                    if result != []:
                        raise AssertionError('unexpected extracted preference')
                    with operation_run(client + '-project', 'retain'):
                        await caller.call([dict(role='user', content=client + '-project')],
                                          scope='retain_extract_facts', max_retries=0)
        finally:
            install_llm_request_extension(None)
            await caller.cleanup()

    asyncio.run(requests())


class RouteAdapters(unittest.TestCase):
    def test_M079_only_the_dsh_preference_request_changes(self):
        home = Path(self.enterContext(TemporaryDirectory(prefix='guard-route-'))).resolve()
        # The dual-client installation puts the shared settings manager at
        # manager/llm_settings.py. The Codex-only manager has no DSH selection.
        modules = {'manager/llm_settings.py': 'dsh-preferences/model_settings/llm_settings.py',
                   'personal_prefs/llm.py': 'personal_prefs/llm.py'}
        for name in ADAPTERS:
            modules['dsh_prefs/' + name + '.py'] = 'dsh-preferences/dsh_prefs/' + name + '.py'
        for target, source in modules.items():
            (home / target).parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT / source, home / target)
        worker = home / 'worker.py'
        shutil.copyfile(__file__, worker)
        env = {k: v for k, v in os.environ.items() if k.upper() in ('WINDIR', 'SYSTEMROOT', 'PATH', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
        env.update({k: str(home) for k in ('USERPROFILE', 'HOME', 'TEMP', 'TMP', 'LOCALAPPDATA', 'APPDATA')})
        env.update(PYTHON_DOTENV_DISABLED='1', NO_PROXY='*', HINDSIGHT_API_LLM_MAX_RETRIES='0',
                   HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf',
                   HINDSIGHT_API_LLM_TRACE_ENABLED='false', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
        server = self.enterContext(TCPServer(('127.0.0.1', 0), Endpoint))
        server.calls = []
        thread = Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        run = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', worker, '--worker',
                              str(server.server_address[1])], cwd=home, env=env, timeout=60,
                             stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace',
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(run.returncode, 0, run.stderr[-1800:])
        expected = [(model, marker) for dsh_profile in ('dsh-first', 'dsh-next') for model, marker in (
            ('code-pref', 'codex-preference'), ('shared-retain', 'codex-project'),
            (dsh_profile, 'dsh-preference'), ('shared-retain', 'dsh-project'))]
        self.assertEqual(server.calls, [('/' + m + '/chat/completions', m, label) for m, label in expected])
        print('# guard-evidence ' + json.dumps(dict(scenario='M079', provider='loopback', engine='1.4.1',
              routes=[dict(model=m, request=q) for _, m, q in server.calls])))


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--worker':
        exercise(int(sys.argv[2]))
    else:
        unittest.main()
