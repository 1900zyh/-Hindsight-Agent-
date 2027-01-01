"""Synthetic host revalidation at each GuardedRetain suspension boundary."""
import asyncio
from dataclasses import replace
import gc
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
import warnings

from memory_guard import Ledger, Scope
from memory_guard.guarded_retain import GuardedRetain
from memory_guard.hindsight import HindsightSources
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn


class RetainHostRecheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory(prefix='retain-host-recheck-'))
        self.scope = Scope('dsh', 'synthetic-host-recheck')
        self.ledger = Ledger(home, self.scope, create=True)
        self.engine = SimpleNamespace(get_document=AsyncMock(return_value=None),
                                      retain_batch_async=AsyncMock())
        self.request = object()
        sources = HindsightSources(self.engine, self.request, self.scope, 'synthetic-bank')
        self.gate = GuardedRetain(self.ledger, sources, bank_id='synthetic-bank')
        self.enterContext(PrivacyStore(self.gate.path, self.scope.client))
        self.enterContext(patch('memory_guard.guarded_retain.trace_mode', return_value='metadata'))
        self.turn = HostTurn('dsh', 'dsh', self.scope.project, 'synthetic-turn', 'user',
                             'Synthetic text PRIVATE_CONTENT', sensitive=('PRIVATE_CONTENT',))
        self.document = {}
        self.current = True
        self.recheck = Mock(side_effect=lambda: self.current)

    def install_document_store(self):
        async def lookup(*_args, **_kwargs):
            return dict(self.document) if self.document else None

        async def submit(bank, documents, **kwargs):
            self.assertEqual(bank, 'synthetic-bank')
            self.assertEqual(kwargs, {'request_context': self.request})
            document, = documents
            self.document.update(id=document['document_id'], bank_id=bank,
                                 original_text=document['content'],
                                 document_metadata=document['metadata'])

        self.engine.get_document.side_effect = lookup
        self.engine.retain_batch_async.side_effect = submit
        return lookup, submit

    def assert_host_changed(self, receipt, status):
        self.assertEqual(receipt['status'], status)
        self.assertEqual(receipt['reason'], 'host_changed')
        self.assertNotIn('PRIVATE_CONTENT', str(receipt))
        self.assertNotIn('PRIVATE_EXCEPTION', str(receipt))

    async def revoke_while_paused(self, stage):
        lookup, submit = self.install_document_store()
        entered, resume = asyncio.Event(), asyncio.Event()
        lookups = 0

        async def paused_lookup(*args, **kwargs):
            nonlocal lookups
            lookups += 1
            result = await lookup(*args, **kwargs)
            if (stage == 'initial' and lookups == 1) or (stage == 'readback' and lookups == 2):
                entered.set()
                await resume.wait()
            return result

        async def paused_submit(*args, **kwargs):
            await submit(*args, **kwargs)
            if stage == 'retain':
                entered.set()
                await resume.wait()

        self.engine.get_document.side_effect = paused_lookup
        self.engine.retain_batch_async.side_effect = paused_submit
        task = asyncio.create_task(self.gate.retain(self.turn, recheck=self.recheck))
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            self.current = False
            resume.set()
            return await asyncio.wait_for(task, timeout=2)
        finally:
            resume.set()
            if not task.done():
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_host_revoked_during_initial_lookup_prevents_retain(self):
        result = await self.revoke_while_paused('initial')
        self.assert_host_changed(result, 'blocked')
        self.engine.get_document.assert_awaited_once()
        self.engine.retain_batch_async.assert_not_awaited()
        self.assertEqual(self.document, {})

    async def test_host_revoked_during_retain_preserves_saved_state_and_requires_review(self):
        result = await self.revoke_while_paused('retain')
        self.assert_host_changed(result, 'review')
        self.assertTrue(self.document)
        self.assertEqual(self.document['original_text'], 'Synthetic text [redacted]')
        self.engine.retain_batch_async.assert_awaited_once()
        self.engine.get_document.assert_awaited_once()

    async def test_host_revoked_during_readback_requires_review(self):
        result = await self.revoke_while_paused('readback')
        self.assert_host_changed(result, 'review')
        self.assertTrue(self.document)
        self.engine.retain_batch_async.assert_awaited_once()
        self.assertEqual(self.engine.get_document.await_count, 2)

    async def test_false_initial_recheck_prevents_all_engine_calls(self):
        self.current = False
        result = await self.gate.retain(self.turn, recheck=self.recheck)
        self.assertEqual(result, {'status': 'blocked', 'reason': 'host_changed'})
        self.recheck.assert_called_once_with()
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_only_literal_true_permits_dispatch(self):
        for verdict in (None, 1, 'true', [], {}, object()):
            with self.subTest(verdict_type=type(verdict).__name__):
                result = await self.gate.retain(self.turn, recheck=lambda: verdict)
                self.assertEqual(result, {'status': 'blocked', 'reason': 'host_changed'})
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_recheck_exception_is_private_and_prevents_dispatch(self):
        callback = Mock(side_effect=RuntimeError('PRIVATE_EXCEPTION PRIVATE_CONTENT'))
        result = await self.gate.retain(self.turn, recheck=callback)
        self.assertEqual(result, {'status': 'blocked', 'reason': 'host_changed'})
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_late_callback_exception_requires_private_review(self):
        _lookup, submit = self.install_document_store()

        async def submit_then_invalidate(*args, **kwargs):
            await submit(*args, **kwargs)
            self.recheck.side_effect = RuntimeError('PRIVATE_EXCEPTION PRIVATE_CONTENT')

        self.engine.retain_batch_async.side_effect = submit_then_invalidate
        result = await self.gate.retain(self.turn, recheck=self.recheck)
        self.assert_host_changed(result, 'review')
        self.assertTrue(self.document)
        self.engine.get_document.assert_awaited_once()
        self.engine.retain_batch_async.assert_awaited_once()

    async def test_failed_engine_await_also_rechecks_host_without_exposing_exception(self):
        for stage in ('initial', 'retain', 'readback'):
            with self.subTest(stage=stage):
                self.current = True
                self.document.clear()
                self.engine.get_document.reset_mock()
                self.engine.retain_batch_async.reset_mock()
                lookup, submit = self.install_document_store()
                count = 0

                async def failed_lookup(*args, **kwargs):
                    nonlocal count
                    count += 1
                    if (stage == 'initial' and count == 1) or (stage == 'readback' and count == 2):
                        self.current = False
                        raise OSError('PRIVATE_EXCEPTION')
                    return await lookup(*args, **kwargs)

                async def failed_submit(*args, **kwargs):
                    await submit(*args, **kwargs)
                    if stage == 'retain':
                        self.current = False
                        raise OSError('PRIVATE_EXCEPTION')

                self.engine.get_document.side_effect = failed_lookup
                self.engine.retain_batch_async.side_effect = failed_submit
                result = await self.gate.retain(self.turn, recheck=self.recheck)
                self.assert_host_changed(result, 'blocked' if stage == 'initial' else 'review')
                self.assertEqual(bool(self.document), stage != 'initial')

    async def test_invalid_callback_is_rejected_before_engine_access(self):
        with self.assertRaises(TypeError):
            await self.gate.retain(self.turn, recheck=True)
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_async_callback_is_rejected_without_unawaited_coroutine_warning(self):
        calls = []

        async def callback():
            calls.append('executed')
            return True

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', RuntimeWarning)
            result = await self.gate.retain(self.turn, recheck=callback)
            gc.collect()
        self.assertEqual(result, {'status': 'blocked', 'reason': 'host_changed'})
        self.assertEqual(calls, [])
        self.assertEqual([str(item.message) for item in caught
                          if issubclass(item.category, RuntimeWarning)], [])
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_unchanged_host_retains_then_returns_duplicate(self):
        self.install_document_store()
        first = await self.gate.retain(self.turn, recheck=self.recheck)
        self.assertEqual(first['status'], 'retained')
        second = await self.gate.retain(self.turn, recheck=self.recheck)
        self.assertEqual(second['status'], 'duplicate')
        self.assertEqual(first['document_id'], second['document_id'])
        self.assertNotIn('PRIVATE_CONTENT', str((first, second, self.document)))
        self.engine.retain_batch_async.assert_awaited_once()
        self.assertEqual(self.engine.get_document.await_count, 3)
        self.assertGreaterEqual(self.recheck.call_count, 6)
        for call in self.recheck.call_args_list:
            self.assertEqual(call.args, ())
            self.assertEqual(call.kwargs, {})

    async def test_default_callback_preserves_host_attested_api(self):
        self.install_document_store()
        first = await self.gate.retain(self.turn)
        second = await self.gate.retain(self.turn, recheck=None)
        self.assertEqual((first['status'], second['status']), ('retained', 'duplicate'))
        self.engine.retain_batch_async.assert_awaited_once()

    async def test_callback_cancelled_error_propagates(self):
        callback = Mock(side_effect=asyncio.CancelledError('PRIVATE_EXCEPTION'))
        with self.assertRaises(asyncio.CancelledError):
            await self.gate.retain(self.turn, recheck=callback)
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_engine_cancelled_error_propagates_at_each_await(self):
        for stage in ('initial', 'retain', 'readback'):
            with self.subTest(stage=stage):
                self.engine.get_document.reset_mock()
                self.engine.retain_batch_async.reset_mock()
                self.document.clear()
                lookup, submit = self.install_document_store()
                lookups = 0

                async def cancelled_lookup(*args, **kwargs):
                    nonlocal lookups
                    lookups += 1
                    if (stage == 'initial' and lookups == 1) or (stage == 'readback' and lookups == 2):
                        raise asyncio.CancelledError('PRIVATE_EXCEPTION')
                    return await lookup(*args, **kwargs)

                async def cancelled_submit(*args, **kwargs):
                    await submit(*args, **kwargs)
                    if stage == 'retain':
                        raise asyncio.CancelledError('PRIVATE_EXCEPTION')

                self.engine.get_document.side_effect = cancelled_lookup
                self.engine.retain_batch_async.side_effect = cancelled_submit
                with self.assertRaises(asyncio.CancelledError):
                    await self.gate.retain(self.turn, recheck=self.recheck)
                self.assertEqual(self.engine.retain_batch_async.await_count, int(stage != 'initial'))
                self.assertEqual(bool(self.document), stage != 'initial')

    async def test_reconcile_absent_never_submits_an_original(self):
        self.install_document_store()
        result = await self.gate.reconcile(self.turn, recheck=self.recheck)
        self.assertEqual(result['status'], 'absent')
        self.assertTrue(result['document_id'].startswith('turn-'))
        self.engine.get_document.assert_awaited_once()
        self.engine.retain_batch_async.assert_not_awaited()
        self.assertEqual(self.document, {})

    async def test_reconcile_matches_prior_commit_and_reports_conflict_without_writing(self):
        self.install_document_store()
        first = await self.gate.retain(self.turn, recheck=self.recheck)
        self.engine.retain_batch_async.reset_mock()
        duplicate = await self.gate.reconcile(self.turn, recheck=self.recheck)
        conflict = await self.gate.reconcile(replace(self.turn, version='changed'), recheck=self.recheck)
        self.assertEqual((duplicate['status'], conflict['status']), ('duplicate', 'conflict'))
        self.assertEqual(duplicate['document_id'], first['document_id'])
        self.engine.retain_batch_async.assert_not_awaited()
        self.assertNotIn('PRIVATE_CONTENT', str((duplicate, conflict, self.document)))

    async def test_reconcile_host_change_while_lookup_is_paused_rejects_readback(self):
        lookup, _ = self.install_document_store()
        entered, resume = asyncio.Event(), asyncio.Event()

        async def paused(*args, **kwargs):
            result = await lookup(*args, **kwargs)
            entered.set()
            await resume.wait()
            return result

        self.engine.get_document.side_effect = paused
        task = asyncio.create_task(self.gate.reconcile(self.turn, recheck=self.recheck))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.current = False
            resume.set()
            result = await asyncio.wait_for(task, 2)
        finally:
            resume.set()
            if not task.done():
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(result, dict(status='blocked', reason='host_changed'))
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_reconcile_lookup_failure_and_cancellation_never_submit(self):
        self.engine.get_document.side_effect = RuntimeError('PRIVATE_EXCEPTION')
        result = await self.gate.reconcile(self.turn, recheck=self.recheck)
        self.assertEqual(result, dict(status='blocked', reason='lookup_unavailable'))
        self.engine.get_document.side_effect = asyncio.CancelledError('PRIVATE_EXCEPTION')
        with self.assertRaises(asyncio.CancelledError):
            await self.gate.reconcile(self.turn, recheck=self.recheck)
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_reconcile_checks_host_and_privacy_before_lookup(self):
        self.assertEqual(await self.gate.reconcile(self.turn, recheck=lambda: False),
                         dict(status='blocked', reason='host_changed'))
        excluded = await self.gate.reconcile(replace(self.turn, record=False), recheck=self.recheck)
        self.assertEqual(excluded, dict(status='excluded'))
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
