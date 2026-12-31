"""Run synthetic process, client and loopback transport checks in private temporary roots."""
import http.client
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from memory_guard import Scope
from memory_guard.__main__ import dispatch
from memory_guard.privacy import PrivacyStore
from memory_guard.tasks import TaskStore


# The child owns the start log and the result file. Its input pipe holds the test
# open until the observer has finished, without relying on a timing window.
_CHILD = r'''
import json, os, sys
from pathlib import Path
run = dict(id=str(os.getpid()), build='fixture-build', attempt=1)
with Path('starts.log').open('a', encoding='utf-8') as starts:
    print(run['id'], file=starts)
Path('running.json').write_text(json.dumps(run), encoding='utf-8')
Path('ready').touch()
if sys.stdin.readline().strip() != 'finish':
    sys.exit(2)
if sum((2, 3)) != 5:
    sys.exit(3)
Path('receipt.json').write_text(json.dumps(dict(run, status='passed', evidence='receipt.json')), encoding='utf-8')
'''


@contextmanager
def running_test(root):
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'PATH') if k in os.environ}
    env.update({k: str(root) for k in ('HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR')})
    # A Windows venv launcher creates another python.exe with a different PID.
    interpreter = getattr(sys, '_base_executable', sys.executable) if os.name == 'nt' else sys.executable
    with subprocess.Popen([interpreter, '-I', '-B', '-X', 'utf8', '-c', _CHILD],
                          cwd=root, env=env, stdin=subprocess.PIPE, text=True,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as child:
        try:
            deadline = time.monotonic() + 10
            while not (root / 'ready').is_file():
                if child.poll() is not None:
                    raise RuntimeError(child.stderr.read())
                if time.monotonic() >= deadline:
                    raise TimeoutError('Synthetic test did not become ready')
                time.sleep(0.01)
            run = json.loads((root / 'running.json').read_text(encoding='utf-8'))
            yield child, dict(run, status='started')
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='guard-boundary-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def tasks(self):
        return TaskStore(self.root / 'tasks.sqlite3', 'codex', 'fixture-project')

    def save_run(self, run):
        self.tasks().checkpoint('test', dict(run=run, allowed_actions=['start']),
                                expected_revision=0, event_id='started', session='first')

    def assert_no_restart(self, child):
        store = self.tasks()
        proposal = store.propose('test', 'start', session='second', turn='t1', expected_revision=1)
        approval = store.confirm('test', 'start', session='second', turn='t1', version=proposal['version'],
                                 reply='确认', origin='live_user', source='fixture-user-event')
        self.assertEqual(approval['status'], 'approved')
        attempts = []
        result = store.execute_once('test', 'start', version=proposal['version'], operation_id='restart',
                                    run=attempts.append)
        self.assertEqual(result, {'status': 'blocked', 'executed': False})
        self.assertEqual(attempts, [])
        self.assertEqual((self.root / 'starts.log').read_text(encoding='utf-8').splitlines(), [str(child.pid)])

    def test_M010_observe_live_process_then_read_its_exit_receipt(self):
        with running_test(self.root) as (child, run):
            self.save_run(run)
            observations = []

            def probe(saved):
                self.assertEqual(saved, run)
                self.assertEqual(saved['id'], str(child.pid))
                status = child.poll()
                observations.append(status)
                if status is None:
                    return dict(saved, status='running')
                self.assertEqual(status, 0)
                return json.loads((self.root / 'receipt.json').read_text(encoding='utf-8'))

            live = self.tasks().resume(session='second', probe=probe)
            self.assertEqual((live['status'], live['execute']), ('track', False))
            self.assertFalse((self.root / 'receipt.json').exists())
            _, errors = child.communicate('finish\n', timeout=10)
            self.assertEqual(child.returncode, 0, errors)
            ended = self.tasks().resume(session='third', probe=probe)
            self.assertEqual((ended['status'], ended['execute']), ('read_result', False))
            self.assertEqual(observations, [None, 0])
            self.assert_no_restart(child)

    def test_M096_observation_timeout_does_not_classify_or_restart_a_live_run(self):
        with running_test(self.root) as (child, run):
            self.save_run(run)
            observations = []

            def probe(saved):
                self.assertEqual(saved, run)
                try:
                    child.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    observations.append('timeout')
                    raise
                self.fail('The child exited before being released')

            response = self.tasks().resume(session='second', probe=probe)
            self.assertEqual(observations, ['timeout'])
            self.assertEqual((response['status'], response['test'], response['execute']), ('verify', 'unknown', False))
            self.assertEqual(response['task']['run']['status'], 'started')
            self.assertIsNone(child.poll())
            self.assertFalse((self.root / 'receipt.json').exists())
            self.assert_no_restart(child)
            _, errors = child.communicate('finish\n', timeout=10)
            self.assertEqual(child.returncode, 0, errors)

    def test_M077_simultaneous_clients_with_identical_session_turn_and_event_ids(self):
        scopes = [dict(client=client, project='same-project') for client in ('codex', 'dsh')]
        for scope in scopes:
            dispatch('init', self.root, scope)
        gate = threading.Barrier(len(scopes), timeout=8)

        def save(scope):
            request = dict(scope, session='same-session', turn_id='same-turn', event_id='same-event',
                           task_id='same-task', expected_revision=0,
                           changes={'goal': scope['client'] + '-only', 'progress': scope['client'] + '-checkpoint'})
            gate.wait()
            return dispatch('checkpoint', self.root, request)

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(save, scopes))
        self.assertEqual([(row['status'], row['revision']) for row in results], [('saved', 1), ('saved', 1)])
        for scope, other in zip(scopes, reversed(scopes)):
            context = dispatch('bridge', self.root, dict(scope, query='继续'))['context']
            self.assertIn(scope['client'] + '-checkpoint', context)
            self.assertNotIn(other['client'] + '-checkpoint', context)
            path = Scope(**scope).directory(self.root) / 'tasks.sqlite3'
            store = TaskStore(path, **scope)
            self.assertEqual(store.resume(session='new')['task']['goal'], scope['client'] + '-only')
            event, = store.history('same-task')
            self.assertEqual((event['event'], event['session']), ('same-event', 'same-session'))

    def test_M068_project_formats_do_not_become_global_or_cross_projects(self):
        formats = {'project-a': 'format-CSV', 'project-b': 'format-JSON'}
        for project in (*formats, 'unrelated'):
            dispatch('init', self.root, dict(client='codex', project=project))
        path = self.root / 'codex' / 'privacy.sqlite3'
        with PrivacyStore(path, 'codex') as store:
            for project, value in formats.items():
                store.manual('交付格式', value, context=project)
            self.assertEqual(store.preferences(), {})

        def context(project):
            return dispatch('bridge', self.root, dict(client='codex', project=project,
                                                       query='当前项目要求的交付格式是什么？'))['context']

        for project in ('project-a', 'project-b', 'project-a', 'unrelated'):
            text = context(project)
            rows = [json.loads(line) for line in text.splitlines() if line.startswith('{')]
            expected = [{'偏好参考': {'交付格式': formats[project]}}] if project in formats else []
            self.assertEqual(rows, expected)
        with PrivacyStore(path, 'codex') as store:
            store.withdraw('交付格式', context='project-a')
        self.assertNotIn('交付格式', context('project-a'))
        self.assertIn(formats['project-b'], context('project-b'))

    def test_M097_loopback_inference_and_log_exclude_sensitive_markers(self):
        captured = []

        class InferenceFixture(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass  # Never log full HTTP requests to the host's stderr.

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                captured.append((self.path, dict(self.headers), body))
                self.send_response(503 if len(captured) == 1 else 200)
                self.send_header('Content-Length', '0')
                self.end_headers()

        marker = 'SYNTHETIC_PRIVATE_MARKER_97'
        header_marker = 'SYNTHETIC_HEADER_97'
        payload = {
            'messages': [{'role': 'user', 'content': 'Inspect the log ' + marker}],
            'attachments': [{'filename': 'fixture.txt', 'text': 'Retain this part ' + marker}],
        }
        log_path = self.root / 'events.log'
        logger = logging.Logger('boundary-test', level=logging.INFO)
        logger.propagate = False
        with HTTPServer(('127.0.0.1', 0), InferenceFixture) as server, \
                PrivacyStore(self.root / 'privacy.sqlite3', 'codex') as store, \
                closing(logging.FileHandler(log_path, encoding='utf-8')) as handler:
            logger.addHandler(handler)
            thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            try:
                for expected_status in (503, 200):
                    request = store.guard('t1', payload, channel='model', sensitive=[marker])
                    headers = store.guard('t1', {'Content-Type': 'application/json', 'X-Api-Key': header_marker},
                                          channel='model')
                    with closing(http.client.HTTPConnection(*server.server_address, timeout=4)) as conn:
                        conn.request('POST', '/inference', body=json.dumps(request).encode('utf-8'), headers=headers)
                        response = conn.getresponse()
                        response.read()
                        self.assertEqual(response.status, expected_status)
                        if response.status == 503:
                            log = store.guard('t1', dict(payload, category='unavailable', detail=header_marker),
                                              channel='diagnostic', sensitive=[marker])
                            logger.warning(json.dumps(log))
            finally:
                server.shutdown()
                thread.join(timeout=5)
                logger.removeHandler(handler)
            self.assertFalse(thread.is_alive())

        self.assertEqual(len(captured), 2)
        for path, headers, body in captured:
            self.assertEqual(path, '/inference')
            self.assertEqual(headers['X-Api-Key'], '[redacted]')
            decoded = json.loads(body)
            self.assertEqual(decoded['messages'][0]['content'], 'Inspect the log [redacted]')
            self.assertEqual(decoded['attachments'][0]['text'], 'Retain this part [redacted]')
            for forbidden in (marker, header_marker):
                self.assertNotIn(forbidden, json.dumps(headers))
                self.assertNotIn(forbidden.encode(), body)
        self.assertEqual(json.loads(log_path.read_text(encoding='utf-8')), {'category': 'unavailable'})
        for file in self.root.iterdir():
            for forbidden in (marker, header_marker):
                self.assertNotIn(forbidden.encode(), file.read_bytes())


if __name__ == '__main__':
    unittest.main()
