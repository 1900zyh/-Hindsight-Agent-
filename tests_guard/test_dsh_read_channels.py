"""M017/M020. Real local reader pairs with synthetic ledgers and no engine calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from threading import Barrier, Event
from unittest.mock import patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.dsh_reads import DshHostReads
from memory_guard.dsh_read_channels import DshReadChannels
from memory_guard.host_reader import VerifiedHostReader


class DshReadChannelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='guard-read-channels-')))
        self.ledger = Ledger(self.home / 'ledger', Scope('dsh', 'shared-project'), create=True)
        self.claim = Claim('driver', 'version')
        self.ledger.record(self.claim, source='source6', event_id='first', kind='user', value='6')
        self.sources = SimpleNamespace(scope=self.ledger.scope, bank='bank', engine=object(), request=object())
        self.allowed = {1: True, 2: True}
        self.created = []
        self.pool = DshReadChannels(self.create_reads)
        self.pool.open_channel(1); self.pool.open_channel(2)
        self.scope = dict(client='dsh', project=self.ledger.scope.project, home=str(self.home), branch='', zone='')
        self.query = 'driver 当前版本号是多少？只答版本号。'
        self.addCleanup(self.pool.close)

    def create_reads(self, channel):
        reads = DshHostReads(self.ledger, self.sources, home=self.home,
            reader_factory=lambda: VerifiedHostReader(self.ledger, self.sources, []),
            is_authorized=lambda: self.allowed[channel])
        self.created.append((channel, reads))
        return reads

    async def read(self, channel=1, pair='pair-a', operation='context', *, scope=None, recheck=lambda: True):
        return await self.pool.request(channel, pair, scope or self.scope, operation,
            self.query if operation == 'context' else '', recheck=recheck)

    def check(self, channel, pair, result, **change):
        return self.pool.check_delivery(channel, pair, self.scope, result, recheck=change.get('recheck', lambda: True))

    async def test_M017_M020_two_same_project_sessions_have_distinct_real_readers_and_pairs(self):
        self.pool.register_pair(1, 'same-token'); self.pool.register_pair(2, 'same-token')
        a, b = await asyncio.gather(self.read(1, 'same-token'), self.read(2, 'same-token'))
        self.assertIsNot(self.created[0][1], self.created[1][1])
        self.assertEqual((a['answer'], b['answer']), ('6', '6'))
        self.assertTrue(self.check(1, 'same-token', a)); self.assertTrue(self.check(2, 'same-token', b))
        ca, cb = await asyncio.gather(self.read(1, 'same-token', 'revision'), self.read(2, 'same-token', 'revision'))
        self.assertEqual((ca['revision'], cb['revision']), (a['revision'], b['revision']))

    async def test_M017_M020_shared_correction_invalidates_both_old_pairs_and_new_pairs_read_new_value(self):
        for channel in (1, 2): self.pool.register_pair(channel, 'old')
        a, b = await asyncio.gather(self.read(1, 'old'), self.read(2, 'old'))
        self.ledger.record(self.claim, source='fix7', event_id='fix', kind='user', value='7', action='correct', expected=1)
        for channel, prior in ((1, a), (2, b)):
            with self.assertRaises(PermissionError): self.check(channel, 'old', prior)
            self.assertFalse(self.pool.allowed(channel, 'old'))
            self.pool.register_pair(channel, 'new')
        a, b = await asyncio.gather(self.read(1, 'new'), self.read(2, 'new'))
        self.assertEqual((a['answer'], b['answer']), ('7', '7'))

    async def test_M020_early_discard_before_registration_cannot_be_rebuilt_by_late_context(self):
        self.assertFalse(self.pool.discard_pair(1, 'late'))
        with self.assertRaises(PermissionError): self.pool.register_pair(1, 'late')
        with self.assertRaises(PermissionError): await self.read(1, 'late')
        self.assertEqual(self.created, [])
        self.pool.register_pair(1, 'fresh'); self.assertEqual((await self.read(1, 'fresh'))['answer'], '6')

    async def test_M020_early_discard_before_channel_open_survives_later_open(self):
        self.assertFalse(self.pool.discard_pair(3, 'late'))
        self.assertTrue(self.pool.open_channel(3))
        with self.assertRaises(PermissionError): self.pool.register_pair(3, 'late')
        self.assertFalse(self.pool.allowed(3, 'late'))

    async def test_M020_unknown_pair_or_channel_cannot_invoke_factory(self):
        with self.assertRaises(PermissionError): await self.read(1, 'unknown')
        with self.assertRaises(PermissionError): self.pool.register_pair(9, 'unknown')
        self.assertEqual(self.created, [])

    async def test_M020_late_old_pair_cleanup_cannot_discard_a_new_pair(self):
        self.pool.register_pair(1, 'old'); old = await self.read(1, 'old')
        self.assertTrue(self.pool.discard_pair(1, 'old'))
        self.pool.register_pair(1, 'new'); new = await self.read(1, 'new')
        self.assertFalse(self.pool.discard_pair(1, 'old'))
        self.assertFalse(self.pool.discard_delivery(1, 'old', old))
        self.assertTrue(self.pool.allowed(1, 'new')); self.assertTrue(self.check(1, 'new', new))
        self.assertEqual((await self.read(1, 'new', 'revision'))['revision'], new['revision'])

    async def test_M020_response_from_one_channel_cannot_confirm_or_clear_its_sibling(self):
        self.pool.register_pair(1, 'same'); self.pool.register_pair(2, 'same')
        a, b = await asyncio.gather(self.read(1, 'same'), self.read(2, 'same'))
        with self.assertRaises(PermissionError): self.check(2, 'same', a)
        self.assertTrue(self.pool.allowed(2, 'same')); self.assertTrue(self.check(2, 'same', b))
        self.assertFalse(self.pool.discard_delivery(2, 'same', a))
        self.assertTrue(self.pool.allowed(1, 'same'))

    async def test_M020_discard_while_context_waits_does_not_affect_sibling_or_new_pair(self):
        self.pool.register_pair(1, 'old'); self.pool.register_pair(2, 'sibling')
        entered, release = asyncio.Event(), asyncio.Event(); original = VerifiedHostReader.request
        calls = 0
        async def held(reader, *args, **kwargs):
            nonlocal calls
            result = await original(reader, *args, **kwargs); calls += 1
            if calls == 1: entered.set(); await release.wait()
            return result
        with patch.object(VerifiedHostReader, 'request', held):
            work = asyncio.create_task(self.read(1, 'old')); await entered.wait()
            self.pool.discard_pair(1, 'old'); self.pool.register_pair(1, 'new')
            sibling = await self.read(2, 'sibling'); fresh = await self.read(1, 'new')
            release.set()
            with self.assertRaises(PermissionError): await work
        self.assertTrue(self.check(1, 'new', fresh)); self.assertTrue(self.check(2, 'sibling', sibling))

    async def test_M020_task_cancellation_discards_own_pair_only(self):
        self.pool.register_pair(1, 'cancelled'); self.pool.register_pair(2, 'sibling')
        entered = asyncio.Event(); original = VerifiedHostReader.request
        async def held(reader, *args, **kwargs):
            result = await original(reader, *args, **kwargs); entered.set(); await asyncio.Event().wait(); return result
        with patch.object(VerifiedHostReader, 'request', held):
            work = asyncio.create_task(self.read(1, 'cancelled')); await entered.wait(); work.cancel()
            with self.assertRaises(asyncio.CancelledError): await work
        self.assertFalse(self.pool.allowed(1, 'cancelled')); self.assertTrue(self.pool.allowed(2, 'sibling'))
        self.assertEqual((await self.read(2, 'sibling'))['answer'], '6')
        self.pool.register_pair(1, 'fresh'); self.assertEqual((await self.read(1, 'fresh'))['answer'], '6')

    async def test_M020_channel_close_revokes_only_its_current_pair_and_number_cannot_reopen(self):
        self.pool.register_pair(1, 'a'); self.pool.register_pair(2, 'b')
        self.assertTrue(self.pool.close_channel(1)); self.assertFalse(self.pool.close_channel(1))
        with self.assertRaises(PermissionError): self.pool.open_channel(1)
        with self.assertRaises(PermissionError): await self.read(1, 'a')
        self.assertEqual((await self.read(2, 'b'))['answer'], '6')
        self.pool.open_channel(3)

    async def test_M020_duplicate_registration_is_idempotent_and_different_pair_cannot_replace_active_pair(self):
        self.pool.register_pair(1, 'a'); a = await self.read(1, 'a')
        self.assertFalse(self.pool.register_pair(1, 'a'))
        with self.assertRaises(RuntimeError): self.pool.register_pair(1, 'b')
        self.assertEqual(len(self.created), 1); self.assertTrue(self.check(1, 'a', a))

    async def test_M020_second_context_rejects_without_poisoning_existing_pair(self):
        self.pool.register_pair(1, 'a'); a = await self.read(1, 'a')
        with self.assertRaises(PermissionError): await self.read(1, 'a')
        self.assertTrue(self.pool.allowed(1, 'a')); self.assertTrue(self.check(1, 'a', a))
        await self.read(1, 'a', 'revision')

    async def test_M020_revision_requires_matching_context_and_cannot_be_consumed_twice(self):
        self.pool.register_pair(1, 'a')
        with self.assertRaises(PermissionError): await self.read(1, 'a', 'revision')
        await self.read(1, 'a'); await self.read(1, 'a', 'revision')
        with self.assertRaises(PermissionError): await self.read(1, 'a', 'revision')

    async def test_M020_synchronous_recheck_discard_prevents_reader_query_and_preserves_sibling(self):
        self.pool.register_pair(1, 'a'); self.pool.register_pair(2, 'b')
        def revoke(): self.pool.discard_pair(1, 'a'); return True
        with self.assertRaises(PermissionError): await self.read(1, 'a', recheck=revoke)
        self.assertTrue(self.pool.allowed(2, 'b')); self.assertEqual((await self.read(2, 'b'))['answer'], '6')

    async def test_M020_record_authorization_is_separate_from_sibling_read_permission(self):
        self.pool.register_pair(1, 'a'); self.pool.register_pair(2, 'b'); self.allowed[1] = False
        with self.assertRaises(PermissionError): await self.read(1, 'a')
        self.assertFalse(self.pool.allowed(1, 'a')); self.assertEqual((await self.read(2, 'b'))['answer'], '6')

    async def test_M020_factory_cannot_reuse_a_reader_across_channels(self):
        shared = self.create_reads(1); other = DshReadChannels(lambda channel: shared); self.addCleanup(other.close)
        other.open_channel(1); other.open_channel(2); other.register_pair(1, 'a')
        with self.assertRaises(ValueError): other.register_pair(2, 'b')
        self.assertFalse(shared._closed)

    async def test_M020_factory_discard_during_registration_cannot_publish_a_reader(self):
        made = []
        def factory(channel):
            reads = self.create_reads(channel); made.append(reads); other.discard_pair(channel, 'a'); return reads
        other = DshReadChannels(factory); self.addCleanup(other.close); other.open_channel(1)
        with self.assertRaises(PermissionError): other.register_pair(1, 'a')
        self.assertTrue(made[0]._closed); self.assertFalse(other.allowed(1, 'a'))

    async def test_M020_asynchronous_factory_and_invalid_tokens_are_rejected(self):
        async def factory(channel): return self.create_reads(channel)
        other = DshReadChannels(factory); self.addCleanup(other.close); other.open_channel(1)
        with self.assertRaises(TypeError): other.register_pair(1, 'a')
        for channel in (True, 0, -1, '1', 9007199254740992):
            with self.assertRaises(ValueError): self.pool.open_channel(channel)
        for token in ('', ' ', 'a' * 257, 1, 'bad\n'):
            with self.assertRaises(ValueError): self.pool.register_pair(1, token)

    async def test_M020_final_delivery_revocation_discards_pair_and_new_pair_recovers(self):
        self.pool.register_pair(1, 'a'); a = await self.read(1, 'a'); self.allowed[1] = False
        with self.assertRaises(PermissionError): self.check(1, 'a', a)
        self.allowed[1] = True; self.pool.register_pair(1, 'b'); self.assertEqual((await self.read(1, 'b'))['answer'], '6')

    async def test_M020_global_close_revokes_every_channel_and_cannot_allocate_more(self):
        self.pool.register_pair(1, 'a'); self.pool.register_pair(2, 'b'); self.pool.close(); self.pool.close()
        self.assertFalse(self.pool.allowed(1, 'a')); self.assertFalse(self.pool.allowed(2, 'b'))
        with self.assertRaises(PermissionError): self.pool.open_channel(3)
        with self.assertRaises(PermissionError): self.pool.register_pair(1, 'new')

    async def test_M017_M020_different_project_channel_cannot_borrow_scope_or_source(self):
        other = Ledger(self.home / 'other', Scope('dsh', 'second-project'), create=True)
        other.record(self.claim, source='second-source', event_id='second-event', kind='user', value='9')
        sources = SimpleNamespace(scope=other.scope, bank='second-bank', engine=object(), request=object())
        def factory(channel):
            if channel == 1: return self.create_reads(channel)
            return DshHostReads(other, sources, home=self.home,
                reader_factory=lambda: VerifiedHostReader(other, sources, []), is_authorized=lambda: True)
        pool = DshReadChannels(factory); self.addCleanup(pool.close)
        pool.open_channel(1); pool.open_channel(2); pool.register_pair(1, 'a'); pool.register_pair(2, 'b')
        a = await pool.request(1, 'a', self.scope, 'context', self.query, recheck=lambda: True)
        foreign_scope = dict(self.scope, project=other.scope.project)
        b = await pool.request(2, 'b', foreign_scope, 'context', self.query, recheck=lambda: True)
        self.assertEqual((a['answer'], b['answer']), ('6', '9'))
        self.assertNotEqual(a['context'], b['context'])
        with self.assertRaises(PermissionError):
            pool.check_delivery(2, 'b', self.scope, b, recheck=lambda: True)
        self.assertTrue(pool.allowed(1, 'a'))
        self.assertTrue(pool.check_delivery(1, 'a', self.scope, a, recheck=lambda: True))

    async def test_M020_same_pair_busy_rejection_preserves_inflight_owner(self):
        self.pool.register_pair(1, 'a'); entered, release = asyncio.Event(), asyncio.Event()
        original = VerifiedHostReader.request
        async def held(reader, *args, **kwargs):
            result = await original(reader, *args, **kwargs); entered.set(); await release.wait(); return result
        with patch.object(VerifiedHostReader, 'request', held):
            first = asyncio.create_task(self.read(1, 'a')); await asyncio.wait_for(entered.wait(), 5)
            try:
                with self.assertRaises(RuntimeError): await self.read(1, 'a')
                self.assertFalse(first.done()); self.assertTrue(self.pool.allowed(1, 'a'))
            finally: release.set()
            current = await first
        self.assertTrue(self.check(1, 'a', current))

    async def test_M020_cancelled_or_unsent_old_result_cannot_discard_later_revision(self):
        self.pool.register_pair(1, 'a'); context = await self.read(1, 'a')
        revision = await self.read(1, 'a', 'revision')
        self.assertFalse(self.pool.discard_delivery(1, 'a', context))
        self.assertTrue(self.pool.allowed(1, 'a'))
        self.assertTrue(self.check(1, 'a', revision))
        self.assertTrue(self.pool.discard_delivery(1, 'a', revision))
        self.assertFalse(self.pool.allowed(1, 'a'))

    async def test_M020_close_before_channel_open_is_permanent_for_that_number_only(self):
        self.assertFalse(self.pool.close_channel(3))
        with self.assertRaises(PermissionError): self.pool.open_channel(3)
        self.assertTrue(self.pool.open_channel(4))
        self.assertTrue(self.pool.open_channel(5))

    async def test_M020_parent_recheck_must_be_strict_synchronous_and_false_is_latched(self):
        self.pool.register_pair(1, 'a')
        async def asynchronous(): return True
        with self.assertRaises(PermissionError): await self.read(1, 'a', recheck=asynchronous)
        self.assertFalse(self.pool.allowed(1, 'a'))
        self.pool.register_pair(1, 'b')
        calls = 0
        def permission():
            nonlocal calls
            calls += 1
            return calls != 2
        with self.assertRaises(PermissionError): await self.read(1, 'b', recheck=permission)
        self.assertFalse(self.pool.allowed(1, 'b'))

    async def test_M020_pair_discard_during_final_reader_review_cannot_confirm_late_result(self):
        self.pool.register_pair(1, 'a'); context = await self.read(1, 'a')
        original = DshHostReads.check_delivery
        def changed(reader, *args, **kwargs):
            checked = original(reader, *args, **kwargs)
            self.pool.discard_pair(1, 'a')
            return checked
        with patch.object(DshHostReads, 'check_delivery', changed), self.assertRaises(PermissionError):
            self.check(1, 'a', context)
        self.assertFalse(self.pool.allowed(1, 'a'))
        self.pool.register_pair(1, 'b'); self.assertEqual((await self.read(1, 'b'))['answer'], '6')

    async def test_M020_worker_delivery_thread_and_channel_close_serialize_without_deadlock(self):
        self.pool.register_pair(1, 'a'); context = await self.read(1, 'a')
        entered, release, close_started = Event(), Event(), Event()
        original = DshHostReads.check_delivery
        def paused(reader, *args, **kwargs):
            entered.set()
            if not release.wait(5): raise TimeoutError('synthetic release missing')
            return original(reader, *args, **kwargs)
        def close(): close_started.set(); return self.pool.close_channel(1)
        with ThreadPoolExecutor(max_workers=2) as executor, patch.object(DshHostReads, 'check_delivery', paused):
            sending = executor.submit(self.check, 1, 'a', context)
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            closing = executor.submit(close)
            self.assertTrue(await asyncio.to_thread(close_started.wait, 5))
            self.assertFalse(closing.done())
            release.set()
            self.assertTrue(await asyncio.wrap_future(sending))
            self.assertTrue(await asyncio.wrap_future(closing))
        self.assertFalse(self.pool.allowed(1, 'a'))
        self.pool.register_pair(2, 'b'); self.assertEqual((await self.read(2, 'b'))['answer'], '6')

    async def test_M020_worker_delivery_thread_sees_immediate_parent_revocation_before_registry_close(self):
        self.pool.register_pair(1, 'a'); context = await self.read(1, 'a')
        entered, release, allowed = Event(), Event(), Event(); allowed.set()
        original = DshHostReads.check_delivery
        def paused(reader, *args, **kwargs):
            entered.set()
            if not release.wait(5): raise TimeoutError('synthetic release missing')
            return original(reader, *args, **kwargs)
        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(DshHostReads, 'check_delivery', paused):
            sending = executor.submit(self.check, 1, 'a', context, recheck=allowed.is_set)
            self.assertTrue(await asyncio.to_thread(entered.wait, 5))
            allowed.clear(); release.set()
            with self.assertRaises(PermissionError): await asyncio.wrap_future(sending)
        self.assertFalse(self.pool.allowed(1, 'a'))

    async def test_M020_concurrent_registration_and_early_discard_never_reactivate_a_retired_pair(self):
        rendezvous = Barrier(2)
        def register():
            rendezvous.wait(5)
            try: return self.pool.register_pair(1, 'racing')
            except PermissionError: return False
        def discard(): rendezvous.wait(5); return self.pool.discard_pair(1, 'racing')
        with ThreadPoolExecutor(max_workers=2) as executor:
            a, b = executor.submit(register), executor.submit(discard)
            await asyncio.gather(asyncio.wrap_future(a), asyncio.wrap_future(b))
        self.assertFalse(self.pool.allowed(1, 'racing'))
        with self.assertRaises(PermissionError): self.pool.register_pair(1, 'racing')
        self.pool.register_pair(1, 'fresh'); self.assertEqual((await self.read(1, 'fresh'))['answer'], '6')


if __name__ == '__main__':
    unittest.main(verbosity=2)
