"""M020. Real DSH owner events through GuardedRetain into a disposable engine.

The parent owns the bank, request context and writer. The Node child owns a
temporary SDK primary session. Only language/vector replies are scripted. No
document is promoted to a verified ledger fact, and no erasure is performed.
"""
import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import unittest

from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key
from . import pg_reprocess


class OwnerRetain(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M020_actual_sdk_original_retain(self):
        self.assertIsNotNone(self.sdk)
        self.assertIsNotNone(self.package)
        self.assertEqual(trace_mode(self.engine), 'metadata')
        path = self.ledger.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(path, self.client):
            pass
        gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
        self.script.lines.extend(('driver / version = SDK46', 'panel / version = NEXT46'))
        root = self.database[0].parent / 'dsh-owner-retain'
        root.mkdir()
        repo = Path(__file__).resolve().parents[1]
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        env.update({key: str(root) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR')})
        child = await asyncio.create_subprocess_exec(
            'node', str(Path(__file__).with_name('dsh_owner_retain_sdk.mjs')),
            str(root), str(self.package), str(self.sdk), str(repo), self.scope.project,
            cwd=repo, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        captured, documents, exclusions = [], [], []
        last_id = 0

        def source_from(payload):
            self.assertIsInstance(payload, dict)
            fields = dict(payload['source'])
            for field in ('sources', 'sensitive'):
                fields[field] = tuple(fields[field])
            source = HostTurn(**fields)
            admission = payload['admission']
            self.assertIs(admission['owner'], True)
            self.assertIs(admission['primary_session'], True)
            self.assertEqual(source.source_client, self.client)
            self.assertEqual(source.session_client, self.client)
            self.assertEqual(source.project, self.scope.project)
            self.assertEqual(source.turn_id, json.dumps([admission['session_id'], admission['message_id']], separators=(',', ':')))
            self.assertIsNone(payload['candidate'])
            return source

        async def readback(source, result):
            self.assertEqual(result['status'], 'retained')
            row = await self.db.fetchrow('SELECT bank_id,id,original_text FROM documents WHERE bank_id=$1 AND id=$2',
                                         self.bank, result['document_id'])
            self.assertIsNotNone(row)
            self.assertEqual((row['bank_id'], row['id'], row['original_text']),
                             (self.bank, result['document_id'], source.text))
            document = await self.engine.get_document(result['document_id'], self.bank, request_context=self.request)
            self.assertEqual(document['document_metadata'],
                             dict(client=self.client, project=self.scope.project, revision=source.version))
            documents.append(result['document_id'])

        try:
            async with asyncio.timeout(75):
                while True:
                    line = await child.stdout.readline()
                    self.assertTrue(line, 'SDK child exited before completion')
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
                        with PrivacyStore(path, self.client) as policy:
                            result = policy.guard(turn_key(source.project, source.turn_id), source.text, record=False)
                            self.assertIsNone(result)
                        calls = len(self.script.calls)
                        self.assertEqual((await gate.retain(source))['status'], 'excluded')
                        self.assertEqual((await gate.retain(replace(source, record=True)))['status'], 'excluded')
                        derived = replace(source, turn_id=source.turn_id + '-derived', record=True, sources=(source.turn_id,))
                        self.assertEqual((await gate.retain(derived))['status'], 'excluded')
                        self.assertEqual(len(self.script.calls), calls)
                        exclusions.append(source.turn_id)
                        result = dict(status='excluded')
                    else:
                        result = await gate.retain(source)
                        await readback(source, result)
                        captured.append(source)
                    child.stdin.write((json.dumps(dict(type=envelope['type'] + '-result', id=number, result=result)) + '\n').encode())
                    await child.stdin.drain()
            child.stdin.close()
            out, err = await asyncio.wait_for(child.communicate(), 10)
            self.assertEqual(child.returncode, 0, err.decode('utf-8', errors='replace')[-1200:] +
                             ' phase=' + receipt.get('phase', 'unknown'))
            self.assertFalse(out.strip())
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()
        self.assertEqual(len(captured), 2)
        self.assertEqual(len(exclusions), 1)
        self.assertEqual(len(set(documents)), 2)
        self.assertEqual(receipt['status'], 'passed', receipt)
        self.assertEqual(receipt['admissionCount'], 2)
        self.assertEqual(receipt['intakeStatus']['stored'], 2)
        self.assertIs(receipt['duplicateEventChecked'], True)
        self.assertEqual(receipt['excludedCount'], 1)
        self.assertEqual(receipt['parentRetainRequests'], 2)
        self.assertEqual(receipt['parentExcludeRequests'], 1)
        self.assertEqual(receipt['scriptedCalls'], 3)
        self.assertEqual(receipt['networkAttempts'], 0)
        self.assertEqual(receipt['realModelCalls'], 0)
        self.assertIs(receipt['temporaryDirectoryRemoved'], True)
        before = len(self.script.calls)
        duplicate = await gate.retain(captured[0])
        conflict = await gate.retain(replace(captured[0], version='changed-version'))
        mismatch = await gate.retain(replace(captured[0], source_client='codex'))
        self.assertEqual((duplicate['status'], conflict['status'], mismatch['status']), ('duplicate', 'conflict', 'blocked'))
        self.assertEqual(len(self.script.calls), before)
        self.assertEqual(self.script.calls, ['retain_extract_facts'] * 2)
        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank), 2)
        self.assertEqual(self.ledger.revision, 0)
        self.evidence.append(dict(scenario='M020', stage='sdk-owner-guarded-retain', synthetic=True,
            providers='scripted', engine='Hindsight 1.4.1', client=self.client, bank=self.bank, trace_mode='metadata',
            sdk=receipt, retained=2, readonly_sql_documents=2, duplicate=duplicate['status'],
            conflict=conflict['status'], source_mismatch=mismatch['status'], excluded=1, excluded_replay=True,
            excluded_derived=True, modelCalls=0, ledger_facts_promoted=0, erasure_performed=False))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(OwnerRetain(name) for name in loader.getTestCaseNames(OwnerRetain) if name in vars(OwnerRetain))


if __name__ == '__main__':
    import sys
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    options = parser.parse_args()
    OwnerRetain.package = options.package.resolve(strict=True)
    OwnerRetain.sdk = options.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(options.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(OwnerRetain, __doc__, metadata=True)
