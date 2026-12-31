"""Conflict detection must not depend on which references reach the reader."""
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.answers import timeline
from memory_guard.delivery import deliver
from memory_guard.hindsight import SourceSpec
from memory_guard.reader import read, read_verified
from memory_guard.retrieval import Hit, RecallGate


class SourceConflictTests(unittest.IsolatedAsyncioTestCase):
    query = '配色采用什么方案？只答方案名。'
    claim = Claim('配色', 'decision')

    def setUp(self):
        self.now = 100
        self.home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('codex', 'sample')
        self.resolver = SimpleNamespace(scope=self.scope, bank='sample')

    def add_pair(self, reverse=False, *, earlier=None, until=None):
        self.db = Ledger(self.home, self.scope, create=True, clock=lambda: self.now)
        if earlier:
            self.db.record(self.claim, value=earlier, source='older', kind='decision', event_id='earlier', effective=10)
        pair = [SourceSpec(self.scope, self.resolver.bank, self.claim, value, name, '1', str(uuid4()),
                           kind='decision') for name, value in [('first', '白底'), ('second', '黑底')]]
        for spec in pair[::-1] if reverse else pair:
            self.db.record(self.claim, source=spec.source, event_id=spec.document_id, kind=spec.kind,
                           value=spec.value, effective=40, until=until if spec == pair[1] else None)
        return pair

    async def check(self, *specs, failed=None):
        self.resolver.resolve = AsyncMock(side_effect=lambda spec: dict(
            status=failed if failed and spec.document_id == 'second' else 'verified'))
        return await read_verified(self.db, self.resolver, specs, self.query)

    def assert_conflict(self, snapshot):
        self.assertIn('证据冲突', snapshot['context'])
        self.assertNotRegex(snapshot['context'], '白底|黑底|hs-')
        self.assertEqual(snapshot['injected'], [])
        text = deliver(snapshot['context'], self.query, '白底').text
        self.assertIn('待核验', text)
        self.assertNotRegex(text, '白底|黑底')

    async def test_M092_M093_partial_verification_cannot_break_a_tie(self):
        for reverse in (False, True):
            self.scope = Scope('codex', str(reverse))
            self.resolver.scope = self.scope
            a, b = self.add_pair(reverse)
            self.assertEqual(self.db.resolve(self.claim)['status'], 'conflict')
            for subset in ([], [a], [b], [a, b], [b, a]):
                result = await self.check(*subset)
                self.assert_conflict(result)
                self.assertCountEqual(result['retrieved'], [spec.source for spec in subset])
            for failure in ('timeout', 'unavailable'):
                partial = await self.check(a, b, failed=failure)
                self.assert_conflict(partial)
                self.assertEqual(partial['retrieved'], [a.source])
                self.assertEqual(partial['source_failures'], {b.source: failure})
                if failure == 'timeout':
                    self.assertIn('超时', partial['context'])
            self.assert_conflict(read(self.db, self.query))
            self.assert_conflict(timeline(self.db, [(self.claim, None, None)]))

    async def test_M092_M082_mixed_local_and_remote_conflict_does_not_mask_other_facts(self):
        a, b = self.add_pair()
        self.db.record(self.claim, source='local', event_id='local', kind='decision', value=a.value, effective=40)
        self.db.record(Claim('配色', '线宽'), source='size', event_id='size', kind='world', value='两点')
        gate = RecallGate(self.db, self.resolver, [a, b])
        result = await gate.project([Hit(a.fact_id, 'world')], '配色')
        self.assertEqual(result['injected'], ['size'])
        self.assertIn('两点', result['context'])
        self.assertIn('证据冲突', result['context'])
        self.assertNotRegex(result['context'], '白底|黑底|hs-')

    async def test_M081_M082_M092_permanent_hold_or_removed_source_resolves_tie(self):
        for reverse in (False, True):
            for reason in ('missing_document', 'invalidated', 'remove_source'):
                self.scope = Scope('codex', str(reverse) + reason)
                self.resolver.scope = self.scope
                a, b = self.add_pair(reverse, earlier='黑底')
                if reason == 'remove_source':
                    self.db.record(self.claim, source=b.source, event_id='retire', kind='user', action='remove_source')
                snapshot = await self.check(a, b, failed=reason)
                for result in (snapshot, await self.check(a)):
                    self.assertEqual(result['injected'], [a.source])
                    self.assertNotIn('黑底', result['context'])
                    self.assertEqual(deliver(result['context'], self.query).text, '白底')

    async def test_M091_M092_expiry_and_explicit_revision_are_still_authoritative(self):
        a, b = self.add_pair(until=120)
        self.assert_conflict(await self.check(a))
        self.now = 120
        after = await self.check(a)
        self.assertEqual(after['injected'], [a.source])
        self.db.record(self.claim, source='new', event_id='updated', kind='decision', value='米色',
                       action='correct', effective=40, expected=self.db.revision)
        corrected = await self.check(a, b)
        self.assertEqual(corrected['injected'], ['new'])
        self.assertNotIn('白底', corrected['context'])
