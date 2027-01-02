"""Test-only SDK grant/cancel checkpoints on a disposable real engine.

The checkpoint protocol deliberately observes a controlled await boundary.
It is no production authorization RPC and proves no cross-process atomic commit.
Language/vector replies are scripted. SDK events and engine work are real.
No deletion or fact promotion is performed.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn
from . import pg_reprocess


class DshRetainControl(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M020_sdk_revocation_after_lookup(self):
        await self.exercise('lookup_revoke')

    async def test_M020_sdk_cancel_after_lookup(self):
        await self.exercise('lookup_cancel')

    async def test_M020_sdk_revocation_after_commit(self):
        await self.exercise('commit_revoke')

    async def exercise(self, scenario):
        self.assertIsNotNone(self.sdk)
        self.assertIsNotNone(self.package)
        self.assertEqual(trace_mode(self.engine), 'metadata')
        with PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', self.client):
            pass
        gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
        self.script.lines.append('driver / version = CONTROL47')
        root = self.database[0].parent / ('dsh-control-' + scenario)
        root.mkdir()
        repo = Path(__file__).resolve().parents[1]
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        env.update({key: str(root) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR')})
        child = await asyncio.create_subprocess_exec(
            'node', str(Path(__file__).with_name('dsh_retain_control_sdk.mjs')),
            str(root), str(self.package), str(self.sdk), str(repo), self.scope.project, scenario,
            cwd=repo, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        live = dict(authorized=True)
        checkpoints = []
        lookups = retains = 0
        original_get = self.engine.get_document
        original_retain = self.engine.retain_batch_async

        async def send(value):
            child.stdin.write((json.dumps(value) + '\n').encode())
            await child.stdin.drain()

        async def receive():
            line = await asyncio.wait_for(child.stdout.readline(), 30)
            self.assertTrue(line, 'SDK control child exited before completion')
            return json.loads(line)

        async def checkpoint():
            await send(dict(type='checkpoint', id=number, scenario=scenario, admission=admission))
            state = await receive()
            self.assertEqual(state['type'], 'control-state')
            self.assertEqual(state['id'], number)
            self.assertEqual(state['scenario'], scenario)
            self.assertEqual(state['admission'], admission)
            self.assertIs(state['authorized'], False)
            self.assertIs(state['signal_aborted'], scenario == 'lookup_cancel')
            self.assertIs(state['grant_authorized'], scenario == 'lookup_cancel')
            live['authorized'] = state['authorized'] is True and state['signal_aborted'] is False
            checkpoints.append(state)

        async def get_document(*args, **kwargs):
            nonlocal lookups
            lookups += 1
            result = await original_get(*args, **kwargs)
            if lookups == 1 and scenario.startswith('lookup_'):
                await checkpoint()
            return result

        async def retain(*args, **kwargs):
            nonlocal retains
            retains += 1
            result = await original_retain(*args, **kwargs)
            if scenario == 'commit_revoke':
                await checkpoint()
            return result

        try:
            async with asyncio.timeout(75):
                envelope = await receive()
                self.assertEqual(envelope['type'], 'retain')
                number = envelope['id']
                self.assertEqual(number, 1)
                payload = envelope['payload']
                self.assertIsNone(payload['candidate'])
                admission = payload['admission']
                self.assertIs(admission['owner'], True)
                self.assertIs(admission['primary_session'], True)
                fields = dict(payload['source'])
                for name in ('sources', 'sensitive'):
                    fields[name] = tuple(fields[name])
                source = HostTurn(**fields)
                self.assertEqual((source.source_client, source.session_client, source.project),
                                 (self.client, self.client, self.scope.project))
                self.assertEqual(source.turn_id,
                                 json.dumps([admission['session_id'], admission['message_id']], separators=(',', ':')))
                with patch.object(self.engine, 'get_document', get_document), \
                        patch.object(self.engine, 'retain_batch_async', retain):
                    result = await gate.retain(source, recheck=lambda: live['authorized'])
                expected = 'review' if scenario == 'commit_revoke' else 'blocked'
                self.assertEqual(result['status'], expected)
                self.assertEqual(result['reason'], 'host_changed')
                self.assertEqual(lookups, 1)
                self.assertEqual(retains, int(scenario == 'commit_revoke'))
                self.assertEqual(len(checkpoints), 1)
                rows = await self.db.fetch('SELECT bank_id,id,original_text FROM documents WHERE bank_id=$1', self.bank)
                self.assertEqual(len(rows), int(scenario == 'commit_revoke'))
                if rows:
                    self.assertEqual((rows[0]['bank_id'], rows[0]['id'], rows[0]['original_text']),
                                     (self.bank, result['document_id'], source.text))
                self.assertEqual(self.script.calls,
                                 ['retain_extract_facts'] if scenario == 'commit_revoke' else [])
                await send(dict(type='retain-result', id=number, result=result))
                done = await receive()
                self.assertEqual(done['type'], 'done')
                receipt = done['receipt']
            child.stdin.close()
            out, err = await asyncio.wait_for(child.communicate(), 10)
            self.assertEqual(child.returncode, 0, err.decode('utf-8', errors='replace')[-1200:] +
                             ' phase=' + receipt.get('phase', 'unknown'))
            self.assertFalse(out.strip())
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()
        self.assertEqual(receipt['status'], 'passed', receipt)
        self.assertEqual(receipt['parentResult'], result)
        self.assertEqual(receipt['checkpoints'], checkpoints)
        self.assertIs(receipt['callbackRejected'], True)
        self.assertEqual(receipt['intakeStatus']['stored'], 0)
        self.assertEqual(receipt['scriptedCalls'], 1)
        self.assertEqual(receipt['networkAttempts'], 0)
        self.assertEqual(receipt['realModelCalls'], 0)
        self.assertIs(receipt['temporaryDirectoryRemoved'], True)
        self.assertEqual(self.ledger.revision, 0)
        self.evidence.append(dict(scenario='M020', stage='sdk-owner-runtime-control', control=scenario,
            synthetic=True, providers='scripted', engine='Hindsight 1.4.1', trace_mode='metadata', client=self.client,
            sdk=receipt, status=result['status'], reason=result['reason'], gate_lookups=lookups,
            retain_attempts=retains, readonly_sql_documents=len(rows), checkpoints=len(checkpoints),
            modelCalls=0, ledger_facts_promoted=0, erasure_performed=False,
            production_rpc=False, atomic_commit_claimed=False))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(DshRetainControl(name) for name in loader.getTestCaseNames(DshRetainControl)
                              if name in vars(DshRetainControl))


if __name__ == '__main__':
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    options = parser.parse_args()
    DshRetainControl.package = options.package.resolve(strict=True)
    DshRetainControl.sdk = options.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(options.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(DshRetainControl, __doc__, metadata=True)
