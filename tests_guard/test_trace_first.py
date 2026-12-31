"""Offline authorization checks using a temporary ledger and synthetic trace rows."""
from dataclasses import asdict, replace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from memory_guard.hindsight import HindsightSources
from memory_guard.ledger import fingerprint
from memory_guard.trace_first import apply_trace_first, review_trace_first
from tests_guard import test_guarded_delete
from tests_guard.test_trace_cleanup import entry


class TraceFirstTests(unittest.IsolatedAsyncioTestCase):
    # Reuse the simulated source without collecting its test cases again.
    lookup = test_guarded_delete.GuardedDelete.lookup
    history = test_guarded_delete.GuardedDelete.history
    remove = test_guarded_delete.GuardedDelete.remove

    async def asyncSetUp(self):
        await test_guarded_delete.GuardedDelete.asyncSetUp(self)
        identity = ('isolated', 'public', 1, 42, [self.spec.bank_id], 'copy-a', '100')
        self.engine_identity = self.enterContext(patch('memory_guard.trace_first._engine_identity',
                                                       new=AsyncMock(return_value=fingerprint(list(identity)))))
        row = entry(self.spec.line, bank_id=self.spec.bank_id)
        self.keys = [row['id']]

        def read_flag(sql, *args):
            if sql.strip() == 'SHOW transaction_read_only':
                return 'on'
            self.assertIn('SELECT EXISTS', sql)
            return False

        self.reader = MagicMock()
        self.reader.fetchval = AsyncMock(side_effect=read_flag)
        self.reader.fetchrow = AsyncMock(return_value=identity)
        self.reader.fetch = AsyncMock(return_value=[row])
        self.writer = MagicMock()
        self.writer.is_in_transaction.return_value = False
        self.writer.fetchval = AsyncMock(return_value=False)
        self.writer.fetchrow = AsyncMock(return_value=identity)
        self.writer.fetch = AsyncMock(return_value=[row])
        self.writer.execute = AsyncMock()

    async def review(self, *, offline=True):
        return await review_trace_first(*self.args, self.plan, self.reader, self.keys, offline=offline)

    def assert_unchanged(self):
        self.reader.execute.assert_not_called()
        self.writer.transaction.assert_not_called()
        self.writer.execute.assert_not_called()
        self.engine.delete_page_node.assert_not_called()
        self.engine.delete_document.assert_not_called()
        self.engine.delete_operation.assert_not_called()
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertTrue(self.privacy.allowed(self.derived))
        self.assertFalse(self.ledger.excluded_source(self.spec.source))

    async def test_M099_trace_first_review_requires_an_explicit_stopped_copy(self):
        for flag in (False, 1):
            with self.subTest(offline=flag), self.assertRaises(PermissionError):
                await self.review(offline=flag)
        self.reader.fetch.assert_not_called()
        self.engine_identity.assert_not_called()
        self.assert_unchanged()

    async def test_M099_trace_first_requires_approval_of_the_entire_offline_plan(self):
        plan = await self.review()
        page, doc, parent, child = self.plan.signatures
        self.assertEqual(plan.document, replace(self.plan, document_last=True, signatures=(page, parent, child, doc),
                                                trace_receipt=fingerprint(asdict(plan.traces)),
                                                trace_database=plan.traces.database))
        self.assertEqual([row[0] for row in plan.traces.rows], self.keys)
        approved = fingerprint(asdict(plan))
        changed = replace(plan, traces=replace(plan.traces, nonce='different'))
        for candidate, grant, offline in ((plan, None, True), (plan, self.approval, True),
                                           (plan, fingerprint(asdict(plan.document)), True),
                                           (plan, fingerprint(asdict(plan.traces)), True), (changed, approved, True),
                                           (plan, approved, False), (plan, approved, 1)):
            with self.subTest(changed=candidate != plan, grant=grant, offline=offline):
                with self.assertRaises(PermissionError):
                    await apply_trace_first(*self.args, candidate, self.writer, approved=grant, offline=offline)
                self.assert_unchanged()

    async def test_M099_trace_first_rejects_a_reader_on_another_copy(self):
        self.engine_identity.return_value = fingerprint(['copy-b'])
        with self.assertRaises(ValueError):
            await self.review()
        self.assert_unchanged()

    async def test_M099_trace_first_stops_if_memory_link_queue_remains_active(self):
        plan = await self.review()
        recorder = self.engine._llm_recorder
        recorder._writes.drain.assert_awaited_with('memory_ids')
        recorder._writes.in_flight.return_value = True
        with self.assertRaisesRegex(ValueError, 'unable to verify the combined offline review'):
            await self.review()
        receipt = await apply_trace_first(*self.args, plan, self.writer,
                                          approved=fingerprint(asdict(plan)), offline=True)
        self.assertEqual(receipt['status'], 'review')
        self.assert_unchanged()

    async def test_M099_document_part_alone_never_replaces_trace_clearance(self):
        from memory_guard.guarded_delete import apply_delete
        joint = await self.review()
        plan = joint.document
        receipt = await apply_delete(*self.args, plan, approved=fingerprint(asdict(plan)), offline=True)
        self.assertEqual(receipt['status'], 'review')
        self.assert_unchanged()

    async def test_M099_trace_first_changed_document_stops_before_trace_write(self):
        plan = await self.review()
        self.engine.get_document.reset_mock()
        self.engine.get_document.return_value['original_text'] = 'changed since review'
        receipt = await apply_trace_first(*self.args, plan, self.writer,
                                          approved=fingerprint(asdict(plan)), offline=True)
        self.assertEqual(receipt['status'], 'review')
        self.engine.get_document.assert_awaited()
        self.assert_unchanged()

    async def test_M099_trace_first_reopened_source_cannot_reuse_approval(self):
        plan = await self.review()
        reopened = HindsightSources(self.engine, self.sources.request, self.sources.scope, self.sources.bank)
        args = self.ledger, reopened, self.privacy, self.spec, 'live-turn'
        receipt = await apply_trace_first(*args, plan, self.writer, approved=fingerprint(asdict(plan)), offline=True)
        self.assertEqual(receipt['status'], 'review')
        self.assert_unchanged()
