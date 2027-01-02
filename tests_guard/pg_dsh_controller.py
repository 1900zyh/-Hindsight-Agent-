"""M020. Actual DSH commands through the encrypted outbox into a real engine.

The Node child runs the real version-bound SessionController and commands.
Only its language stream and the engine language/vector replies are scripted.
The missed-receipt case is a controlled return after commit, not a process
crash. Admission-to-consumption persistence and production loading are outside
this composition. No erasure, model generation or fact promotion is performed.
"""
import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import unittest

from memory_guard import Ledger
from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.original_outbox import OriginalOutbox
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key
from . import pg_reprocess


class ControllerRetain(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M020_actual_commands_outbox_and_unknown_commit_recovery(self):
        self.assertIsNotNone(self.sdk)
        self.assertIsNotNone(self.package)
        self.assertEqual(trace_mode(self.engine), 'metadata')
        policy_path = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(policy_path, self.client):
            pass
        gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
        outbox = OriginalOutbox(self.ledger, bank_id=self.bank)
        root = self.database[0].parent / 'dsh-controller'
        root.mkdir()
        repo = Path(__file__).resolve().parents[1]
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        env.update({key: str(root) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
                                             'TEMP', 'TMP', 'TMPDIR')})
        child = await asyncio.create_subprocess_exec(
            'node', str(Path(__file__).with_name('dsh_controller_sdk.mjs')),
            str(root), str(self.package), str(self.sdk), str(repo), self.scope.project,
            cwd=repo, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        captured, exclusions, documents, recoveries = [], [], [], []
        last_id = 0

        class MissedReceipt(GuardedRetain):
            async def retain(inner, turn, *, recheck=None):
                result = await super().retain(turn, recheck=recheck)
                self.assertEqual(result['status'], 'retained')
                row = await self.db.fetchrow(
                    'SELECT id,original_text FROM documents WHERE bank_id=$1 AND id=$2',
                    self.bank, result['document_id'])
                self.assertEqual((row['id'], row['original_text']), (result['document_id'], turn.text))
                return dict(result, status='review')

        def source_from(payload):
            self.assertIsInstance(payload, dict)
            self.assertIsNone(payload['candidate'])
            fields = dict(payload['source'])
            for name in ('sources', 'sensitive'):
                fields[name] = tuple(fields[name])
            source = HostTurn(**fields)
            admission = payload['admission']
            self.assertIs(admission['owner'], True)
            self.assertIs(admission['primary_session'], True)
            self.assertEqual((source.source_client, source.session_client, source.project),
                             (self.client, self.client, self.scope.project))
            self.assertEqual(source.turn_id, json.dumps(
                [admission['session_id'], admission['message_id']], separators=(',', ':')))
            self.assertEqual(source.role, 'user')
            self.assertEqual(source.origin, 'user_turn')
            return source

        async def confirm_document(source, result):
            self.assertIn(result['status'], ('retained', 'duplicate'))
            self.assertEqual((result['turn_id'], result['source_version']), (source.turn_id, source.version))
            row = await self.db.fetchrow(
                'SELECT bank_id,id,original_text FROM documents WHERE bank_id=$1 AND id=$2',
                self.bank, result['document_id'])
            self.assertIsNotNone(row)
            self.assertEqual((row['bank_id'], row['id'], row['original_text']),
                             (self.bank, result['document_id'], source.text))
            document = await self.engine.get_document(result['document_id'], self.bank, request_context=self.request)
            self.assertEqual(document['document_metadata'],
                             dict(client=self.client, project=self.scope.project, revision=source.version))
            documents.append(result['document_id'])

        try:
            async with asyncio.timeout(120):
                while True:
                    line = await child.stdout.readline()
                    self.assertTrue(line, 'SDK controller child exited before completion')
                    envelope = json.loads(line)
                    if envelope['type'] == 'done':
                        receipt = envelope['receipt']
                        break
                    self.assertIn(envelope['type'], ('retain', 'exclude'))
                    number = envelope['id']
                    self.assertIs(type(number), int)
                    self.assertEqual(number, last_id + 1)
                    last_id = number
                    source = source_from(envelope['payload'])
                    if envelope['type'] == 'exclude':
                        self.assertFalse(source.record)
                        calls = len(self.script.calls)
                        self.assertEqual(outbox.enqueue(source, recheck=lambda: True)['status'], 'excluded')
                        self.assertEqual(outbox.enqueue(replace(source, record=True),
                                                       recheck=lambda: True)['status'], 'excluded')
                        self.assertEqual((await gate.retain(source, recheck=lambda: True))['status'], 'excluded')
                        with PrivacyStore(policy_path, self.client, readonly=True) as policy:
                            self.assertFalse(policy.allowed(turn_key(source.project, source.turn_id)))
                        self.assertEqual(len(self.script.calls), calls)
                        exclusions.append(source.turn_id)
                        result = dict(status='excluded')
                    else:
                        self.assertTrue(source.record)
                        self.assertFalse(source.withdrawn or source.subagent or source.quoted or source.chunked)
                        self.assertNotIn(source.turn_id, [value.turn_id for value in captured])
                        if source.text not in self.script.lines:
                            self.script.lines.append(source.text)
                        queued = outbox.enqueue(source, recheck=lambda: True)
                        self.assertEqual(queued['status'], 'pending')
                        if not captured:
                            missed = MissedReceipt(self.ledger, self.sources, bank_id=self.bank)
                            uncertain = await outbox.deliver(source.turn_id, missed, recheck=lambda: True)
                            self.assertEqual(uncertain['status'], 'review')
                            self.assertEqual(outbox.status()['review'], 1)
                            calls = len(self.script.calls)
                            restarted = OriginalOutbox(
                                Ledger(self.ledger.directory.parent.parent, self.scope), bank_id=self.bank)
                            self.assertEqual(restarted.pending(recheck=lambda: False), [])
                            discovered, = restarted.pending(recheck=lambda: True)
                            self.assertEqual((discovered['turn_id'], discovered['source_version'], discovered['state']),
                                             (source.turn_id, source.version, 'review'))
                            result = await restarted.deliver(discovered['turn_id'], gate, recheck=lambda: True)
                            self.assertEqual(result['status'], 'duplicate')
                            self.assertEqual(len(self.script.calls), calls)
                            self.assertEqual(restarted.status()['stored'], 1)
                            self.assertEqual(restarted.pending(recheck=lambda: True), [])
                            recoveries.append(dict(initial_status='review', recovery_status=result['status'],
                                fresh_authorization_required=True, restart_discovery=True,
                                recovery_extraction_calls=0, process_crash=False))
                        else:
                            result = await outbox.deliver(source.turn_id, gate, recheck=lambda: True)
                            self.assertEqual(result['status'], 'retained')
                        await confirm_document(source, result)
                        captured.append(source)
                    child.stdin.write((json.dumps(dict(type=envelope['type'] + '-result', id=number,
                                                     result=result)) + '\n').encode())
                    await child.stdin.drain()
            child.stdin.close()
            out, err = await asyncio.wait_for(child.communicate(), 15)
            self.assertEqual(child.returncode, 0, err.decode('utf-8', errors='replace')[-4000:] +
                             ' phase=' + receipt.get('phase', 'unknown') +
                             ' memory=' + str(receipt.get('memoryFailures', [])) +
                             ' binding=' + str(receipt.get('bindingStatus', {})))
            self.assertFalse(out.strip())
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()
        self.assertEqual(receipt['status'], 'passed', receipt)
        self.assertEqual(len(captured), 2)
        self.assertEqual(len(exclusions), 1)
        self.assertEqual(len(set(documents)), len(captured))
        self.assertEqual(len(recoveries), 1)
        self.assertEqual(receipt['parentRetainRequests'], len(captured))
        self.assertEqual(receipt['parentExcludeRequests'], len(exclusions))
        self.assertEqual(receipt['intakeStatus']['stored'], len(captured))
        for flag in ('realCommands', 'duplicateRequestChecked', 'concurrentDuplicateChecked',
                     'unboundConcurrentDuplicateChecked', 'recreatedControllerDuplicateChecked',
                     'steerChecked', 'nonownerBypassChecked', 'unloadChecked', 'persistenceChecked'):
            self.assertIs(receipt[flag], True, flag)
        self.assertEqual(receipt['scriptedCalls'], 5)
        self.assertEqual(receipt['turnOutcomes'], ['completed'] * 5)
        self.assertEqual(receipt['streamErrors'], [])
        self.assertEqual(receipt['memoryFailures'], ['controller_owner_unverified'])
        self.assertEqual(receipt['persistedUserRequests'],
                         ['first', 'excluded', 'following', 'nonowner', 'after-unload'])
        events = receipt['actualUserMessages']
        self.assertEqual([row['requestId'] for row in events], receipt['persistedUserRequests'])
        self.assertEqual([row['principal'] for row in events],
                         ['omitted', 'omitted', 'omitted', 'capability', 'omitted'])
        self.assertEqual(len(set(row['messageId'] for row in events)), 5)
        self.assertEqual(len(set(row['sessionId'] for row in events)), 1)
        self.assertEqual([row['requestId'] for row in receipt['acceptedOriginals']], ['first', 'following'])
        for source, actual in zip(captured, receipt['acceptedOriginals'], strict=True):
            self.assertIn({key: value for key, value in actual.items() if key != 'version'}, events)
            self.assertEqual((source.turn_id, source.text, source.version),
                (json.dumps([actual['sessionId'], actual['messageId']], separators=(',', ':')),
                 actual['text'], actual['version']))
        self.assertEqual([row['document_id'] for row in receipt['documents']], documents)
        self.assertEqual([row['status'] for row in receipt['documents']], ['duplicate', 'retained'])
        self.assertEqual(receipt['intakeStatus'], dict(disposed=False, pending=0, awaitingEvent=0,
            retainedPayloads=0, admitted=2, skipped=1, stored=2, duplicate=0, filtered=1,
            rejected=0, cancelled=0, errors=[]))
        self.assertEqual(receipt['bindingStatus']['nonOwnerFiltered'], 1)
        self.assertEqual(receipt['networkAttempts'], 0)
        self.assertEqual(receipt['realModelCalls'], 0)
        self.assertIs(receipt['temporaryDirectoryRemoved'], True)
        self.assertEqual(self.script.calls, ['retain_extract_facts'] * len(captured))
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank),
                         len(captured))
        self.assertEqual(outbox.status(), dict(pending=0, review=0, stored=len(captured), excluded=0))
        self.assertEqual(self.ledger.revision, 0)
        for path in self.ledger.directory.glob('originals.sqlite3*'):
            raw = path.read_bytes()
            for source in captured:
                self.assertNotIn(source.text.encode('utf-8'), raw)
                self.assertNotIn(source.text.encode('utf-16-le'), raw)
        self.evidence.append(dict(scenario='M020', stage='actual-dsh-controller-outbox-real-pg',
            synthetic=True, providers='scripted', engine='Hindsight 1.4.1', trace_mode='metadata',
            sdk=receipt, real_commands=True, retained=len(captured), readonly_sql_documents=len(captured),
            unknown_commit_recovery=recoveries, blind_retry=False, modelCalls=0,
            ledger_facts_promoted=0, erasure_performed=False,
            admission_to_consumption_durable=False, production_authorization_rpc=False))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ControllerRetain(name)
        for name in loader.getTestCaseNames(ControllerRetain) if name in vars(ControllerRetain))


if __name__ == '__main__':
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    options = parser.parse_args()
    ControllerRetain.package = options.package.resolve(strict=True)
    ControllerRetain.sdk = options.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(options.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(ControllerRetain, __doc__, metadata=True)
