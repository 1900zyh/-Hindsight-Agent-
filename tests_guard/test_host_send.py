"""Host-owned answer delivery after a tool call or an earlier model request."""
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.task_resume import TaskResumeRequest
from memory_guard.tasks import TaskStore


class HostSendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('dsh', 'send-fixture')
        self.route = self.scope.client, self.scope.project
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True)
        self.sources = HindsightSources(object(), object(), self.scope, 'fixture-bank')
        self.host = VerifiedHostReader(self.ledger, self.sources, ())
        self.query = 'driver 当前版本号是多少？只答版本号。'
        self.sent = []

    def record(self, action, value=None):
        event = 'receipt-' + action
        self.ledger.record(Claim('driver', 'version'), event_id=event, source=event, kind='user',
                           action=action, value=value, expected=self.ledger.revision)

    async def previous(self, query):
        snapshot = await self.host.request(*self.route, 'context', query)
        check = await self.host.request(*self.route, 'revision')
        self.assertEqual(snapshot['revision'], check['revision'])
        return snapshot['answer']

    async def test_send_reloads_user_correction_and_withdrawal_after_a_verified_read(self):
        self.record('fact', '6')
        self.assertEqual(await self.previous(self.query), '6')
        self.record('correct', '7')
        self.assertIs(await self.host.send_answer(*self.route, self.query, self.sent.append), True)
        self.assertEqual(self.sent, ['7'])
        self.sent.clear()
        self.record('withdraw')
        self.assertIs(await self.host.send_answer(*self.route, self.query, self.sent.append), True)
        notice, = self.sent
        self.assertIn('已撤回', notice)
        self.assertNotRegex(notice, '6|7')

    async def test_missing_answer_and_no_draft_parameter(self):
        with self.assertRaises(TypeError):
            await self.host.send_answer(*self.route, self.query, self.sent.append, draft='6')
        self.assertIs(await self.host.send_answer(*self.route, self.query, self.sent.append), True)
        self.assertEqual(self.sent, ['待核验'])

    async def test_context_only_read_emits_an_explicit_abstention(self):
        self.ledger.record(Claim('围栏', 'decision'), event_id='panel', source='piece', value='木片', kind='decision')
        question = '围栏需要多长时间？'
        self.assertTrue(await self.host.send_answer(*self.route, question, self.sent.append))
        notice, = self.sent
        self.assertTrue(notice.startswith('待核验。'))
        self.assertNotIn('木片', notice)

    async def test_tool_selects_another_task_and_late_rebinding_stops_delivery(self):
        store = TaskStore(self.ledger.directory / 'tasks.sqlite3', *self.route)
        bindings = []
        for task in ('UI-17', 'API-18'):
            fields = dict(title=task, goal='核对-' + task, progress='进度-' + task, next_step='检查-' + task,
                          evidence=['凭据-' + task])
            saved = store.checkpoint(task, fields, expected_revision=0, event_id='start-' + task, session='prior')
            self.assertEqual(saved['status'], 'saved')
            bindings.append(TaskResumeRequest(scope=self.scope, session='current', task_id=task))
        first, second = bindings
        lookup = Mock(return_value=first)
        self.host = VerifiedHostReader(self.ledger, self.sources, (), task_lookup=lookup)
        self.assertIn('进度-UI-17', await self.previous('继续'))
        lookup.return_value = second
        self.assertIs(await self.host.send_answer(*self.route, '继续', self.sent.append), True)
        answer, = self.sent
        self.assertIn('进度-API-18', answer)
        self.assertNotIn('UI-17', answer)
        self.sent.clear()
        lookup.side_effect = [second, first]
        self.assertIs(await self.host.send_answer(*self.route, '继续', self.sent.append), False)
        notice, = self.sent
        self.assertIn('核验', notice)
        self.assertNotRegex(notice, 'UI-17|API-18|进度')

    async def test_failed_transport_is_not_retried_and_releases_the_channel(self):
        self.record('fact', '6')
        write = Mock(side_effect=OSError('disconnected'))
        with self.assertRaises(OSError):
            await self.host.send_answer(*self.route, self.query, write)
        write.assert_called_once_with('6')
        self.record('correct', '7')
        self.assertIs(await self.host.send_answer(*self.route, self.query, self.sent.append), True)
        self.assertEqual(self.sent, ['7'])

    async def test_M017_compact_version_is_explicit_and_keeps_requested_sources(self):
        self.record('fact', '6')
        self.record('correct', '7')
        query = 'driver version?'
        for compact in (False, True):
            self.assertTrue(await self.host.send_answer(*self.route, query, self.sent.append,
                                                        compact_version=compact))
        self.assertIn('receipt-correct', self.sent[0])
        self.assertEqual(self.sent[1], '7')
        self.assertTrue(await self.host.send_answer(*self.route, 'driver 当前版本和依据是什么？',
                                                    self.sent.append, compact_version=True))
        self.assertIn('receipt-correct', self.sent[2])
        self.record('withdraw')
        self.assertTrue(await self.host.send_answer(*self.route, query, self.sent.append, compact_version=True))
        self.assertNotRegex(self.sent[3], '6|7')

    async def test_M019_unreadable_ledger_sends_one_notice_and_transport_timeout_propagates(self):
        self.record('fact', '6')
        self.ledger.path.rename(self.ledger.path.with_suffix('.offline'))
        self.assertFalse(await self.host.send_answer(*self.route, self.query, self.sent.append))
        notice, = self.sent
        self.assertIn('待核验', notice)
        self.assertNotIn('6', notice)
        write = Mock(side_effect=TimeoutError())
        with self.assertRaises(TimeoutError):
            await self.host.send_answer(*self.route, self.query, write)
        write.assert_called_once_with(notice)

    async def test_invalid_caller_or_arguments_never_send(self):
        for client, project, branch in [('dsh', 'other', ''), ('codex', self.scope.project, ''),
                                        (*self.route, 'elsewhere')]:
            with self.assertRaises(PermissionError):
                await self.host.send_answer(client, project, self.query, self.sent.append, branch)
        for query in ('', '  ', None, 'x' * 4001):
            with self.assertRaises(ValueError):
                await self.host.send_answer(*self.route, query, self.sent.append)
        with self.assertRaises(TypeError):
            await self.host.send_answer(*self.route, self.query, None)
        self.assertEqual(self.sent, [])

    async def test_unfinished_context_cannot_be_consumed_by_send(self):
        self.record('fact', '6')
        snapshot = await self.host.request(*self.route, 'context', self.query)
        with self.assertRaises(RuntimeError):
            await self.host.send_answer(*self.route, self.query, self.sent.append)
        self.assertEqual(self.sent, [])
        self.assertEqual((await self.host.request(*self.route, 'revision'))['revision'], snapshot['revision'])
        self.assertIs(await self.host.send_answer(*self.route, self.query, self.sent.append), True)
        self.assertEqual(self.sent, ['6'])
