"""Original outbox recovery after an actual process exits after a real commit.

The child uses Hindsight 1.4.1 and the shared disposable PostgreSQL cluster.
Language and vector replies are scripted. Independent read-only SQL verifies
one committed original. No model, installed client or production bank is used.
"""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from memory_guard import Ledger
from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.original_outbox import OriginalOutbox
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn
from . import pg_reprocess


_CHILD = r'''
import asyncio, json, logging, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from memory_guard import Ledger, Scope
from memory_guard.guarded_retain import GuardedRetain
from memory_guard.original_outbox import OriginalOutbox
from tests_guard.pg_fixture import restrict_network
from tests_guard.pg_reprocess import Reprocess
payload = json.load(sys.stdin)
restrict_network(payload['settings']['port'])
logging.basicConfig(level=logging.ERROR)
async def run():
    case = Reprocess('test_M080_M082_retain_and_invalidate')
    case.database = (Path(payload['data']), payload['settings'])
    case.bank = payload['bank']
    case.scope = Scope('codex', payload['project'])
    case.ledger = Ledger(payload['home'], case.scope)
    await case.open_engine()
    case.script.lines.append('driver / version = OUTBOX48')
    class CrashAfterCommit(GuardedRetain):
        async def retain(self, turn, *, recheck=None):
            receipt = await super().retain(turn, recheck=recheck)
            assert receipt['status'] == 'retained', receipt
            assert await case.db.fetchval('SHOW transaction_read_only') == 'on'
            count = await case.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', case.bank)
            assert count == 1
            print('# outbox-crash ' + json.dumps(dict(status=receipt['status'],
                  document_id=receipt['document_id'], extraction_calls=case.script.calls,
                  readonly_sql_documents=count)), flush=True)
            os._exit(75)
    gate = CrashAfterCommit(case.ledger, case.sources, bank_id=case.bank)
    outbox = OriginalOutbox(case.ledger, bank_id=case.bank)
    await outbox.deliver('commit-crash', gate, recheck=lambda: True)
    raise AssertionError('child did not terminate after commit')
asyncio.run(run())
'''


class OriginalOutboxRecovery(pg_reprocess.Reprocess):
    evidence = []

    async def test_M020_real_commit_before_ack_survives_process_crash(self):
        self.assertEqual(trace_mode(self.engine), 'metadata')
        policy = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(policy, self.client):
            pass
        turn = HostTurn(self.client, self.client, self.scope.project, 'commit-crash', 'user',
                        'driver / version = OUTBOX48')
        outbox = OriginalOutbox(self.ledger, bank_id=self.bank)
        self.assertEqual(outbox.enqueue(turn, recheck=lambda: True)['status'], 'pending')
        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank), 0)
        payload = dict(data=str(self.database[0]), settings=self.database[1], bank=self.bank,
                       project=self.scope.project, home=str(self.ledger.directory.parent.parent))
        child = await asyncio.create_subprocess_exec(
            sys.executable, '-I', '-B', '-X', 'utf8', '-c', _CHILD,
            str(Path(__file__).resolve().parents[1]),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            cwd=self.database[0].parent, env=dict(os.environ),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            stdout, stderr = await asyncio.wait_for(child.communicate(json.dumps(payload).encode()), 90)
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()
        self.assertEqual(child.returncode, 75, stderr.decode(errors='replace')[-4000:])
        records = [json.loads(line.removeprefix('# outbox-crash '))
                   for line in stdout.decode('utf-8').splitlines() if line.startswith('# outbox-crash ')]
        self.assertEqual(len(records), 1)
        crash = records[0]
        self.assertEqual(crash['extraction_calls'], ['retain_extract_facts'])
        self.assertEqual(crash['readonly_sql_documents'], 1)
        self.assertEqual(outbox.status()['review'], 1)
        self.assertEqual(outbox.status()['stored'], 0)
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
        row = await self.db.fetchrow('SELECT id,original_text FROM documents WHERE bank_id=$1', self.bank)
        self.assertEqual((row['id'], row['original_text']), (crash['document_id'], turn.text))
        restarted = OriginalOutbox(Ledger(self.ledger.directory.parent.parent, self.scope), bank_id=self.bank)
        writer = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
        discovered, = restarted.pending(recheck=lambda: True)
        self.assertEqual(discovered['state'], 'review')
        self.assertEqual(discovered['turn_id'], turn.turn_id)
        receipt = await restarted.deliver(discovered['turn_id'], writer, recheck=lambda: True)
        self.assertEqual(receipt['status'], 'duplicate')
        self.assertEqual(receipt['document_id'], crash['document_id'])
        self.assertEqual(restarted.status()['stored'], 1)
        self.assertEqual(restarted.status()['review'], 0)
        self.assertEqual(restarted.pending(recheck=lambda: True), [])
        self.assertFalse(self.script.calls)
        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank), 1)
        self.assertEqual(self.ledger.revision, 0)
        self.evidence.append(dict(scenario='M020', stage='original-outbox-real-pg-process-crash',
            engine='Hindsight 1.4.1', providers='scripted', child_exit=75,
            child_teardown_bypassed=True, child_extraction_calls=1, parent_extraction_calls=0,
            original_committed_before_exit=True, queue_before_recovery='review',
            restart_discovery=True,
            recovery_status=receipt['status'], readonly_sql_documents=1, queue_after_recovery='stored',
            process_lock_released=True, blind_retry=False, real_model_calls=0, ledger_facts_promoted=0))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(OriginalOutboxRecovery(name)
        for name in loader.getTestCaseNames(OriginalOutboxRecovery) if name in vars(OriginalOutboxRecovery))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(OriginalOutboxRecovery, __doc__, metadata=True)
