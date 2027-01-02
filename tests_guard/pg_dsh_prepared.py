"""M020. Prepared owner originals survive two actual SDK process exits.

Three SDK processes use a shared disposable JSONL backend and actual public
controller commands. The Python host owns the preparation index, outbox and
real Hindsight engine. Language/vector replies are scripted. The standard-I/O
protocol is a controlled test host, not a production authorization service.
"""
import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from memory_guard import Ledger
from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.original_outbox import OriginalOutbox
from memory_guard.prepared_originals import PreparedObservation, PreparedOriginals
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn
from . import pg_reprocess


class PreparedRecovery(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M020_prepared_queue_and_consumed_log_survive_actual_process_exits(self):
        self.assertEqual(trace_mode(self.engine), 'metadata')
        policy_path = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(policy_path, self.client):
            pass
        gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
        prepared = PreparedOriginals(self.ledger, bank_id=self.bank)
        outbox = OriginalOutbox(self.ledger, bank_id=self.bank)
        root = self.database[0].parent / 'dsh-prepared'
        root.mkdir()
        repo = Path(__file__).resolve().parents[1]
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        env.update({key: str(root) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
                                             'TEMP', 'TMP', 'TMPDIR')})
        originals, phase_receipts, observed = {}, [], []
        delivered = []

        async def document_count():
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
            return await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank)

        def original_from(payload):
            fields = dict(payload['source'])
            for name in ('sources', 'sensitive'):
                fields[name] = tuple(fields[name])
            turn = HostTurn(**fields)
            admission = payload['admission']
            self.assertEqual((turn.source_client, turn.session_client, turn.project),
                             (self.client, self.client, self.scope.project))
            self.assertEqual(turn.turn_id, json.dumps([admission['session_id'], admission['message_id']],
                                                    separators=(',', ':')))
            self.assertEqual((turn.role, turn.origin), ('user', 'user_turn'))
            self.assertIs(admission['owner'], True)
            self.assertIs(admission['primary_session'], True)
            return turn

        async def run_phase(phase, expected_exit):
            nonlocal prepared
            restarted_ledger = Ledger(self.ledger.directory.parent.parent, self.scope)
            prepared = PreparedOriginals(restarted_ledger, bank_id=self.bank)
            self.assertEqual(prepared.pending(recheck=lambda: False), [])
            descriptors = prepared.pending(recheck=lambda: True)
            if phase == 'prepare':
                self.assertEqual(descriptors, [])
            else:
                self.assertEqual(len(descriptors), 4)
                self.assertEqual([row['admission']['request_id'] for row in descriptors],
                                 ['queued50', 'consumed50', 'changed50', 'removed50'])
            child = await asyncio.create_subprocess_exec(
                'node', str(Path(__file__).with_name('dsh_prepared_sdk.mjs')),
                str(root), str(self.package), str(self.sdk), str(repo), self.scope.project, phase,
                cwd=repo, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            child.stdin.write((json.dumps(dict(type='init', descriptors=descriptors)) + chr(10)).encode())
            await child.stdin.drain()
            last_id = 0
            phase_observations = []
            try:
                async with asyncio.timeout(120):
                    while True:
                        line = await child.stdout.readline()
                        self.assertTrue(line, 'SDK prepared child exited without a terminal record')
                        envelope = json.loads(line)
                        if envelope['type'] in ('checkpoint', 'done'):
                            receipt = envelope['receipt']
                            terminal_type = envelope['type']
                            break
                        self.assertIs(type(envelope['id']), int)
                        self.assertEqual(envelope['id'], last_id + 1)
                        last_id = envelope['id']
                        payload = envelope['payload']
                        if envelope['type'] == 'prepare':
                            self.assertEqual(phase, 'prepare')
                            turn = original_from(payload)
                            self.assertNotIn(turn.turn_id, originals)
                            originals[turn.turn_id] = (turn, payload['admission'], payload['message_digest'])
                            result = prepared.prepare(turn, payload['admission'],
                                message_digest=payload['message_digest'], recheck=lambda: True)
                            self.assertEqual(result['status'], 'prepared')
                            self.assertEqual(outbox.status(), dict(pending=0, review=0, stored=0, excluded=0))
                            self.assertEqual(await document_count(), 0)
                        else:
                            self.assertEqual(envelope['type'], 'observe')
                            self.assertIn(phase, ('consume', 'recover'))
                            turn, admission, digest = originals[payload['turn_id']]
                            self.assertEqual(payload['admission'], admission)
                            self.assertEqual(payload['message_digest'], digest)
                            self.assertEqual(payload['source_version'], turn.version)
                            self.assertEqual(payload['session_id'], admission['session_id'])
                            self.assertIs(payload['publicRead'], True)
                            self.assertIs(payload['durable'], True)
                            self.assertIs(type(payload['eventCount']), int)
                            self.assertGreater(payload['eventCount'], 0)
                            self.assertEqual(payload['inheritedEventCount'], 0)
                            observation = PreparedObservation(self.client, self.scope.project, self.bank,
                                admission, turn.version, digest, payload['state'], payload['text'], True)
                            self.assertIsNone(prepared.confirm(turn.turn_id, observation, recheck=lambda: False))
                            confirmed = prepared.confirm(turn.turn_id, observation, recheck=lambda: True)
                            if phase == 'recover' and admission['request_id'] == 'consumed50':
                                self.assertEqual(payload['state'], 'consumed')
                                self.assertEqual(confirmed, turn)
                                self.assertEqual(payload['text'], turn.text)
                                self.assertIsNone(prepared.confirm(turn.turn_id,
                                    replace(observation, durable=False), recheck=lambda: True))
                                queued = outbox.enqueue(confirmed, recheck=lambda: True)
                                self.assertEqual(queued['status'], 'pending')
                                self.script.lines.append(turn.text)
                                result_delivery = await outbox.deliver(turn.turn_id, gate, recheck=lambda: True)
                                self.assertEqual(result_delivery['status'], 'retained')
                                stored = await self.db.fetchrow(
                                    'SELECT id,original_text FROM documents WHERE bank_id=$1 AND id=$2',
                                    self.bank, result_delivery['document_id'])
                                self.assertEqual((stored['id'], stored['original_text']),
                                                 (result_delivery['document_id'], turn.text))
                                used = len(self.script.calls)
                                self.assertEqual((await outbox.deliver(turn.turn_id, gate,
                                    recheck=lambda: True))['status'], 'duplicate')
                                self.assertEqual(len(self.script.calls), used)
                                delivered.append(result_delivery)
                            else:
                                self.assertIsNone(confirmed)
                                if phase == 'consume':
                                    self.assertEqual(payload['state'], 'queued')
                                    self.assertEqual(await document_count(), 0)
                                    self.assertEqual(outbox.status()['stored'], 0)
                                self.assertIsNone(payload['text'])
                            phase_observations.append(dict(request_id=admission['request_id'],
                                state=payload['state'], confirmed=confirmed is not None,
                                public_read=True, fresh_authorization=True))
                            result = dict(confirmed=confirmed is not None)
                        child.stdin.write((json.dumps(dict(type=envelope['type'] + '-result', id=last_id,
                                                         result=result)) + chr(10)).encode())
                        await child.stdin.drain()
                child.stdin.close()
                out, err = await asyncio.wait_for(child.communicate(), 15)
                self.assertEqual(child.returncode, expected_exit,
                    err.decode('utf8', errors='replace')[-4500:] + ' receipt=' + str(receipt))
                self.assertEqual(terminal_type, 'done' if phase == 'recover' else 'checkpoint')
                self.assertFalse(out.strip())
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.communicate()
            self.assertEqual(receipt['phase'], phase)
            self.assertIs(receipt['actualCommands'], True)
            self.assertEqual(receipt['networkAttempts'], 0)
            self.assertEqual(receipt['realModelCalls'], 0)
            self.assertEqual(receipt['storeRequests'], 0)
            self.assertEqual(receipt['streamErrors'], [])
            self.assertEqual(receipt['memoryFailures'], [])
            phase_receipts.append(dict(exit_code=child.returncode, sdk=receipt))
            observed.append(dict(phase=phase, observations=phase_observations))
            return receipt

        try:
            first = await run_phase('prepare', 81)
            self.assertEqual((first['prepareRequests'], first['scriptedCalls'], first['queueFlushes']), (4, 0, 4))
            self.assertIs(first['cleanupBypassed'], True)
            self.assertEqual(len(prepared.pending(recheck=lambda: True)), 4)
            self.assertEqual(first['actualUserMessages'], [])
            self.assertEqual(await document_count(), 0)
            second = await run_phase('consume', 82)
            self.assertEqual((second['prepareRequests'], second['scriptedCalls'], second['queueFlushes']), (0, 1, 3))
            self.assertIs(second['cleanupBypassed'], True)
            self.assertIs(second['queueMutationsViaController'], True)
            self.assertEqual([row['state'] for row in second['afterMutation']],
                             ['queued', 'consumed', 'changed', 'removed'])
            self.assertEqual(len(second['actualUserMessages']), 1)
            self.assertEqual(await document_count(), 0)
            self.assertEqual(outbox.status(), dict(pending=0, review=0, stored=0, excluded=0))
            final = await run_phase('recover', 0)
            self.assertEqual(final['status'], 'passed')
            self.assertEqual(final['scriptedCalls'], 0)
            self.assertEqual([row['state'] for row in final['observations']],
                             ['queued', 'consumed', 'changed', 'removed'])
            self.assertEqual(len(delivered), 1)
            self.assertEqual(await document_count(), 1)
            self.assertEqual(self.script.calls, ['retain_extract_facts'])
            self.assertEqual(self.ledger.revision, 0)
            self.assertEqual(outbox.status(), dict(pending=0, review=0, stored=1, excluded=0))
            self.assertEqual(len(prepared.pending(recheck=lambda: True)), 4)
            for path in self.ledger.directory.glob('*originals.sqlite3*'):
                raw = path.read_bytes()
                for turn, _, _ in originals.values():
                    self.assertNotIn(turn.text.encode('utf8'), raw)
                    self.assertNotIn(turn.text.encode('utf-16-le'), raw)
            self.evidence.append(dict(scenario='M020', stage='dsh-prepared-two-process-exits-real-pg',
                synthetic=True, providers='scripted', engine='Hindsight 1.4.1', trace_mode='metadata',
                phases=phase_receipts, observed=observed, prepared=4, retained=1, readonly_sql_documents=1,
                process_exit_codes=[81, 82, 0], public_persistence_reopened=True,
                queue_before_consumption_never_delivered=True, consumed_before_outbox_exit=True,
                actual_controller_queue_edits=True, changed_original_delivered=False,
                removed_original_delivered=False, replay_extraction_calls=0,
                modelCalls=0, ledger_facts_promoted=0, production_authorization_rpc=False))
        finally:
            self.assertTrue(root.resolve().is_relative_to(self.database[0].parent.resolve()))
            shutil.rmtree(root)
            self.assertFalse(root.exists())


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(PreparedRecovery(name)
        for name in loader.getTestCaseNames(PreparedRecovery) if name in vars(PreparedRecovery))


if __name__ == '__main__':
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    options = parser.parse_args()
    PreparedRecovery.package = options.package.resolve(strict=True)
    PreparedRecovery.sdk = options.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(options.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(PreparedRecovery, __doc__, metadata=True)
