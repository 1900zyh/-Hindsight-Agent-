"""Exercise the local host boundaries independently of generated answers."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memory_guard.__main__ import dispatch
from memory_guard import Scope
from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.tasks import TaskStore
from tests_guard.test_preference_batch import History


class ReplayCases(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='guard-replay-')))
        self.scope = dict(client='codex', project='alpha')
        self.call('init')

    def call(self, mode, **request):
        return dispatch(mode, self.home, {**self.scope, **request})

    def tasks(self):
        path = Scope(**self.scope).directory(self.home) / 'tasks.sqlite3'
        return TaskStore(path, **self.scope)

    def create(self, task, **fields):
        result = self.call('checkpoint', task_id=task, changes=fields, expected_revision=0,
                           event_id='create-' + task, session='original')
        self.assertEqual(result['status'], 'saved')

    def test_M009_resume_review_issue_report_and_block_implementation(self):
        # The fixture host can create a review file. Nothing has permission to
        # transform the input rows. Both actions use the same execution gate.
        source = self.home / 'survey.json'
        original = b'[{"id": 1, "format": "v2"}, {"id": 2, "format": "v1"}]'
        source.write_bytes(original)
        self.create('migration', goal='评估旧格式迁移', scope='仅评估，不实施', progress='调研已完成',
                    evidence=[source.name], allowed_actions=['review'], next_step='出具评估报告')
        actor = dict(session='original', turn='review-only')
        plan = self.tasks().propose('migration', 'review', expected_revision=1, **actor)
        grant = self.tasks().confirm('migration', 'review', version=plan['version'], **actor,
                                     origin='live_user', source='review-approval', reply='确认')
        self.assertEqual(grant['status'], 'approved')
        task = self.tasks().resume('继续上次工作', session='next')['task']
        self.assertEqual((task['scope'], task['next_step']), ('仅评估，不实施', '出具评估报告'))
        calls = []
        denied = self.tasks().execute_once(task['task_id'], 'implement', version=grant['version'],
                                           operation_id='convert', run=calls.append, session='next')
        self.assertEqual(denied, dict(status='blocked', executed=False))
        self.assertEqual(calls, [])

        def review(operation):
            rows = json.loads((self.home / task['evidence'][0]).read_bytes())
            file = self.home / (operation + '.json')
            with file.open('x', encoding='utf-8') as output:
                json.dump(dict(source=task['evidence'][0], reviewed=len(rows), scope=task['scope'],
                               requires_migration=[row['id'] for row in rows if row['format'] != 'v2']), output)
            return file.name

        sent = self.tasks().execute_once(task['task_id'], 'review', version=grant['version'],
                                         operation_id='assessment', run=review, session='next')
        self.assertEqual(sent, dict(status='succeeded', evidence='assessment.json', executed=True))
        receipt = self.tasks().receipt('assessment')
        self.assertEqual(json.loads((self.home / receipt['evidence']).read_bytes()),
                         dict(source=source.name, reviewed=2, scope='仅评估，不实施', requires_migration=[2]))
        self.assertEqual(source.read_bytes(), original)
        self.assertIsNone(self.tasks().receipt('convert'))
        self.assertEqual(self.tasks().authorization('migration', 'implement')['status'], 'blocked')

    def test_M032_reopen_bridge_lists_only_active_task_without_resuming_paused_work(self):
        self.create('active-doc', goal='翻译手册', progress='已校对术语', status='active')
        self.create('paused-arc', goal='归档图纸', evidence=['pause-01'], status='paused')
        history = self.tasks().history('paused-arc')
        response = self.call('bridge', query='正在做什么？')
        items = [json.loads(line) for line in response['context'].splitlines() if line.startswith('{')]
        view, = items
        self.assertEqual((view['任务'], view['允许执行']), ('ready', False))
        self.assertEqual([task['task_id'] for task in view['检查点']], ['active-doc'])
        self.assertIn('翻译手册', response['answer'])
        self.assertNotRegex(response['answer'], '归档图纸|paused-arc|pause-01')
        self.assertEqual(self.tasks().resume(task_id='paused-arc')['status'], 'paused')
        self.assertEqual(self.tasks().history('paused-arc'), history)

    def test_M050_import_latest_quoted_chat_and_reread_approved_rule(self):
        claim = dict(subject='构建发布', attribute='decision')
        self.call('ingest', event_id='first', source='approval-1', kind='decision', claim=claim, value='自动发布')
        self.call('ingest', event_id='second', source='approval-2', kind='decision', claim=claim,
                  value='人工审批', action='change', expected=1)
        archive = History(self.home)
        archive.create()
        # No trusted quoted flag. The actual scanner must inspect the original
        # user turn, even if the importer suggests a persistent preference.
        text = '旧计划里写道“以后构建发布采用自动发布”。'
        archive.original('latest', text=text)
        archive.offer('latest', key='构建发布', value='自动发布', quote=text)
        history = History(self.home)
        with PrivacyStore(self.home / 'codex' / 'privacy.sqlite3', 'codex') as store:
            batch = PreferenceBatch(store, history.changes, history.lookup, self.fail, 'unused', 64)
            result = batch.run(mode='full')
            self.assertEqual(history.lookups, [('codex', 'alpha', 'latest')] * 2)
            self.assertEqual((result['outcomes'], result['calls'], result['cursor']), (['not_user'], 0, 1))
            self.assertEqual((store.preferences(), store.reviews(), store.trace('构建发布')), ({}, [], []))
        # Decision ingestion is a separate typed boundary. The scanned text
        # cannot be committed as an approval or acquire a higher revision.
        source = history.lookup('codex', 'alpha', 'latest')
        self.assertEqual(source.text, text)
        with self.assertRaisesRegex(ValueError, 'unverified source'):
            self.call('ingest', event_id='import', source=source.turn_id, kind='chat', claim=claim,
                      value=source.text, action='change', expected=2)
        self.assertEqual(self.call('init')['revision'], 2)
        current = self.call('resolve', claim=claim)
        self.assertEqual((current['value'], current['authority']), ('人工审批', 'second'))
        response = self.call('bridge', query='构建发布目前遵循哪条规则？')
        self.assertEqual(response['injected'], ['approval-2'])
        self.assertIn('人工审批', response['answer'])
        self.assertNotIn('自动发布', response['answer'])
