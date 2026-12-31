"""Current names over pinned originals, without ranking or installed services."""
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.host_reader import VerifiedHostReader


class PinnedNameTests(IsolatedAsyncioTestCase):
    query = '东馆的幕布固定现在用什么方案？只答方案名。'
    alias = '东馆的挂幕现在用什么方案？只答方案名。'

    def setUp(self):
        self.now = 100
        self.scope = Scope('codex', 'theatre')
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: self.now)
        self.engine = SimpleNamespace(recall_async=AsyncMock())
        self.sources = HindsightSources(self.engine, object(), self.scope, 'stage',
                                        bank_generation=AsyncMock(return_value=3))
        self.outcomes = {}
        self.sources.resolve = AsyncMock(side_effect=lambda s: dict(status=self.outcomes.get(s.source, 'verified')))
        self.specs = []
        self.save('木架', 1)
        self.save('钢绳', 2, branch='west')
        self.save('胶带', 3, subject='幕布固定备件')
        self.current = self.save('挂钩', 4, aliases=['挂幕'], action='change')

    def save(self, value, at, *, subject='幕布固定', branch='east', **kwargs):
        claim = Claim(subject, 'decision', branch=branch)
        doc = 'doc-' + str(len(self.specs))
        spec = SourceSpec(self.scope, self.sources.bank, claim, value, doc, 'r1', str(uuid4()), kind='decision')
        self.specs.append(spec)
        self.ledger.record(claim, event_id=doc, source=spec.source, value=value, kind='decision',
                           effective=at, expected=self.ledger.revision, **kwargs)
        return spec

    def host(self):
        return VerifiedHostReader(self.ledger, self.sources, self.specs, branch='east', branch_labels=('东馆',),
                                  allow_mixed_recall=lambda question: True)

    def assert_only(self, *expected):
        self.engine.recall_async.assert_not_called()
        self.assertEqual({call.args[0] for call in self.sources.resolve.await_args_list}, set(expected))
        self.sources.resolve.reset_mock()

    async def ask(self, query):
        host = self.host()
        result = await host.request('codex', 'theatre', 'context', query, 'east')
        check = await host.request('codex', 'theatre', 'revision', branch='east')
        self.assertEqual(check['revision'], result['revision'])
        self.assertNotRegex(str(result), '木架|钢绳|胶带')
        return result

    async def test_M064_M088_only_bound_current_original_is_checked(self):
        for query in (self.query, self.alias):
            result = await self.ask(query)
            self.assertEqual(result['answer'], '挂钩')
            self.assertIn(self.current.source, result['context'])
            self.assertGreaterEqual(self.sources.resolve.await_count, 2)
            self.assert_only(self.current)
        for site in ('西馆', '东馆后台', '外场'):
            result = await self.ask(self.alias.replace('东馆', site))
            self.assertIn('待核验', result['answer'])
            self.assertNotRegex(str(result), '挂钩|hs-')
            self.assert_only()

    async def test_M081_M093_same_value_cannot_replace_a_timed_out_alias(self):
        corroboration = self.save('挂钩', 5, aliases=['挂幕'])
        for order in range(2):
            self.specs.reverse()
            with self.subTest(order=order):
                self.outcomes[corroboration.source] = 'timeout'
                result = await self.ask(self.alias)
                self.assertIn('超时', result['answer'])
                self.assertNotRegex(str(result), '挂钩|hs-')
                self.assert_only(self.current, corroboration)
                self.outcomes.clear()
                verified = await self.host().read_decision(self.alias)
                self.assertEqual(verified['answer'], '挂钩')
                self.assertCountEqual(verified['injected'], [self.current.source, corroboration.source])
                self.assert_only(self.current, corroboration)

    async def test_M081_invalidated_alias_is_held_even_after_a_later_success(self):
        self.outcomes[self.current.source] = 'invalidated'
        result = await self.ask(self.alias)
        self.assertIn('待核验', result['answer'])
        self.assertNotRegex(str(result), '挂钩|hs-')
        self.assert_only(self.current)
        self.outcomes.clear()
        result = await self.ask(self.alias)
        self.assertIn('待核验', result['answer'])
        self.assert_only()

    async def test_M020_M081_withdrawal_precedes_origin_reads(self):
        self.ledger.record(self.current.claim, event_id='stop', source='receipt', kind='user', action='withdraw',
                           expected=self.ledger.revision)
        for query in (self.query, self.alias):
            result = await self.ask(query)
            self.assertRegex(result['answer'], '已撤回|待核验')
            self.assertNotRegex(str(result), '挂钩|hs-')
            self.assert_only()

    async def test_M091_clock_boundary_changes_the_selected_original(self):
        future = self.save('夹具', 110, action='change')
        host = self.host()
        previous = await host.request('codex', 'theatre', 'context', self.query, 'east')
        self.assertEqual(previous['answer'], '挂钩')
        self.assert_only(self.current)
        self.now = 110
        with self.assertRaises(RuntimeError):
            await host.request('codex', 'theatre', 'revision', branch='east')
        self.assert_only()
        self.assertEqual((await self.ask(self.query))['answer'], '夹具')
        self.assert_only(future)

    async def test_M064_branch_change_stops_before_rechecking_the_original(self):
        host = self.host()
        previous = await host.request('codex', 'theatre', 'context', self.alias, 'east')
        self.assertEqual(previous['answer'], '挂钩')
        self.assert_only(self.current)
        with self.assertRaises(PermissionError):
            await host.request('codex', 'theatre', 'revision', branch='west')
        self.assert_only()

    async def test_M081_late_loss_of_one_original_stops_multi_source_delivery(self):
        corroboration = self.save('挂钩', 5, aliases=['挂幕'])
        for lost in (self.current, corroboration):
            self.outcomes.clear()
            host = self.host()
            previous = await host.request('codex', 'theatre', 'context', self.alias, 'east')
            self.assertEqual(previous['answer'], '挂钩')
            self.assert_only(self.current, corroboration)
            self.outcomes[lost.source] = 'missing_document'
            with self.assertRaises(RuntimeError):
                await host.request('codex', 'theatre', 'revision', branch='east')
            checked = {call.args[0] for call in self.sources.resolve.await_args_list}
            self.assertIn(lost, checked)
            self.assertLessEqual(checked, {self.current, corroboration})
            self.engine.recall_async.assert_not_called()
            self.sources.resolve.reset_mock()

    async def test_M093_direct_read_of_failed_original_returns_no_answer_value(self):
        for status, message in (('timeout', '超时'), ('unavailable', '待核验'), ('missing_document', '待核验')):
            with self.subTest(status=status):
                self.outcomes[self.current.source] = status
                result = await self.host().read_decision(self.alias)
                self.assertIn(message, result['answer'])
                self.assertFalse(result['injected'])
                self.assertNotRegex(str(result), '挂钩|hs-')
                self.assert_only(self.current)
