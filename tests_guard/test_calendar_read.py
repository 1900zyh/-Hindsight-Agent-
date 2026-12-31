"""Calendar selection at the local JSON boundary uses only synthetic records."""
from tempfile import TemporaryDirectory
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.__main__ import dispatch
from memory_guard.answers import timeline
from memory_guard.calendar_read import read_calendar
from memory_guard.ledger import instant
from memory_guard.privacy import PrivacyStore
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.task_resume import TaskResumeRequest
from memory_guard.tasks import TaskStore


class CalendarResume(IsolatedAsyncioTestCase):
    def setUp(self):
        scope = Scope('codex', 'dated-tasks')
        self.now = instant('2026-06-06T12:00:00+08:00')
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), scope, create=True, clock=lambda: self.now)
        self.store = TaskStore(self.ledger.directory / 'tasks.sqlite3', scope.client, scope.project)
        self.sources = SimpleNamespace(scope=scope, bank='calendar', engine=object(), request=object())
        self.selected, self.build, self.probes = None, 'b1', []
        self.reader = VerifiedHostReader(self.ledger, self.sources, (), task_lookup=self.lookup,
                                         time_zone='UTC+08:00', allow_mixed_recall=self.fail)

    def lookup(self, query):
        def probe(run):
            self.probes.append(run['id'])
            return dict(run, status='running')
        return TaskResumeRequest(scope=self.ledger.scope, task_id=self.selected, session='new', probe=probe,
                                 environment=dict(build=self.build, attempt=1))

    def save(self, task, days):
        with patch('memory_guard.tasks.time.time', return_value=self.now - 86400 * days):
            row = self.store.checkpoint(task, dict(title='导航' + task, goal='未选目标', progress='私有进度',
                environment=dict(build='b1', attempt=1), run=dict(id=task, build='b1', attempt=1)),
                expected_revision=0, event_id='save-' + task)
            self.assertEqual(row['status'], 'saved')

    async def read(self, operation='context'):
        query = '继续昨天的导航任务' if operation == 'context' else ''
        return await self.reader.request('codex', 'dated-tasks', operation, query)

    async def test_M007_M035_activity_window_limits_selection_before_probing(self):
        self.save('A', 1)
        self.save('B', 1)
        self.save('C', 2)
        view = json.loads((await self.read())['context'])
        self.assertEqual(view['检查点'], [dict(task_id=k, title='导航' + k) for k in ('A', 'B')])
        await self.read('revision')
        self.selected = 'C'
        self.assertEqual(json.loads((await self.read())['context'])['任务'], 'missing')
        await self.read('revision')
        self.assertEqual(self.probes, [])
        self.selected = 'B'
        self.assertIn('只读跟踪', (await self.read())['answer'])
        await self.read('revision')
        self.assertEqual(self.probes, ['B', 'B'])
        await self.read()
        self.build = 'b2'
        with self.assertRaises(RuntimeError):
            await self.read('revision')
        self.assertIn('构建已变化', (await self.read())['answer'])
        await self.read('revision')
        self.assertEqual(self.probes, ['B'] * 3)

    async def test_M007_host_declines_and_midnight_moves_the_window(self):
        self.save('A', 1)
        await self.read()
        self.now += 86400
        with self.assertRaises(RuntimeError):
            await self.read('revision')
        self.now -= 86400
        self.reader = VerifiedHostReader(self.ledger, self.sources, (), task_lookup=lambda _: None,
                                         time_zone='UTC+08:00')
        pending = await self.read()
        self.assertIn('待核验', pending['answer'])
        self.assertNotIn('私有进度', str(pending))
        await self.read('revision')


class CalendarRead(TestCase):
    def setUp(self):
        self.home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('codex', 'calendar')
        self.now = instant('2026-06-06T12:00:00+08:00')
        self.db = Ledger(self.home, self.scope, create=True, clock=lambda: self.now)
        self.claim = Claim('离线同步', 'decision')
        self.save('乙', '2026-06-03')
        self.save('甲', '2026-06-01')

    def save(self, value, date, *, time='00:00', claim=None, **kwargs):
        key = str(self.db.revision + 1)
        self.db.record(claim or self.claim, event_id='event-' + key, kind=kwargs.pop('kind', 'decision'), value=value,
                       source=kwargs.pop('source', 'source-' + key), effective=date + 'T' + time + ':00+08:00',
                       **kwargs)

    def ask(self, text, zone='UTC+08:00', branch=''):
        with patch('memory_guard.__main__.Ledger', return_value=self.db):
            return dispatch('bridge', self.home, dict(query=text, time_zone=zone, client='codex',
                                                     project='calendar', branch=branch))

    def test_M088_compare_local_day_and_now_in_one_projection(self):
        row = self.ask('离线同步在 2026 年 6 月 2 日和现在分别用什么方案？')
        self.assertEqual(row['injected'], ['source-2', 'source-1'])
        self.assertIn('2026-06-02采用甲', row['answer'])
        self.assertIn('当前采用乙', row['answer'])
        for phrase in ('2026-06-02', '6 月 2 号中午', '本周二'):
            earlier = self.ask('离线同步' + phrase + '用哪个方案？只答方案名。')
            self.assertEqual(earlier['answer'], '甲')
            self.assertNotIn('乙', earlier['context'])
        self.assertEqual(self.ask('现在离线同步用哪个方案？只答方案名。')['answer'], '乙')

    def test_M089_late_source_never_enters_what_was_known(self):
        self.save('蓝线', '2026-03-02', claim=Claim('通知通道', 'decision'))
        row = self.ask('通知通道在 2026 年 3 月 3 日实际用什么方案？系统当时能确认吗？')
        self.assertEqual(row['injected'], ['source-3'])
        self.assertIn('蓝线', row['answer'])
        self.assertIn('当时无法确认', row['answer'])
        then = self.ask('通知通道在3月3日当时能确认吗？')
        self.assertFalse(then['injected'])
        self.assertNotIn('蓝线', str(then))
        then = self.ask('系统在3月3日当时知道通知通道用什么方案吗？')
        self.assertNotIn('蓝线', str(then))
        self.assertIn('当时无法确认', then['answer'])
        both = self.ask('3月3日通知通道的真实状态及系统当日已知情况？')
        self.assertIn('蓝线', both['answer'])
        self.assertIn('当时无法确认', both['answer'])

    def test_M088_M089_M091_whole_day_needs_no_internal_boundaries(self):
        self.assertEqual(self.ask('6月2日离线同步方案？', 'UTC')['injected'], [])
        self.assertEqual(self.ask('6月2日15:59离线同步方案？', 'UTC')['injected'], ['source-2'])
        self.assertEqual(self.ask('6月2日16:00离线同步方案？', 'UTC')['injected'], ['source-1'])
        self.now += 86400
        self.assertFalse(self.ask('6月6日离线同步当时能确认吗？')['injected'])
        self.assertTrue(self.ask('6月6日中午离线同步当时能确认吗？')['injected'])

    def test_M088_require_one_subject_one_date_and_an_explicit_offset(self):
        for zone in (None, '', 'UTC+15:00', 'UTC+08:75', 'UTC-00:00', 'EST', 0):
            row = self.ask('6月2日离线同步方案？', zone)
            self.assertIn('待核验', row['answer'])
            self.assertFalse(row['injected'])
        for text in ('6月2日用什么方案？', '6月2日和3日离线同步方案？', '6月2日离线同步备份方案？',
                     '6月2日离线同步方案UTC+01:00？', '6月7日离线同步方案？', '2月30日离线同步方案？',
                     '6月2日25:30离线同步方案？', '去年6月2日离线同步方案？', '离线同步当时呢？'):
            self.assertFalse(self.ask(text)['injected'], text)

    def test_M064_M081_M088_no_fallback_from_missing_remote_or_branch(self):
        self.save('外部', '2026-06-01', claim=Claim('控制器', 'decision'), source='hs-original')
        self.save('开发', '2026-06-01', claim=Claim('同步', 'decision', branch='dev'))
        for text in ('6月2日控制器方案？', '6月2日同步方案？'):
            self.assertFalse(self.ask(text)['injected'])
        self.assertEqual(self.ask('6月2日同步方案？', branch='dev')['injected'], ['source-4'])
        self.save('同名', '2026-06-01', claim=Claim('同步', 'decision'))
        self.assertFalse(self.ask('6月2日同步方案？', branch='dev')['injected'])

    def test_M020_M088_blocked_turn_and_revoked_claim(self):
        secret = Claim('校对', 'decision')
        with PrivacyStore(self.db.directory.parent / 'privacy.sqlite3', 'codex') as store:
            self.save('噪声', '2026-06-02', claim=secret, turn_ref=store.turn_ref('source-turn'))
            self.assertTrue(self.ask('6月2日校对方案？')['injected'])
            store.block('source-turn')
            self.assertFalse(self.ask('6月2日校对方案？')['injected'])
            self.save('独立依据', '2026-06-02', claim=secret)
            self.assertEqual(self.ask('6月2日校对方案？')['injected'], ['source-4'])
        self.save(None, '2026-06-04', kind='user', action='withdraw', expected=self.db.revision)
        self.assertFalse(self.ask('6月2日离线同步方案？')['injected'])

    def test_M084_M088_budget_and_revision_checked_before_delivery(self):
        self.assertIsNone(read_calendar(self.db, '继续6月报告任务'))
        query = '6月2日离线同步方案？'
        row = read_calendar(self.db, query, time_zone='UTC+08:00', budget=17)
        self.assertLessEqual(len(row['context'].encode()), 17)
        self.assertFalse(row['injected'])

        def change(*args, **kwargs):
            result = timeline(*args, **kwargs)
            self.save('丙', '2026-06-05')
            return result

        with patch('memory_guard.calendar_read.timeline', side_effect=change):
            with self.assertRaisesRegex(RuntimeError, 'revision changed'):
                self.ask(query)
