"""M020. A real read channel waiting at the private parent write boundary.

Only the child process and its stdin are replaced. The reader, ledger and
runtime framing execute normally. No engine, model or network is used.
"""
import asyncio
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.dsh_host import DshHostRuntime
from memory_guard.dsh_reads import DshHostReads
from memory_guard.dsh_storage import DshHostStorage
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.turns import HostTurn


class MemoryPipe:
    def __init__(self):
        self.writes = []

    def is_closing(self):
        return False

    def write(self, data):
        self.writes.append(json.loads(data))

    async def drain(self):
        pass


class DshReadDeliveryBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='guard-read-boundary-')))
        self.ledger = Ledger(self.home / 'ledger', Scope('dsh', 'synthetic-read-boundary'), create=True)
        self.sources = SimpleNamespace(scope=self.ledger.scope, bank='selected-bank', engine=object(), request=object())
        self.ledger.record(Claim('driver', 'version'), source='synthetic-source', event_id='synthetic-event',
                           value='6', kind='user')
        self.host_allowed = self.read_allowed = self.record_allowed = True
        self.reads = DshHostReads(self.ledger, self.sources, home=self.home,
            reader_factory=lambda: VerifiedHostReader(self.ledger, self.sources, []),
            is_authorized=lambda: self.read_allowed)
        self.storage = DshHostStorage(self.ledger, self.sources, bank_id='selected-bank',
            scope_identity='synthetic-scope', is_authorized=lambda admission: self.record_allowed)
        self.runtime = DshHostRuntime(self.storage, node_executable=Path(sys.executable).resolve(),
            bootstrap=Path(__file__).resolve(), bootstrap_options={}, cwd=self.home, env={},
            is_authorized=lambda: self.host_allowed, memory_reads=self.reads)
        self.pipe = MemoryPipe()
        self.runtime.child = SimpleNamespace(returncode=None, stdin=self.pipe)
        self.runtime._active = True
        self.scope = dict(client='dsh', project=self.ledger.scope.project, home=str(self.home), branch='', zone='')

    async def blocked_read(self, operation='context'):
        await self.runtime._write_lock.acquire()
        row = dict(cancelled=False)
        work = asyncio.create_task(self.runtime._storage(1, 'read',
            dict(scope=self.scope, operation=operation, query=
                 'driver 当前版本号是多少？只答版本号。' if operation == 'context' else ''),
            self.runtime._epoch, row))
        row['task'] = work
        self.runtime._requests[1] = row
        try:
            async with asyncio.timeout(5):
                while not self.runtime._write_lock._waiters:
                    await asyncio.sleep(0)
            # The real context has completed and the runtime is waiting to
            # acquire its output lock before writing this request's result.
            await asyncio.sleep(0)
            self.assertFalse(work.done())
            self.assertEqual(self.pipe.writes, [])
            return work
        except BaseException:
            self.runtime._write_lock.release()
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            raise

    async def complete(self, work):
        self.runtime._write_lock.release()
        await asyncio.wait_for(work, 5)

    async def test_M020_authorized_queued_read_preserves_matching_framed_result(self):
        work = await self.blocked_read()
        await self.complete(work)
        success, = self.pipe.writes
        self.assertEqual((success['id'], success['operation'], success['nonce']),
                         (1, 'read', self.runtime._nonce))
        self.assertEqual(success['result']['answer'], '6')

    async def test_M020_parent_revocation_while_awaiting_output_lock_prevents_read_payload(self):
        work = await self.blocked_read()
        self.host_allowed = False
        await self.complete(work)
        self.assertFalse(any('result' in row for row in self.pipe.writes), self.pipe.writes)

    async def test_M020_read_grant_revocation_while_awaiting_output_lock_prevents_read_payload(self):
        work = await self.blocked_read()
        self.read_allowed = False
        await self.complete(work)
        self.assertFalse(any('result' in row for row in self.pipe.writes), self.pipe.writes)

    async def test_M020_source_replacement_while_awaiting_output_lock_prevents_read_payload(self):
        work = await self.blocked_read()
        self.sources.engine = object()
        await self.complete(work)
        self.assertFalse(any('result' in row for row in self.pipe.writes), self.pipe.writes)

    async def test_M020_correction_while_revision_awaits_output_lock_rejects_old_pair(self):
        first = await self.blocked_read()
        await self.complete(first)
        self.pipe.writes.clear()
        confirmation = await self.blocked_read('revision')
        self.ledger.record(Claim('driver', 'version'), source='synthetic-correction', event_id='correction',
                           value='7', kind='user', action='correct', expected=1)
        await self.complete(confirmation)
        self.assertFalse(any('result' in row for row in self.pipe.writes), self.pipe.writes)

    async def test_M020_rejected_context_delivery_does_not_poison_the_next_read_pair(self):
        work = await self.blocked_read()
        self.read_allowed = False
        await self.complete(work)
        self.assertFalse(any('result' in row for row in self.pipe.writes), self.pipe.writes)
        self.read_allowed = True
        self.pipe.writes.clear()
        row = dict(cancelled=False)
        await self.runtime._storage(2, 'read', dict(scope=self.scope, operation='context',
            query='driver 当前版本号是多少？只答版本号。'), self.runtime._epoch, row)
        current, = self.pipe.writes
        self.assertEqual(current.get('result', {}).get('answer'), '6', self.pipe.writes)

    async def test_M020_late_superseded_response_cannot_clear_a_new_read_pair(self):
        first = await self.reads.request(self.scope, 'context', 'driver 当前版本号是多少？', recheck=lambda: True)
        await self.reads.request(self.scope, 'revision', recheck=lambda: True)
        current = await self.reads.request(self.scope, 'context', 'driver 当前版本号是多少？', recheck=lambda: True)
        self.assertIsNot(first, current)
        with self.assertRaisesRegex(PermissionError, 'superseded'):
            self.reads.check_delivery(self.scope, first, recheck=lambda: True)
        self.assertTrue(self.reads.check_delivery(self.scope, current, recheck=lambda: True))
        confirmation = await self.reads.request(self.scope, 'revision', recheck=lambda: True)
        self.assertEqual(confirmation['revision'], current['revision'])

    async def test_M020_prepared_receipt_waiting_on_output_lock_rechecks_record_permission(self):
        admission = dict(session_id='synthetic-session', message_id='synthetic-message', request_id='synthetic-request',
                         owner=True, primary_session=True, scope_identity='synthetic-scope')
        turn = HostTurn('dsh', 'dsh', self.ledger.scope.project,
            json.dumps(['synthetic-session', 'synthetic-message'], separators=(',', ':')),
            'user', 'Synthetic original for output permission', version='v1')
        payload = dict(source=asdict(turn), admission=admission,
                       message_digest=hashlib.sha256(b'synthetic-complete-message').hexdigest())
        await self.runtime._write_lock.acquire()
        row = dict(cancelled=False)
        work = asyncio.create_task(self.runtime._storage(1, 'prepare', payload, self.runtime._epoch, row))
        row['task'] = work
        self.runtime._requests[1] = row
        try:
            async with asyncio.timeout(5):
                while not self.runtime._write_lock._waiters:
                    await asyncio.sleep(0)
            self.assertEqual(len(self.storage.prepared.pending(recheck=lambda: True)), 1)
            self.record_allowed = False
        finally:
            self.runtime._write_lock.release()
        await asyncio.wait_for(work, 5)
        self.assertFalse(any('result' in value for value in self.pipe.writes), self.pipe.writes)
        # Preparation was committed locally before revocation. Withholding its
        # success receipt cannot erase that record or grant future recovery.
        self.assertEqual(len(self.storage.prepared.pending(recheck=lambda: True)), 1)

    async def test_M020_global_permission_restoration_can_start_a_fresh_read_after_output_rejection(self):
        work = await self.blocked_read()
        self.host_allowed = False
        await self.complete(work)
        self.assertFalse(any('result' in value for value in self.pipe.writes), self.pipe.writes)
        self.host_allowed = True
        self.pipe.writes.clear()
        await self.runtime._storage(2, 'read', dict(scope=self.scope, operation='context',
            query='driver 当前版本号是多少？只答版本号。'), self.runtime._epoch, dict(cancelled=False))
        current, = self.pipe.writes
        self.assertEqual(current.get('result', {}).get('answer'), '6', self.pipe.writes)

    async def test_M020_cancelling_a_calculated_response_allows_the_next_read_pair(self):
        work = await self.blocked_read()
        work.cancel()
        try:
            with self.assertRaises(asyncio.CancelledError):
                await work
        finally:
            self.runtime._write_lock.release()
        self.assertEqual(self.pipe.writes, [])
        await self.runtime._storage(2, 'read', dict(scope=self.scope, operation='context',
            query='driver 当前版本号是多少？只答版本号。'), self.runtime._epoch, dict(cancelled=False))
        current, = self.pipe.writes
        self.assertEqual(current.get('result', {}).get('answer'), '6', self.pipe.writes)


if __name__ == '__main__':
    unittest.main(verbosity=2)
