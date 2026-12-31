"""Offline task handoffs with disposable Git, build, queue and storage fixtures."""
import hashlib
import http.client
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from memory_guard import Ledger, Scope
from memory_guard.reader import read
from memory_guard.tasks import TaskStore


class TaskFlowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='task-flow-')
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.scope = Scope('codex', 'fixture-project')
        self.path = self.scope.directory(self.home) / 'tasks.sqlite3'
        self.child_env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR', 'PATH') if k in os.environ}
        self.child_env.update({k: str(self.home) for k in ('HOME', 'USERPROFILE', 'TMP', 'TEMP', 'TMPDIR')})

    def store(self):
        return TaskStore(self.path, self.scope.client, self.scope.project)

    def create(self, **fields):
        return self.store().checkpoint('verify', fields, expected_revision=0, event_id='start', session='initial')

    def approve(self):
        store = self.store()
        proposal = store.propose('verify', 'preview', turn='question', session='initial', expected_revision=1)
        grant = store.confirm('verify', 'preview', turn='question', session='initial', version=proposal['version'],
                              origin='live_user', source='fixture-confirmation', reply='确认')
        self.assertEqual(grant['status'], 'approved')
        return grant['version']

    def test_M009_M034_compact_read_preserves_full_constraints_references_and_scope(self):
        ledger = Ledger(self.home, self.scope, create=True)
        critical = dict(scope='项目评估范围。' * 10 + '仅评估，不实施。',
                        constraints=['检查文档范围。' * 15, '不得联网或发布'],
                        risk='需要复核。' * 17 + '不能据此部署',
                        evidence=['receipt-' + '7' * 80, 'receipt-final'],
                        authorization_source='user-confirmation-' + '9' * 60)
        self.create(goal='背景文字' * 900, **critical)
        summary = self.store().resume('按原限制做')['summary']
        self.assertEqual({k: summary[k] for k in critical}, critical)
        self.assertLessEqual(len(summary['goal']), 85)
        context = read(ledger, '按原限制做')['context']
        self.assertLessEqual(len(context.encode()), 1800)
        for value in critical.values():
            for token in value if isinstance(value, list) else [value]:
                self.assertIn(token, context)
        # A smaller budget must give a warning, never a misleading partial rule.
        brief = read(ledger, '继续', budget=420)['context']
        self.assertIn('核对', brief)
        self.assertIn('限制', brief)
        self.assertNotIn('检查文档范围', brief)
        self.assertNotIn('user-confirmation-', brief)
        self.assertLessEqual(len(brief.encode()), 420)

    def test_M035_live_branch_switch_and_new_commit_in_temporary_repository(self):
        work = self.home / 'fixture'
        work.mkdir()
        env = dict(self.child_env, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CEILING_DIRECTORIES=str(self.home), GIT_TERMINAL_PROMPT='0')

        def git(*args):
            command = ['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                       '-c', 'core.hooksPath=' + str(self.home / 'no-hooks'), *args]
            return subprocess.run(command, check=True, cwd=work, env=env, timeout=10,
                                  capture_output=True, encoding='utf-8').stdout.strip()

        def live():
            return dict(branch=git('branch', '--show-current'), build=git('rev-parse', 'HEAD'), attempt=1)

        git('init', '--quiet', '--initial-branch=feature')
        (work / 'input.txt').write_text('validated', encoding='utf-8')
        git('add', '--', 'input.txt')
        git('commit', '--quiet', '-m', 'first fixture')
        self.assertEqual(git('show', 'HEAD:input.txt'), 'validated')
        original = live()
        self.create(goal='产品验证', environment=original, allowed_actions=['preview'],
                    test=dict(build=original['build'], attempt=1, status='passed', evidence='first-input-check'))
        version = self.approve()
        self.assertEqual(self.store().resume(environment=live())['test'], 'verified')
        git('switch', '--quiet', '-c', 'release')
        attempts = []
        for expected in (['branch'], ['branch', 'build']):
            if 'build' in expected:
                (work / 'input.txt').write_text('changed', encoding='utf-8')
                git('commit', '--quiet', '-am', 'second fixture')
            env_now = live()
            # Explicit historical lookup can warn about the change. A general
            # search on a sibling branch cannot reveal the checkpoint.
            current = self.store().resume('继续上次的验证', task_id='verify', session='new', environment=env_now)
            self.assertEqual(current['changed_fields'], expected)
            self.assertEqual((current['status'], current['test']), ('verify', 'recheck'))
            self.assertIn('环境已变更', current['notice'])
            self.assertIn('重新核验', current['notice'])
            self.assertEqual(self.store().resume('继续', environment=env_now)['status'], 'missing')
            dispatch = self.store().execute_once('verify', 'preview', version=version, operation_id='run-preview',
                                                 run=attempts.append, environment=env_now)
            self.assertEqual(dispatch, dict(status='blocked', executed=False))
        self.assertEqual(attempts, [])
        self.assertIsNone(self.store().receipt('run-preview'))
        git('switch', '--quiet', 'feature')
        self.assertEqual(self.store().resume(environment=live())['test'], 'verified')

    def test_M031_M036_restart_verifies_local_build_and_receipt_without_git(self):
        ledger = Ledger(self.home, self.scope, create=True)
        work = self.home / 'local-build'
        work.mkdir()
        artifact, receipt = work / 'sample.pyz', work / 'run-01.json'
        with zipfile.ZipFile(artifact, 'w') as bundle:
            bundle.writestr('__main__.py', 'print(6 * 7)\n')
        result = subprocess.run([sys.executable, '-I', '-B', artifact.name], cwd=work, env=self.child_env,
                                capture_output=True, text=True, timeout=8, check=True)
        self.assertEqual(result.stdout.strip(), '42')
        build = hashlib.sha256(artifact.read_bytes()).hexdigest()
        test = dict(build=build, attempt=1, status='passed', evidence=receipt.name, origin='test')
        receipt.write_text(json.dumps(test), encoding='utf-8')
        self.create(goal='本地产物验证', progress='本地测试通过', next_step='部署待处理',
                    environment=dict(build=build, attempt=1), evidence=[artifact.name, receipt.name], test=test)
        self.assertFalse((work / '.git').exists())
        # A fresh interpreter has no access to an in-memory task snapshot.
        env = dict(self.child_env, MEMORY_GUARD_HOME=str(self.home))
        request = dict(client=ledger.scope.client, project=ledger.scope.project, query='验证进度')
        proc = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'memory_guard', 'bridge'],
                              cwd=Path(__file__).resolve().parents[1], env=env, check=True, timeout=10,
                              input=json.dumps(request), capture_output=True, encoding='utf-8')
        context = json.loads(proc.stdout)['context']
        for value in ('本地测试通过', '部署待处理', artifact.name, receipt.name):
            self.assertIn(value, context)
        for value in ('commit', 'branch', '已发布', '已部署'):
            self.assertNotIn(value, context)
        current = dict(build=hashlib.sha256(artifact.read_bytes()).hexdigest(), attempt=1)
        resumed = self.store().resume('验证进度', session='new', environment=current)
        self.assertEqual((resumed['test'], resumed['deployment']), ('verified', 'unknown'))
        saved = resumed['task']
        self.assertEqual(saved['test'], json.loads((work / saved['test']['evidence']).read_text(encoding='utf-8')))
        self.assertFalse(saved.keys() & {'branch', 'commit', 'deployment'})
        with zipfile.ZipFile(artifact, 'a') as bundle:
            bundle.writestr('changed.txt', 'new build')
        current['build'] = hashlib.sha256(artifact.read_bytes()).hexdigest()
        self.assertEqual(self.store().resume(environment=current)['test'], 'recheck')

    def test_M037_lost_http_response_and_retry_create_one_durable_todo(self):
        self.create(goal='本地验证', progress=0)
        event = dict(task_id='verify', event_id='finished', expected_revision=1,
                     changes=dict(status='completed', progress=1, evidence=['run-1'], next_step='部署审批'))
        store = self.store
        results, scheduled = [], []

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                response = store().checkpoint(**data)
                results.append(response['status'])
                # Only an applied event may cause a new downstream scheduling call.
                if response['status'] in ('saved', 'merged'):
                    scheduled.append(response['task']['next_step'])
                    store().checkpoint('release', dict(status='planned', goal=scheduled[-1]),
                                       event_id='todo-' + data['event_id'], expected_revision=0)
                if len(results) == 1:
                    self.close_connection = True  # Lost reply after both writes.
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())

        with HTTPServer(('127.0.0.1', 0), Receiver) as server:
            def deliver():
                with closing(http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=8)) as client:
                    client.request('POST', '/checkpoint', json.dumps(event))
                    with client.getresponse() as response:
                        return json.loads(response.read())

            thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
            thread.start()
            try:
                with self.assertRaises(http.client.RemoteDisconnected):
                    deliver()
                retry = deliver()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertEqual(results, ['saved', 'duplicate'])
        self.assertEqual((retry['revision'], retry['applied_revision']), (2, 2))
        self.assertEqual(scheduled, ['部署审批'])
        task = self.store().resume(task_id='verify')['task']
        self.assertEqual((task['status'], task['progress'], task['evidence']), ('completed', 1, ['run-1']))
        self.assertEqual([e['event'] for e in self.store().history('verify')], ['start', 'finished'])
        self.assertEqual([e['event'] for e in self.store().history('release')], ['todo-finished'])
        self.assertEqual(self.store().resume(task_id='release')['status'], 'planned')
        self.assertEqual(self.store().resume()['status'], 'missing')

    def test_M038_unavailable_file_shows_last_check_and_never_dispatches(self):
        self.create(progress='本地测试通过', next_step='验证预览', allowed_actions=['preview'])
        version = self.approve()
        store = self.store()
        request = dict(task_id='verify', session='handoff')
        self.assertEqual(store.resume('继续验证进度', **request)['status'], 'ready')
        original = self.path.read_bytes()
        offline = self.path.rename(self.path.with_suffix('.offline'))
        attempts = []
        try:
            response = store.resume('继续验证进度', **request)
            self.assertEqual((response['status'], response['execute']), ('degraded', False))
            self.assertEqual(response['task']['progress'], '本地测试通过')
            self.assertTrue(response['read_only'] and response['requires_verification'])
            stamp = datetime.fromtimestamp(response['last_verified_at'], timezone.utc).isoformat(timespec='seconds')
            for text in ('只读', '降级', '不会执行', stamp):
                self.assertIn(text, response['notice'])
            self.assertIsNone(store.resume('继续验证进度', task_id='verify', session='stranger')['task'])
            dispatch = store.execute_once('verify', 'preview', version=version, operation_id='preview',
                                          run=attempts.append)
            self.assertEqual((dispatch['status'], dispatch['executed']), ('degraded', False))
            self.assertEqual(attempts, [])
            self.assertFalse(self.path.exists())
            self.assertEqual(offline.read_bytes(), original)
        finally:
            offline.rename(self.path)
        self.assertEqual(store.resume('继续验证进度', **request)['status'], 'ready')
        self.assertIsNone(store.receipt('preview'))

    def test_M038_corrupt_checkpoint_has_a_read_only_bridge_warning(self):
        ledger = Ledger(self.home, self.scope, create=True)
        self.create(goal='验证', progress='last-known-progress')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE task_events SET snapshot='{}'")
        resume = self.store().resume('继续')
        self.assertEqual((resume['status'], resume['task'], resume['execute']), ('degraded', None, False))
        output = read(ledger, '继续')['context']
        self.assertIn('检查点暂不可用', output)
        self.assertIn('"允许执行":false', output)
        self.assertNotIn('last-known-progress', output)

    def test_M007_M008_M039_switching_topics_reloads_task_context(self):
        ledger = Ledger(self.home, self.scope, create=True)
        self.create(title='界面验证', goal='核对缩放', evidence=['layout-check'], constraints=['仅预览'])
        self.store().checkpoint('release', dict(title='部署检查', goal='检查产物', evidence=['deploy-check'],
                                                constraints=['禁止发布']),
                                expected_revision=0, event_id='second-task')
        choices = read(ledger, '正在做什么')['context']
        for token in ('choose', '界面验证', '部署检查', '"允许执行":false'):
            self.assertIn(token, choices)
        layout = ('核对缩放', 'layout-check', '仅预览')
        release = ('检查产物', 'deploy-check', '禁止发布')
        for token in layout + release:
            self.assertNotIn(token, choices)
        for query, expected, excluded in [('继续界面任务', layout, release), ('部署进度', release, layout)]:
            result = read(ledger, query)['context']
            for token in expected:
                self.assertIn(token, result)
            for token in excluded:
                self.assertNotIn(token, result)


if __name__ == '__main__':
    unittest.main()
