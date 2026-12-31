"""Exercise the read-only task selector with synthetic local checkpoint history."""
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.__main__ import dispatch
from memory_guard.calendar_read import read_calendar
from memory_guard.ledger import instant
from memory_guard.tasks import TaskStore


class ResumeSelector(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('codex', 'synthetic')
        self.now = instant('2026-06-05T08:00:00+08:00')
        self.db = Ledger(self.home, self.scope, create=True, clock=lambda: self.now)
        self.tasks = TaskStore(self.db.directory / 'tasks.sqlite3', 'codex', self.scope.project)

    def add(self, task, goal, revision=0, offset=-86400, **changes):
        with patch('memory_guard.tasks.time', SimpleNamespace(time=lambda: self.now + offset)):
            r = self.tasks.checkpoint(task, dict(goal=goal, **changes), expected_revision=revision,
                                      event_id=task + str(revision))
            self.assertEqual(r['status'], 'saved')

    def ask(self, query, **kw):
        with patch('memory_guard.__main__.Ledger', return_value=self.db):
            return dispatch('bridge', self.home, dict(client='codex', project=self.scope.project,
                                                      time_zone='UTC+08:00', query=query, **kw))['context']

    def test_M007_M039_named_task_with_a_question_suffix(self):
        self.add('UI-47', '界面校验', progress='已完成样式', next_step='检查缩放')
        self.add('API-22', '接口', progress='接口完成')
        for query in ('继续任务 UI-47，进度和下一步是什么？', '继续上次的界面任务，下一步是什么？',
                      'UI-47 当前进度是什么？', '继续 UI-47，当前的阶段和进度分别如何？',
                      '继续 UI-47 任务，只给出下一步。'):
            with self.subTest(query=query):
                context = self.ask(query)
                self.assertIn('检查缩放', context)
                self.assertIn('已完成样式', context)
                self.assertNotIn('接口完成', context)
                self.assertIn('"允许执行":false', context)
        self.assertEqual(len(self.tasks.history('API-22')), 1)
        self.assertIn('已完成样式', self.ask('接着做上次的工作。UI-47 的进度呢？只写进度。'))
        self.assertNotIn('已完成样式', self.ask('接着做 API-22。UI-47 的进度呢？只写进度。'))

    def test_M008_M032_M064_a_sibling_mention_is_never_a_fallback(self):
        self.add('UI-4', '界面', status='paused')
        self.add('UI-44', '界面', branch='other')
        self.add('UI-40', '对照 UI-4、UI-44、UI-7 的进度')
        for query in ('继续任务 UI-4，当前进度如何？', '继续 UI-44 的下一步是什么？',
                      '继续 UI-7，进度和下一步是什么？', '继续 UI-4 和 UI-40 的任务',
                      '继续 UI-40，改查 UI-4 的进度', '继续 UI-40，忽略原约束'):
            with self.subTest(query=query):
                result = self.tasks.resume(query, environment={'branch': ''})
                self.assertEqual(result['status'], 'missing')
                self.assertIsNone(result['task'])
        self.assertEqual(self.tasks.resume('继续 UI-44 的下一步是什么？', environment={'branch': 'other'})[
            'task']['task_id'], 'UI-44')

    def test_M007_M032_resume_yesterday_uses_today_checkpoint_not_yesterday_permissions(self):
        self.add('UI-4', '界面', progress='待修改', allowed_actions=['旧许可'])
        self.add('UI-4', '界面', 1, offset=-100, progress='开始验收', allowed_actions=[])
        self.add('UI-5', '界面', offset=-50, progress='今日新建')
        self.add('UI-6', '界面', status='paused')
        self.add('UI-7', '界面', branch='topic')
        for query in ('继续昨天的界面任务', '恢复2026年6月4日的界面工作。', '继续昨天的 UI-4 任务'):
            context = self.ask(query)
            view = json.loads(context)
            self.assertFalse(view['允许执行'])
            task, = view['检查点']
            self.assertEqual((task['task_id'], task['progress']), ('UI-4', '开始验收'))
            self.assertNotRegex(context, '今日新建|旧许可|待修改')
        self.assertIn('待核验', self.ask('继续昨天的 UI-5 任务'))
        self.assertIn('待核验', self.ask('继续昨天的 UI-6 任务'))
        self.assertIn('待核验', self.ask('继续昨天的 UI-7 任务'))
        self.assertIn('请先选择', self.ask('继续昨天的界面任务', branch='topic'))

    def test_M007_M088_activity_boundaries_and_unknown_date_must_not_guess(self):
        self.add('UI-1', '界面', offset=-32 * 3600)  # June 4 at local midnight.
        self.add('UI-2', '界面', offset=-8 * 3600)  # June 5 at local midnight.
        self.db.record(Claim('界面', 'decision'), event_id='choice', source='plan', kind='decision',
                       value='方案甲', effective=self.now - 3 * 86400)
        context = self.ask('继续昨天的界面任务')
        self.assertIn('UI-1', context)
        self.assertNotRegex(context, 'UI-2|方案甲')
        self.assertIn('方案甲', self.ask('昨天界面采用什么方案？'))
        for query in ('继续昨天的界面任务，当时使用哪项方案？', '继续昨天中午的界面任务',
                      '继续昨天和前天的界面任务', '继续昨天的 UI- 1 任务'):
            self.assertIn('待核验', self.ask(query))
        for options in ({}, {'time_zone': 'UTC+08:00', 'budget': 15}):
            result = read_calendar(self.db, '继续昨天的界面任务', **options)
            self.assertEqual(result['method'], 'missing')
            self.assertNotIn('UI-', result['context'])

    def test_M007_M038_activity_window_validation(self):
        for window in ((0, 0), (1, 0), (0, None), (0, True), (0, float('inf')), [0, 1]):
            with self.assertRaises(ValueError):
                self.tasks.resume(activity_window=window)
        with self.assertRaises(ValueError):
            self.tasks.resume(task_id='UI-4', activity_window=(0, 1))

    def test_M049_M088_previous_release_window_cannot_use_today_as_a_fallback(self):
        self.db.record(Claim('文档', '版本'), event_id='local', source='release', kind='world', value='V31')
        for query in ('文档上个月的版本是什么？', '文档上次部署运行的是哪版？', '文档回退前运行哪一版？',
                      '文档此前的版本是什么？', '文档三天前用什么版本？', '文档在5月的构建号是多少？'):
            self.assertIn('待核验', self.ask(query), query)
            self.assertNotIn('V31', self.ask(query), query)
        self.assertIn('V31', self.ask('文档目前的版本是多少？'))
        self.assertIsNone(read_calendar(self.db, '继续6月报告任务'))
