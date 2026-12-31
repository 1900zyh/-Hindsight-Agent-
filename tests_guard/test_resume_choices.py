"""A task selector must not reveal sibling details before a choice is made."""
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from memory_guard import Ledger, Scope
from memory_guard.delivery import deliver
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read, read_verified
from memory_guard.tasks import TaskStore
from tests_guard.evidence import _choice_replay
from tests_guard.task_questions import cases, historical_choice


class ResumeChoiceTests(unittest.IsolatedAsyncioTestCase):
    def test_M008_archived_and_current_choice_prompts_are_distinct(self):
        original = historical_choice()
        current, = [q for q in cases() if q['id'] == 'M008']
        self.assertTrue(original['injected'])
        self.assertEqual(current['injected'], [])
        self.assertNotRegex(current['context'], 'evidence|progress|goal|constraints|next_step')
        self.assertTrue(_choice_replay(original, current)['matched'])
        for changed in (dict(query='另一个问题'), dict(must=[]), dict(injected=original['injected']),
                        dict(context=original['context'])):
            with self.assertRaises(ValueError):
                _choice_replay(original, current | changed)

    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('codex', 'resume-fixture')
        self.db = Ledger(home, self.scope, create=True)
        self.store = TaskStore(self.db.directory / 'tasks.sqlite3', self.scope.client, self.scope.project)
        for uid, title in [('A-1', '检查界面'), ('B-2', '')]:
            fields = dict(title=title, goal='内部目标' + uid, phase='内部阶段', scope='内部范围',
                          progress='内部进度' + uid, next_step='内部步骤', constraints=['内部限制'],
                          evidence=['内部回执'], risk='内部风险', authorization_source='内部授权')
            self.store.checkpoint(uid, fields, expected_revision=0, event_id='save-' + uid)

    def test_M008_no_goal_fallback_for_untitled_candidates(self):
        for query in ('', '继续', '正在做什么', '继续，只填进度', '继续，只填授权来源'):
            with self.subTest(query=query):
                context = read(self.db, query)['context']
                choice, = [json.loads(line) for line in context.splitlines() if line.startswith('{')]
                self.assertEqual(choice['任务'], 'choose')
                self.assertIs(choice['允许执行'], False)
                self.assertEqual(choice['检查点'], [{'task_id': 'A-1', 'title': '检查界面'}, {'task_id': 'B-2'}])
                self.assertNotIn('内部', context)
                answer = deliver(context, query, '内部进度A-1').text
                self.assertIn('选择', answer)
                self.assertNotIn('内部', answer)

    def test_M007_M039_selection_restores_only_requested_checkpoint(self):
        for uid, sibling in [('A-1', 'B-2'), ('B-2', 'A-1')]:
            query = f'继续 {uid}，只填进度'
            context = read(self.db, query)['context']
            self.assertNotIn(sibling, context)
            self.assertIn('内部限制', context)
            self.assertEqual(deliver(context, query).text, '内部进度' + uid)

    async def test_M008_M039_host_task_filter_keeps_preferences(self):
        with PrivacyStore(self.db.directory.parent / 'privacy.sqlite3', self.scope.client) as prefs:
            prefs.manual('单位', '公制')
        resolver = SimpleNamespace(scope=self.scope)
        for query in ('', '继续', '继续任务 A-1'):
            with self.subTest(query=query):
                self.assertIn('检查点', read(self.db, query)['context'])
                direct = read(self.db, query, _include_tasks=False)
                verified = await read_verified(self.db, resolver, (), query, _include_tasks=False)
                self.assertEqual(direct['context'], verified['context'])
                self.assertIn('公制', direct['context'])
                self.assertNotRegex(direct['context'], 'A-1|B-2|内部|检查点')
