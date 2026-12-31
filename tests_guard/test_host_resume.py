"""Read synthetic checkpoints through the paired host context/revision channel."""
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.ledger import instant
from memory_guard.privacy import PrivacyStore
from memory_guard.task_resume import TaskResumeRequest
from memory_guard.tasks import TaskStore


ENV = dict(branch='release', build='B17', attempt=1, environment='isolated')
RUN = dict(id='run-17', build='B17', attempt=1, status='started')


class HostResumeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('codex', 'fixture')
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True)
        self.store = TaskStore(self.ledger.directory / 'tasks.sqlite3', self.scope.client, self.scope.project)
        self.sources = SimpleNamespace(scope=self.scope, bank='bound', engine=object(), request=object())
        self.probe = Mock(return_value=dict(RUN, status='running'))
        self.binding = TaskResumeRequest(scope=self.scope, session='new', environment=dict(ENV), probe=self.probe)
        self.lookup = Mock(side_effect=lambda query: self.binding)
        self.branch = 'release'
        self.host = self.reader()

    def reader(self):
        return VerifiedHostReader(self.ledger, self.sources, (), branch=self.branch, task_lookup=self.lookup,
                                  allow_mixed_recall=self.fail)

    def save(self, task='UI-17', *, turn_ref=None, **changes):
        fields = dict(title='桌面导航', goal='目标-' + task, progress='进度-' + task, next_step='下一步-' + task,
                      constraints=['禁止发布'], evidence=['证据-' + task], authorization_source='仅评估',
                      environment=ENV, test=dict(build='B17', attempt=1, status='passed', evidence='test-17'))
        saved = self.store.checkpoint(task, fields | changes, expected_revision=0, event_id='start-' + task,
                                      session='original', turn_ref=turn_ref)
        self.assertEqual(saved['status'], 'saved')

    async def context(self, query='继续'):
        return await self.host.request('codex', 'fixture', 'context', query, branch=self.branch)

    async def revision(self):
        return await self.host.request('codex', 'fixture', 'revision', branch=self.branch)

    async def pair(self, status, query='继续'):
        first = await self.context(query)
        self.assertLessEqual(len(first['context'].encode()), 1800)
        row = json.loads(first['context'])
        self.assertEqual(row['任务'], status)
        self.assertIs(row['允许执行'], False)
        self.assertEqual(first['revision'], (await self.revision())['revision'])
        return row, first['answer']

    async def test_M007_M008_ambiguous_checkpoint_is_only_a_choice_until_selected(self):
        self.save()
        self.save('API-18', title='偏好提取', run=RUN)
        self.save('OLD-19', title='已暂停', status='paused')
        prior = self.store.history('API-18')
        row, reply = await self.pair('choose')
        self.assertCountEqual(row['检查点'], [dict(task_id='UI-17', title='桌面导航'),
                                            dict(task_id='API-18', title='偏好提取')])
        for name in ('桌面导航', '偏好提取', '选择'):
            self.assertIn(name, reply)
        self.assertNotRegex(str(row) + reply, '已暂停|目标-|进度-|下一步-|仅评估|证据-|禁止发布|run-17')
        self.binding = replace(self.binding, task_id='UI-17')
        selected, answer = await self.pair('ready')
        self.assertNotIn('API-18', str(selected) + answer)
        for token in ('进度-UI-17', '下一步-UI-17', '禁止发布'):
            self.assertIn(token, answer)
        self.probe.assert_not_called()
        self.assertEqual(self.store.history('API-18'), prior)

    async def test_M010_running_exit_timeout_and_wrong_run_never_permit_restart(self):
        self.save(run=RUN)
        _, reply = await self.pair('track')
        self.assertIn('只读', reply)
        self.assertIn('重复启动', reply)
        self.assertEqual(self.probe.call_count, 2)
        self.probe.return_value = dict(RUN, status='exited', evidence='exit-17')
        _, reply = await self.pair('read_result')
        self.assertIn('回执', reply)
        for change in (dict(id='sibling'), dict(attempt=2), dict(build='B18'), dict(status='exited'),
                       dict(attempt=True)):
            with self.subTest(change=change):
                self.probe.return_value = dict(RUN, status='running') | change
                await self.pair('verify')
        self.probe.side_effect = TimeoutError('private probe detail')
        row, reply = await self.pair('verify')
        self.assertIn('重复启动', reply)
        self.assertNotIn('private probe detail', str(row) + reply)
        self.assertEqual(len(self.store.history('UI-17')), 1)

    async def test_M010_M035_old_run_is_not_probed_after_checkpoint_build_change(self):
        self.save(run=dict(RUN, build='B16'))
        await self.pair('verify')
        self.probe.assert_not_called()

    async def test_M035_old_terminal_run_and_missing_test_identity_cannot_confirm_progress(self):
        self.save(run=dict(RUN, build='B16', status='passed', evidence='old'))
        self.save('API-18', test=dict(status='passed', evidence='unbound'))
        for task in ('UI-17', 'API-18'):
            self.binding = replace(self.binding, task_id=task)
            view, answer = await self.pair('verify')
            self.assertNotRegex(str(view) + answer, '进度-|下一步-|证据-')
        self.probe.assert_not_called()

    async def test_M010_changed_exit_receipt_invalidates_an_unchanged_status(self):
        self.save(run=RUN)
        self.probe.return_value = dict(RUN, status='exited', evidence='first-receipt')
        first = await self.context()
        self.assertEqual(json.loads(first['context'])['任务'], 'read_result')
        self.probe.return_value = dict(RUN, status='exited', evidence='different-receipt')
        with self.assertRaises(RuntimeError):
            await self.revision()

    async def test_M035_environment_and_binding_changes_invalidate_a_pending_read(self):
        self.save(run=RUN)
        initial = self.binding
        for changed in (None, replace(initial, session='other'), replace(initial, task_id='missing'),
                        replace(initial, environment=dict(ENV, attempt=2))):
            self.binding = initial
            await self.context()
            self.binding = changed
            with self.assertRaises(RuntimeError):
                await self.revision()
            with self.assertRaises(PermissionError):
                await self.revision()
        self.binding = initial
        await self.context()
        self.probe.return_value = dict(RUN, status='exited', evidence='exit-17')
        with self.assertRaises(RuntimeError):
            await self.revision()
        await self.pair('read_result')

    async def test_M035_changed_build_and_unknown_attempt_require_recheck_without_old_progress(self):
        self.save(run=RUN)
        for key, value, field in (('build', 'B18', 'changed_fields'), ('attempt', 2, 'changed_fields'),
                                  ('attempt', None, 'unchecked_fields'), ('build', '', 'unchecked_fields')):
            with self.subTest(key=key, value=value):
                live = ENV | {key: value}
                self.binding = replace(self.binding, environment=live)
                row, reply = await self.pair('verify')
                self.assertEqual(row[field], [key])
                self.assertEqual(row['test'], 'recheck')
                self.assertRegex(reply, '重新核验|复测')
                self.assertNotRegex(str(row) + reply, '进度-|证据-|下一步-|仅评估|test-17')
        self.probe.assert_not_called()

    async def test_M035_M064_explicit_old_branch_only_reports_recheck(self):
        self.save(run=RUN)
        self.branch = ''
        self.host = self.reader()
        self.binding = replace(self.binding, environment=dict(ENV, branch='other'))
        await self.pair('missing')
        self.binding = replace(self.binding, task_id='UI-17')
        row, reply = await self.pair('verify')
        self.assertEqual(row['检查点'], [])
        self.assertEqual(row['changed_fields'], ['branch'])
        self.assertEqual(row['test'], 'recheck')
        self.assertIn('原测试不能证明当前构建通过', reply)
        self.assertNotRegex(str(row) + reply, '桌面导航|进度-|证据-|下一步-|仅评估|禁止发布|test-17')
        self.probe.assert_not_called()

    async def test_M064_branch_only_checkpoint_does_not_imply_a_test_or_build(self):
        self.store.checkpoint('DOC-17', dict(title='校对目录', branch='draft', progress='已核对前三章'),
                              expected_revision=0, event_id='start-doc')
        for branch, reason in (('release', '分支已变化'), ('', '分支尚未核验')):
            with self.subTest(branch=branch):
                self.branch = branch
                self.host = self.reader()
                self.binding = replace(self.binding, task_id='DOC-17', environment=dict(branch=branch))
                row, reply = await self.pair('verify')
                self.assertEqual(row['检查点'], [])
                for text in (reason, '只读', '重新核验', '勿重复启动'):
                    self.assertIn(text, reply)
                self.assertNotRegex(str(row) + reply, 'DOC-17|校对目录|draft|已核对前三章|测试|构建|复测')
        self.probe.assert_not_called()

    async def test_M020_withdrawal_blocks_both_pending_and_later_reads(self):
        path = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(path, 'codex') as policy:
            self.save(turn_ref=policy.turn_ref('source'))
            self.assertIn('进度-UI-17', (await self.context())['context'])
            policy.block('source')
        with self.assertRaises(RuntimeError):
            await self.revision()
        row, reply = await self.pair('missing')
        self.assertNotIn('UI-17', str(row) + reply)

    async def test_M007_M039_previous_selection_cannot_override_topic_or_id(self):
        self.save(run=RUN)
        self.save('API-18', title='偏好提取')
        self.binding = replace(self.binding, task_id='UI-17')
        for question in ('继续任务 API-18', '继续偏好提取任务'):
            row, reply = await self.pair('missing', question)
            self.assertEqual(row['检查点'], [])
            self.assertNotRegex(str(row) + reply, 'UI-17|桌面导航|进度-|证据-')
        self.probe.assert_not_called()
        await self.pair('track', '继续桌面导航任务')

    async def test_M034_over_budget_hides_incomplete_constraints_and_progress(self):
        self.save(constraints=['核对发布范围。' * 160 + '禁止发布'])
        row, reply = await self.pair('degraded')
        self.assertEqual(row['检查点'], [])
        self.assertIn('限制', reply)
        self.assertNotRegex(str(row) + reply, '核对发布范围|进度-|授权来源')

    async def test_M007_M088_dated_selection_requires_activity_in_the_requested_window(self):
        now = instant('2026-06-05T08:00:00+08:00')
        self.ledger.clock = lambda: now
        self.host = VerifiedHostReader(self.ledger, self.sources, (), branch=self.branch, time_zone='UTC+08:00',
                                       task_lookup=self.lookup, allow_mixed_recall=self.fail)
        with patch('memory_guard.tasks.time', SimpleNamespace(time=lambda: now - 86400)):
            self.save(run=RUN)
        with patch('memory_guard.tasks.time', SimpleNamespace(time=lambda: now - 60)):
            self.save('UI-18', run=RUN)
        self.binding = replace(self.binding, task_id='UI-18')
        question = '继续昨天的桌面导航任务'
        await self.pair('missing', question)
        self.probe.assert_not_called()
        self.binding = replace(self.binding, task_id='UI-17')
        await self.pair('track', question)
        self.assertEqual(self.probe.call_count, 2)

    async def test_M007_unmatched_host_lookup_keeps_facts_without_a_legacy_task_fallback(self):
        self.save(run=RUN)
        self.ledger.record(Claim('Desktop', 'version'), value='17', source='local', kind='world', event_id='v')
        self.binding = None
        self.host = VerifiedHostReader(self.ledger, self.sources, (), branch=self.branch, task_lookup=self.lookup)
        for query in ('继续', 'Desktop 当前版本号是多少？只答版本号。'):
            first = await self.context(query)
            self.assertNotIn('UI-17', str(first))
            self.assertNotIn('进度-', str(first))
            await self.revision()
        self.assertEqual(first['answer'], '17')
        self.probe.assert_not_called()

    async def test_M007_M082_mixed_recall_cannot_restore_task_on_empty_result_or_timeout(self):
        self.save(run=RUN)
        self.binding = None
        recall = AsyncMock(side_effect=[SimpleNamespace(results=[]), TimeoutError('no result')])
        self.sources.engine = SimpleNamespace(recall_async=recall)
        self.host = VerifiedHostReader(self.ledger, self.sources, (), branch=self.branch,
                                       task_lookup=self.lookup, allow_mixed_recall=lambda q: True)
        for attempt in range(2):
            first = await self.context()
            self.assertNotRegex(str(first), 'UI-17|进度-|证据-|下一步-|仅评估|桌面导航')
            await self.revision()
            self.assertEqual(recall.await_count, attempt + 1)
        self.assertIn('超时', first['answer'])
        self.probe.assert_not_called()

    async def test_M070_invalid_binding_rejected_and_blank_queries_do_not_probe_or_inject(self):
        self.save(run=RUN)
        initial = self.binding
        for invalid in (dict(task_id='UI-17'), True, replace(initial, scope=Scope('dsh', 'fixture')),
                        replace(initial, scope=Scope('codex', 'other')),
                        replace(initial, environment=dict(ENV, branch='other'))):
            self.binding = invalid
            with self.assertRaises((ValueError, PermissionError)):
                await self.context()
        self.lookup.reset_mock()
        first = await self.context('')
        await self.revision()
        self.assertNotIn('UI-17', str(first))
        self.lookup.assert_not_called()
        self.probe.assert_not_called()
