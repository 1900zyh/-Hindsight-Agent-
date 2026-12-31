"""A failed duplicate must not suppress independent proof or revive a former value."""
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.host_reader import VerifiedHostReader


class PartialPinnedTests(IsolatedAsyncioTestCase):
    name = '底板防滑现在采用什么方案？只答方案名。'
    alias = '防滑层现在采用什么方案？只答方案名。'

    def setUp(self):
        self.scope = Scope('dsh', 'workbench')
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: 100)
        self.engine = SimpleNamespace(recall_async=AsyncMock())
        self.sources = HindsightSources(self.engine, object(), self.scope, 'pin',
                                        bank_generation=AsyncMock(return_value=1))
        self.outcomes = {}
        self.sources.resolve = AsyncMock(side_effect=lambda s: dict(status=self.outcomes.get(s.source, 'verified')))
        self.specs = []
        self.claim = Claim('底板防滑', 'decision')
        self.obsolete = self.add('旧胶垫', 1)
        self.first = self.add('纹面胶垫', 2, action='change')

    def add(self, value, at, **options):
        doc = 'item-' + str(len(self.specs))
        spec = SourceSpec(self.scope, 'pin', self.claim, value, doc, 'r1', str(uuid4()), kind='decision')
        self.specs.append(spec)
        self.ledger.record(self.claim, event_id=doc, source=spec.source, value=value, kind='decision',
                           effective=at, expected=self.ledger.revision, **options)
        return spec

    def host(self):
        return VerifiedHostReader(self.ledger, self.sources, self.specs)

    def tearDown(self):
        self.engine.recall_async.assert_not_called()
        self.assertNotIn(self.obsolete, [call.args[0] for call in self.sources.resolve.await_args_list])

    async def assert_survivor(self, query, spec, *failures):
        result = await self.host().read_decision(query)
        self.assertEqual((result['answer'], result['method']), ('纹面胶垫', 'record'))
        self.assertEqual(result['injected'], [spec.source])
        self.assertEqual(result['live_sources'], [spec.source])
        self.assertIn(spec.source, result['context'])
        self.assertNotIn('旧胶垫', result['context'])
        for other in self.specs:
            if other != spec:
                self.assertNotIn(other.source, result['context'])
        self.assertCountEqual(result.get('failures', []), failures)

    async def test_M081_M088_first_read_keeps_alias_with_independent_current_proof(self):
        second = self.add('纹面胶垫', 3, aliases=['防滑层'])
        self.outcomes[self.first.source] = 'invalidated'
        await self.assert_survivor(self.alias, second, 'invalidated')
        self.sources.resolve.reset_mock()
        self.outcomes.clear()
        await self.assert_survivor(self.alias, second)
        self.assertEqual({call.args[0] for call in self.sources.resolve.await_args_list}, {second})

    async def test_M081_M088_missing_latest_duplicate_does_not_suppress_the_same_name(self):
        second = self.add('纹面胶垫', 3)
        self.specs.reverse()
        self.outcomes[second.source] = 'missing_document'
        await self.assert_survivor(self.name, self.first, 'missing_document')

    async def test_M081_M088_surviving_value_cannot_restore_old_reason_or_links(self):
        target = Claim('卡扣', 'decision')
        older = self.add('纹面胶垫', 3, action='change', reason='旧原因', links=[target])
        latest = self.add('纹面胶垫', 4, action='change', reason='新原因')
        self.outcomes[latest.source] = 'missing_document'
        result = await self.host().read_decision(self.name)
        self.assertEqual(result['answer'], '纹面胶垫')
        self.assertIn(older.source, result['injected'])
        self.assertNotRegex(result['context'], '旧原因|新原因|卡扣')
        row = self.ledger.resolve(self.claim)
        self.assertIsNone(row['reason'])
        self.assertFalse(row['links'])
        historical = self.ledger.resolve(self.claim, at=3)
        self.assertEqual((historical['reason'], historical['links']), ('旧原因', [target.key]))

    async def test_M081_missing_alias_owner_cannot_borrow_the_canonical_names_proof(self):
        second = self.add('纹面胶垫', 3, aliases=['防滑层'])
        self.outcomes[second.source] = 'missing_document'
        result = await self.host().read_decision(self.alias)
        self.assertIn('待核验', result['answer'])
        self.assertFalse(result['injected'])
        self.assertNotRegex(result['context'], '旧胶垫|纹面胶垫|hs-')
        await self.assert_survivor(self.name, self.first)

    async def assert_alias_pending(self):
        host = self.host()
        result = await host.request('dsh', 'workbench', 'context', self.alias)
        check = await host.request('dsh', 'workbench', 'revision')
        self.assertEqual(check['revision'], result['revision'])
        self.assertIn('待核验', result['answer'])
        self.assertNotRegex(str(result), '旧胶垫|纹面胶垫|hs-')

    async def test_M081_lost_alias_owner_cannot_reactivate_identical_earlier_alias(self):
        earlier = self.add('纹面胶垫', 3, aliases=['防滑层'])
        latest = self.add('纹面胶垫', 4, aliases=['防滑层'])
        self.outcomes[latest.source] = 'invalidated'
        await self.assert_alias_pending()
        self.outcomes.clear()
        # A fresh host must remember the hold and must not rebind the name.
        await self.assert_alias_pending()
        canonical = await self.host().read_decision(self.name)
        self.assertEqual(canonical['answer'], '纹面胶垫')
        self.assertCountEqual(canonical['injected'], [self.first.source, earlier.source])
        registered = self.add('纹面胶垫', 5, aliases=['防滑层'], action='change')
        restored = await self.host().read_decision(self.alias)
        self.assertEqual(restored['answer'], '纹面胶垫')
        self.assertIn(registered.source, restored['injected'])
        self.assertNotIn(latest.source, restored['injected'])

    async def assert_removed_alias_stays_removed(self, action):
        self.add('纹面胶垫', 3, aliases=['防滑层'])
        latest = self.add('纹面胶垫', 4, action=action)
        await self.assert_alias_pending()
        self.outcomes[latest.source] = 'missing_document'
        await self.host().read_decision(self.name)
        self.assertIn(latest, [call.args[0] for call in self.sources.resolve.await_args_list])
        self.outcomes.clear()
        await self.assert_alias_pending()

    async def test_M081_changed_alias_does_not_return_when_new_document_disappears(self):
        await self.assert_removed_alias_stays_removed('change')

    async def test_M017_M081_corrected_alias_does_not_return_when_new_document_disappears(self):
        await self.assert_removed_alias_stays_removed('correct')

    async def test_M093_transient_failures_remain_visible_and_never_place_a_hold(self):
        second = self.add('纹面胶垫', 3)
        for lost, kept, reason in ((self.first, second, 'timeout'), (second, self.first, 'unavailable')):
            with self.subTest(reason=reason):
                self.outcomes.clear()
                self.outcomes[lost.source] = reason
                await self.assert_survivor(self.name, kept, reason)
        self.outcomes.clear()
        result = await self.host().read_decision(self.name)
        self.assertCountEqual(result['injected'], [self.first.source, second.source])

    async def test_M081_M093_permanent_and_transient_failure_keep_the_remaining_original(self):
        second = self.add('纹面胶垫', 3)
        third = self.add('纹面胶垫', 4)
        self.outcomes.update({self.first.source: 'invalidated', second.source: 'timeout'})
        await self.assert_survivor(self.name, third, 'invalidated', 'timeout')

    async def test_M017_M093_partial_read_cannot_resurrect_a_pre_correction_value(self):
        amended = self.add('防滑条', 4, action='correct')
        last = self.add('防滑条', 5)
        self.outcomes.update({amended.source: 'missing_document', last.source: 'timeout'})
        result = await self.host().read_decision(self.name)
        self.assertIn('超时', result['answer'])
        self.assertFalse(result['injected'])
        self.assertNotRegex(str(result), '旧胶垫|纹面胶垫|防滑条|hs-')
        self.assertCountEqual(result['failures'], ['missing_document', 'timeout'])
        self.assertEqual({call.args[0] for call in self.sources.resolve.await_args_list}, {amended, last})

    async def test_M081_last_survivor_is_rechecked_before_handoff(self):
        second = self.add('纹面胶垫', 3)
        self.outcomes[self.first.source] = 'invalidated'
        host = self.host()
        result = await host.request('dsh', 'workbench', 'context', self.name)
        self.assertEqual(result['answer'], '纹面胶垫')
        self.outcomes[second.source] = 'missing_document'
        with self.assertRaises(RuntimeError):
            await host.request('dsh', 'workbench', 'revision')

    async def test_M089_M091_receipt_becoming_visible_after_clock_rollback_stops_handoff(self):
        self.add('纹面胶垫', 3)
        self.now = 200
        self.ledger.clock = lambda: self.now
        later = self.add('防滑条', 4, action='change')
        # The clock has moved back across a receipt, but both effective times
        # are still in the past. No ledger writer runs during this handoff.
        self.now = 100
        self.outcomes[self.first.source] = 'missing_document'
        host = self.host()
        result = await host.request('dsh', 'workbench', 'context', self.name)
        self.assertEqual(result['answer'], '纹面胶垫')
        self.assertNotIn(later, [call.args[0] for call in self.sources.resolve.await_args_list])
        self.now = 200
        self.assertEqual(self.ledger.resolve(self.claim)['value'], '防滑条')
        with self.assertRaises(RuntimeError):
            await host.request('dsh', 'workbench', 'revision')
        result = await self.host().read_decision(self.name)
        self.assertEqual((result['answer'], result['injected']), ('防滑条', [later.source]))
