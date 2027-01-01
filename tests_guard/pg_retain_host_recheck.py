"""Host permission changes across real Hindsight 1.4.1 await boundaries.

Run with the API Python and --pg-bin through pg_fixture.run_isolated. Each
test uses a disposable PostgreSQL cluster and real engine lookup/retain calls.
Only language and vector replies are scripted. The host callback and its flags
live in this process. These tests make no cross-process synchronization claim,
perform no erasure, and never imply that cancellation rolls back a commit.
"""
import asyncio
from contextlib import suppress
import unittest
from unittest.mock import patch

from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key
from . import pg_reprocess


class HostRecheck(pg_reprocess.Reprocess):
    evidence = []

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.assertEqual(trace_mode(self.engine), 'metadata')
        self.path = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(self.path, self.client):
            pass
        self.gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
        self.host = dict(authorized=True, cancelled=False)
        self.rechecks = 0
        self.turn = HostTurn(self.client, self.client, self.scope.project, self._testMethodName,
                             'user', 'driver / version = HOST47')
        self.script.lines.append(self.turn.text)
        with PrivacyStore(self.path, self.client, readonly=True) as policy:
            self.document_id = 'turn-' + policy.turn_ref(turn_key(self.turn.project, self.turn.turn_id))

    def host_current(self):
        self.rechecks += 1
        return self.host['authorized'] is True and self.host['cancelled'] is False

    async def document_count(self):
        # Reprocess opens this connection independently with read-only enforced.
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
        return await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank)

    async def committed_document(self):
        row = await self.db.fetchrow('SELECT bank_id,id,original_text FROM documents WHERE bank_id=$1 AND id=$2',
                                     self.bank, self.document_id)
        self.assertIsNotNone(row)
        self.assertEqual((row['bank_id'], row['id'], row['original_text']),
                         (self.bank, self.document_id, self.turn.text))
        self.assertEqual(await self.document_count(), 1)
        return row

    async def finish_task(self, task):
        if not task.done():
            task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    def record(self, *, change, boundary, status, submissions, documents, cancelled=False):
        self.evidence.append(dict(scenario='M020', stage='host-recheck-real-pg',
            engine='Hindsight 1.4.1', client=self.client, providers='scripted', trace_mode='metadata',
            callback_process='same-process', change=change, await_boundary=boundary, status=status,
            rechecks=self.rechecks, submissions=submissions, extraction_calls=len(self.script.calls),
            readonly_sql_documents=documents, cancelled_error_propagated=cancelled,
            committed_document_preserved=documents == 1, ledger_facts_promoted=self.ledger.revision,
            cross_process_tested=False, erasure_performed=False, rollback_claimed=False))

    async def changed_during_lookup(self, change):
        entered, release = asyncio.Event(), asyncio.Event()
        real_lookup = self.engine.get_document

        async def lookup(*args, **kwargs):
            previous = await real_lookup(*args, **kwargs)
            self.assertIsNone(previous)
            entered.set()
            await release.wait()
            return previous

        with patch.object(self.engine, 'get_document', side_effect=lookup) as get_document, \
                patch.object(self.engine, 'retain_batch_async', wraps=self.engine.retain_batch_async) as submit:
            task = asyncio.create_task(self.gate.retain(self.turn, recheck=self.host_current))
            try:
                await asyncio.wait_for(entered.wait(), 30)
                self.assertFalse(task.done())
                self.assertEqual(await self.document_count(), 0)
                if change == 'authorization-revoked':
                    self.host['authorized'] = False
                else:
                    self.host['cancelled'] = True
                release.set()
                result = await asyncio.wait_for(task, 30)
            finally:
                release.set()
                await self.finish_task(task)
            self.assertEqual(result, dict(status='blocked', reason='host_changed'))
            self.assertEqual(get_document.await_count, 1)
            submit.assert_not_awaited()
        self.assertFalse(self.script.calls)
        self.assertEqual(await self.document_count(), 0)
        with PrivacyStore(self.path, self.client, readonly=True) as policy:
            self.assertTrue(policy.allowed(turn_key(self.turn.project, self.turn.turn_id)))
        self.record(change=change, boundary='initial-real-lookup-return', status=result['status'],
                    submissions=0, documents=0)

    async def test_M020_revoke_during_real_lookup(self):
        await self.changed_during_lookup('authorization-revoked')

    async def test_M020_cancel_flag_during_real_lookup(self):
        await self.changed_during_lookup('cancel-flag')

    async def test_M020_revoke_after_real_commit(self):
        entered, release = asyncio.Event(), asyncio.Event()
        real_retain = self.engine.retain_batch_async

        async def retain(*args, **kwargs):
            result = await real_retain(*args, **kwargs)
            await self.committed_document()
            entered.set()
            await release.wait()
            return result

        with patch.object(self.engine, 'retain_batch_async', side_effect=retain) as submit:
            task = asyncio.create_task(self.gate.retain(self.turn, recheck=self.host_current))
            try:
                await asyncio.wait_for(entered.wait(), 30)
                self.assertFalse(task.done())
                await self.committed_document()
                self.host['authorized'] = False
                release.set()
                result = await asyncio.wait_for(task, 30)
            finally:
                release.set()
                await self.finish_task(task)
            self.assertEqual(result['status'], 'review')
            self.assertEqual(result['reason'], 'host_changed')
            self.assertEqual(result['document_id'], self.document_id)
            submit.assert_awaited_once()
        await self.committed_document()
        document = await self.engine.get_document(self.document_id, self.bank, request_context=self.request)
        self.assertEqual(document['original_text'], self.turn.text)
        self.assertEqual(self.script.calls, ['retain_extract_facts'])
        self.assertEqual(self.ledger.revision, 0)
        self.record(change='authorization-revoked', boundary='real-retain-committed-before-return',
                    status=result['status'], submissions=1, documents=1)

    async def task_cancelled_at(self, boundary):
        entered, release = asyncio.Event(), asyncio.Event()
        before_dispatch = boundary == 'initial-real-lookup-return'
        real_lookup, real_retain = self.engine.get_document, self.engine.retain_batch_async

        async def lookup(*args, **kwargs):
            result = await real_lookup(*args, **kwargs)
            if before_dispatch:
                self.assertIsNone(result)
                entered.set()
                await release.wait()
            return result

        async def retain(*args, **kwargs):
            result = await real_retain(*args, **kwargs)
            if not before_dispatch:
                await self.committed_document()
                entered.set()
                await release.wait()
            return result

        with patch.object(self.engine, 'get_document', side_effect=lookup), \
                patch.object(self.engine, 'retain_batch_async', side_effect=retain) as submit:
            task = asyncio.create_task(self.gate.retain(self.turn, recheck=self.host_current))
            try:
                await asyncio.wait_for(entered.wait(), 30)
                self.assertFalse(task.done())
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(task.cancelled())
            finally:
                release.set()
                await self.finish_task(task)
            submissions = submit.await_count
        documents = int(not before_dispatch)
        self.assertEqual(submissions, documents)
        self.assertEqual(await self.document_count(), documents)
        self.assertEqual(self.script.calls, ['retain_extract_facts'] * documents)
        if documents:
            await self.committed_document()
        self.record(change='async-task-cancel', boundary=boundary, status='cancelled',
                    submissions=submissions, documents=documents, cancelled=True)

    async def test_M020_task_cancel_during_real_lookup(self):
        await self.task_cancelled_at('initial-real-lookup-return')

    async def test_M020_task_cancel_after_real_commit(self):
        await self.task_cancelled_at('real-retain-committed-before-return')


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(HostRecheck(name) for name in loader.getTestCaseNames(HostRecheck)
                              if name in vars(HostRecheck))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(HostRecheck, __doc__, metadata=True)
