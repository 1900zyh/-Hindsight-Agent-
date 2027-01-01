"""Host original outbox durability and fresh authorization with synthetic turns.

The subprocess exits bypass Python teardown. Windows exercises real current-user
DPAPI. The fake writer models receipts only and proves no engine behavior.
"""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard import Ledger, Scope
from memory_guard.guarded_retain import GuardedRetain
from memory_guard.original_outbox import OriginalOutbox
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key


_CHILD = r'''
import asyncio, json, os, sys
from dataclasses import replace
from unittest.mock import patch
from uuid import uuid4
sys.path.insert(0, sys.argv[1])
from memory_guard import Ledger, Scope
from memory_guard.guarded_retain import GuardedRetain
from memory_guard.original_outbox import OriginalOutbox
from memory_guard.turns import HostTurn
home, mode = sys.argv[2:]
scope = Scope('codex', 'synthetic-outbox')
ledger = Ledger(home, scope)
if mode == 'init-crash':
    publish = os.rename if os.name == 'nt' else os.link
    def crash_after_publish(source, destination):
        publish(source, destination)
        os._exit(76)
    operation = 'rename' if os.name == 'nt' else 'link'
    with patch('memory_guard.original_outbox.os.' + operation, side_effect=crash_after_publish):
        OriginalOutbox(ledger, bank_id='selected')
    raise AssertionError('initializer did not exit at publication')
outbox = OriginalOutbox(ledger, bank_id='selected')
turn = HostTurn('codex', 'codex', scope.project, 'crash-turn', 'user',
                'driver / version = CHILD48')
if mode in ('enqueue', 'discover'):
    if mode == 'discover':
        turn = replace(turn, turn_id=uuid4().hex)
    assert outbox.enqueue(turn, recheck=lambda: True)['status'] == 'pending'
    os._exit(73)
class Writer(GuardedRetain):
    def __init__(self):
        self.scope, self.bank = scope, 'selected'
        self.path = ledger.directory.parent / 'privacy.sqlite3'
    async def retain(self, turn, *, recheck):
        assert recheck() is True
        os._exit(74)
asyncio.run(outbox.deliver(turn.turn_id, Writer(), recheck=lambda: True))
raise AssertionError('child did not exit at dispatch')
'''


class Writer(GuardedRetain):
    def __init__(self, case, *, result='retained', reconciled='absent'):
        self.scope, self.bank = case.scope, 'selected'
        self.path = case.policy
        self.case, self.result, self.reconciled = case, result, reconciled
        self.calls, self.checks = [], []

    def receipt(self, turn, status):
        with PrivacyStore(self.case.policy, self.scope.client, readonly=True) as policy:
            ref = policy.turn_ref(turn_key(turn.project, turn.turn_id))
        return dict(status=status, document_id='turn-' + ref, trace_mode='metadata')

    async def retain(self, turn, *, recheck):
        if recheck() is not True:
            return dict(status='blocked', reason='host_changed')
        self.calls.append(turn)
        return self.receipt(turn, self.result)

    async def reconcile(self, turn, *, recheck):
        if recheck() is not True:
            return dict(status='blocked', reason='host_changed')
        self.checks.append(turn)
        return self.receipt(turn, self.reconciled)


class OriginalOutboxTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.scope = Scope('codex', 'synthetic-outbox')
        self.ledger = Ledger(self.home, self.scope, create=True)
        self.policy = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(self.policy, self.scope.client):
            pass
        self.outbox = OriginalOutbox(self.ledger, bank_id='selected')
        self.turn = HostTurn('codex', 'codex', self.scope.project, 'turn-1', 'user',
                             'driver / version = ORIGINAL48')

    def enqueue(self, turn=None):
        return self.outbox.enqueue(turn or self.turn, recheck=lambda: True)

    def lookup(self, turn=None, recheck=lambda: True):
        source = turn or self.turn
        return self.outbox.lookup(source.source_client, source.project, source.turn_id, recheck=recheck)

    def assert_no_plaintext(self, *values):
        for path in self.home.rglob('*'):
            if path.is_file():
                data = path.read_bytes()
                for value in values:
                    self.assertNotIn(value.encode(), data, str(path))
                    self.assertNotIn(value.encode('utf-16-le'), data, str(path))

    def child(self, mode, code, home=None):
        child = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', _CHILD,
                                str(Path(__file__).resolve().parents[1]), str(home or self.home), mode],
                               cwd=self.home, capture_output=True, timeout=30,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(child.returncode, code, child.stderr.decode(errors='replace'))

    def test_M020_committed_enqueue_survives_process_exit(self):
        # The child chooses the ID and exits without returning it to this host.
        self.child('discover', 73)
        restarted = OriginalOutbox(Ledger(self.home, self.scope), bank_id='selected')
        self.assertEqual(restarted.status()['pending'], 1)
        self.assertEqual(restarted.pending(recheck=lambda: False), [])
        discovered = restarted.pending(recheck=lambda: True)
        self.assertEqual(len(discovered), 1)
        item, = discovered
        self.assertEqual(set(item), {'sequence', 'turn_id', 'source_version', 'state'})
        self.assertEqual(item['state'], 'pending')
        turn = restarted.lookup('codex', self.scope.project, item['turn_id'], recheck=lambda: True)
        self.assertEqual(turn.text, 'driver / version = CHILD48')
        self.assert_no_plaintext(turn.text)

    def test_M020_turn_identity_is_distinct_and_conflicts_preserve_original(self):
        first = self.enqueue()
        self.assertEqual(first['status'], 'pending')
        self.assertEqual(self.enqueue()['status'], 'duplicate')
        second = self.enqueue(replace(self.turn, turn_id='turn-2'))
        self.assertEqual(second['status'], 'pending')
        self.assertNotEqual(first['sequence'], second['sequence'])
        for changed in (replace(self.turn, text='changed original'), replace(self.turn, version='2')):
            self.assertEqual(self.enqueue(changed)['status'], 'conflict')
        self.assertEqual(self.lookup(), self.turn)
        self.assertEqual(self.outbox.status()['pending'], 2)
        discovered = self.outbox.pending(recheck=lambda: True)
        self.assertEqual([item['sequence'] for item in discovered], [first['sequence'], second['sequence']])
        self.assertEqual([item['turn_id'] for item in discovered], [self.turn.turn_id, 'turn-2'])
        verdicts = iter((True, False, True))
        self.assertEqual(self.outbox.pending(recheck=lambda: next(verdicts, True)), [])
        self.assert_no_plaintext(self.turn.text, 'changed original')

    def test_M020_protection_failure_never_persists_plaintext(self):
        turn = replace(self.turn, text='ENCRYPTION-FAILURE48')
        with patch('memory_guard.original_outbox._seal', side_effect=RuntimeError('ENCRYPTION-FAILURE48')):
            result = self.enqueue(turn)
        self.assertEqual(result, dict(status='blocked', reason='protection'))
        self.assertEqual(sum(self.outbox.status().values()), 0)
        self.assertIsNone(self.lookup(turn))
        self.assert_no_plaintext(turn.text)

    def test_M020_privacy_revoked_during_protection_prevents_new_payload(self):
        from memory_guard.original_outbox import _seal
        turn = replace(self.turn, text='REVOKED-WHILE-ENCRYPTING48')

        def revoke(payload, entropy):
            ciphertext = _seal(payload, entropy)
            with PrivacyStore(self.policy, self.scope.client) as policy:
                policy.block(turn_key(turn.project, turn.turn_id))
            return ciphertext

        with patch('memory_guard.original_outbox._seal', side_effect=revoke):
            result = self.enqueue(turn)
        self.assertEqual(result['status'], 'excluded')
        with closing(sqlite3.connect(self.outbox.path)) as database:
            self.assertEqual(database.execute('SELECT count(*) FROM originals WHERE payload IS NOT NULL').fetchone()[0], 0)
        self.assertEqual(self.outbox.pending(recheck=lambda: True), [])
        self.assertIsNone(self.lookup(turn))
        self.assert_no_plaintext(turn.text)

    def test_M020_initialization_publishes_committed_schema_and_rejects_foreign_empty_file(self):
        fresh = Ledger(self.home / 'fresh', self.scope, create=True)
        policy_path = fresh.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(policy_path, self.scope.client):
            pass
        final = fresh.directory / 'originals.sqlite3'
        operation = 'rename' if os.name == 'nt' else 'link'
        target = 'memory_guard.original_outbox.os.' + operation
        with patch(target, side_effect=OSError('publication failed')):
            with self.assertRaisesRegex(ValueError, '^invalid original outbox$'):
                OriginalOutbox(fresh, bank_id='selected')
        self.assertFalse(final.exists())
        self.assertFalse(list(fresh.directory.glob('.original-init-*')))
        publish_file = getattr(os, operation)
        published = []

        def publish(source, destination):
            self.assertFalse(final.exists())
            with closing(sqlite3.connect(source)) as database:
                self.assertEqual(database.execute('PRAGMA quick_check').fetchone()[0], 'ok')
                self.assertEqual(database.execute('SELECT count(*) FROM original_identity').fetchone()[0], 1)
                self.assertEqual(database.execute('SELECT count(*) FROM originals').fetchone()[0], 0)
            published.append(Path(destination))
            return publish_file(source, destination)

        with patch(target, side_effect=publish):
            created = OriginalOutbox(fresh, bank_id='selected')
        self.assertEqual(published, [final])
        self.assertEqual(sum(created.status().values()), 0)
        foreign_ledger = Ledger(self.home / 'foreign', self.scope, create=True)
        with PrivacyStore(foreign_ledger.directory.parent / 'privacy.sqlite3', self.scope.client):
            pass
        foreign = foreign_ledger.directory / 'originals.sqlite3'
        foreign.write_bytes(b'')
        before = foreign.read_bytes()
        with self.assertRaisesRegex(ValueError, '^invalid original outbox$'):
            OriginalOutbox(foreign_ledger, bank_id='selected')
        self.assertEqual(foreign.read_bytes(), before)
        crash_home = self.home / 'crash-init'
        crash_ledger = Ledger(crash_home, self.scope, create=True)
        with PrivacyStore(crash_ledger.directory.parent / 'privacy.sqlite3', self.scope.client):
            pass
        self.child('init-crash', 76, home=crash_home)
        recovered = OriginalOutbox(Ledger(crash_home, self.scope), bank_id='selected')
        self.assertEqual(sum(recovered.status().values()), 0)
        self.assertEqual(recovered.path.stat().st_nlink, 1)

    def test_M020_encryption_redaction_and_no_record_exclusion(self):
        allowed = replace(self.turn, text='SAFE-CONTENT48 PRIVATE-LITERAL48', sensitive=('PRIVATE-LITERAL48',))
        self.assertEqual(self.enqueue(allowed)['status'], 'pending')
        saved = self.lookup(allowed)
        self.assertIn('SAFE-CONTENT48', saved.text)
        self.assertNotIn('PRIVATE-LITERAL48', saved.text)
        forbidden = replace(self.turn, turn_id='no-record', text='FORBIDDEN-CONTENT48', record=False)
        self.assertEqual(self.enqueue(forbidden)['status'], 'excluded')
        self.assertIsNone(self.lookup(forbidden))
        self.assertEqual(self.enqueue(replace(forbidden, record=True))['status'], 'excluded')
        self.assert_no_plaintext(allowed.text, 'SAFE-CONTENT48', 'PRIVATE-LITERAL48', forbidden.text)

    async def test_M020_parent_exclusion_after_enqueue_prevents_delivery(self):
        turn = replace(self.turn, sources=('parent',))
        self.assertEqual(self.enqueue(turn)['status'], 'pending')
        with PrivacyStore(self.policy, self.scope.client) as policy:
            policy.block(turn_key(self.scope.project, 'parent'))
        writer = Writer(self)
        self.assertEqual((await self.outbox.deliver(turn.turn_id, writer, recheck=lambda: True))['status'], 'excluded')
        self.assertFalse(writer.calls)
        self.assertIsNone(self.lookup(turn))
        self.assertEqual(self.outbox.pending(recheck=lambda: True), [])
        self.assertEqual(self.outbox.status()['excluded'], 1)

    async def test_M020_restart_needs_fresh_strict_host_grant(self):
        self.enqueue()
        restarted = OriginalOutbox(Ledger(self.home, self.scope), bank_id='selected')
        writer = Writer(self)
        for verdict in (False, None, 1, 'true'):
            self.assertIsNone(restarted.lookup('codex', self.scope.project, self.turn.turn_id, recheck=lambda: verdict))
            result = await restarted.deliver(self.turn.turn_id, writer, recheck=lambda: verdict)
            self.assertEqual(result['status'], 'blocked')
        self.assertFalse(writer.calls)
        self.assertEqual(restarted.status()['pending'], 1)
        self.assertEqual((await restarted.deliver(self.turn.turn_id, writer, recheck=lambda: True))['status'], 'retained')
        self.assertEqual(len(writer.calls), 1)
        self.assertEqual(restarted.status()['stored'], 1)
        self.assertEqual(restarted.pending(recheck=lambda: True), [])

    async def test_M020_active_worker_holds_nonexpiring_process_lock(self):
        self.enqueue()
        entered, release = asyncio.Event(), asyncio.Event()
        writer = Writer(self)
        original = writer.retain

        async def paused(turn, *, recheck):
            entered.set()
            await release.wait()
            return await original(turn, recheck=recheck)

        writer.retain = paused
        task = asyncio.create_task(self.outbox.deliver(self.turn.turn_id, writer, recheck=lambda: True))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            other = OriginalOutbox(Ledger(self.home, self.scope), bank_id='selected')
            contender = Writer(self)
            self.assertEqual(await other.deliver(self.turn.turn_id, contender, recheck=lambda: True), dict(status='busy'))
            self.assertFalse(contender.calls or contender.checks)
        finally:
            release.set()
            result = await asyncio.wait_for(task, 5)
        self.assertEqual(result['status'], 'retained')
        changed = replace(self.turn, turn_id='bank-change')
        self.assertEqual(self.enqueue(changed)['status'], 'pending')
        entered.clear()
        release.clear()
        writer = Writer(self)
        original = writer.retain
        writer.retain = paused
        task = asyncio.create_task(self.outbox.deliver(changed.turn_id, writer, recheck=lambda: True))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            writer.bank = 'changed-bank'
        finally:
            release.set()
            result = await asyncio.wait_for(task, 5)
        self.assertEqual(result['status'], 'review')
        self.assertFalse(writer.calls)
        self.assertEqual(self.outbox.status()['stored'], 1)
        self.assertEqual(self.outbox.status()['review'], 1)

    async def test_M020_crash_releases_lock_and_reconciles_without_blind_retry(self):
        self.child('enqueue', 73)
        self.child('dispatch', 74)
        restarted = OriginalOutbox(Ledger(self.home, self.scope), bank_id='selected')
        self.assertEqual(restarted.status()['review'], 1)
        discovered, = restarted.pending(recheck=lambda: True)
        self.assertEqual(discovered['state'], 'review')
        writer = Writer(self, reconciled='absent')
        receipt = await restarted.deliver(discovered['turn_id'], writer, recheck=lambda: True)
        self.assertEqual(receipt['status'], 'review')
        self.assertEqual(len(writer.checks), 1)
        self.assertFalse(writer.calls)
        self.assertEqual(restarted.status()['review'], 1)
        receipt = await restarted.deliver('crash-turn', writer, recheck=lambda: True, retry_absent=True)
        self.assertEqual(receipt['status'], 'retained')
        self.assertEqual(len(writer.checks), 2)
        self.assertEqual(len(writer.calls), 1)
        self.assertEqual(restarted.status()['stored'], 1)


if __name__ == '__main__':
    unittest.main()
