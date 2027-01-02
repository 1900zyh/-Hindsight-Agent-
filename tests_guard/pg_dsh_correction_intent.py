"""Actual Cordis Loader and Node-owned Python worker with temporary Hindsight."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from . import pg_reprocess


class DshIntent(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M017_M020_async_intent_consumed_owner_correction_and_shared_reads(self):
        root = self.database[0].parent / 'loader-real-engine'
        root.mkdir()
        repository = Path(__file__).resolve().parents[1]
        config = root / 'trusted-worker-config.json'
        config.write_text(json.dumps(dict(pythonExecutable=sys.executable,
            workerFile=str(repository/('tests_guard/bounded_worker.py' if os.environ.get('MEMORY_GUARD_TEST_SOCKETPAIR') == 'bounded-v1' else 'memory_guard/dsh_worker.py')),
            bootstrap=str(repository / 'tests_guard/dsh_intent_engine.py'),
            repository=str(repository), label='real-temporary-hindsight-scripted-dependencies',
            options=dict(settings=self.database[1]))), encoding='utf8')
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        command = ['node', str(repository / 'tests_guard/dsh_loader_worker_sdk.mjs'),
            str(root), str(self.package), str(self.sdk), str(repository), self.bank, self.bank, str(config)]
        child = await asyncio.create_subprocess_exec(*command, cwd=repository, env=environment,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            out, error = await asyncio.wait_for(child.communicate(), 150)
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()
        self.assertEqual(child.returncode, 0, error.decode('utf8', errors='replace')[-12000:] +
                         out.decode('utf8', errors='replace')[-6000:])
        frames = [json.loads(line) for line in out.splitlines() if line.startswith(b'{')]
        done = [frame for frame in frames if frame.get('type') == 'done']
        self.assertEqual(len(done), 1)
        receipt = done[0]['receipt']
        self.assertEqual(receipt['status'], 'passed')
        self.assertEqual(receipt['currentInputValues'], ['6', '7'])
        self.assertEqual(receipt['sharedProjectWorkers'], 1)
        self.assertEqual(receipt['pendingReadPairs'], 0)
        self.assertEqual(receipt['realModelCalls'], 0)
        self.assertEqual(receipt['networkAttempts'], 0)
        for flag in ('existingContextReused', 'pythonWorker', 'sameController',
                     'timeoutClosedAndOwnerReauthorized', 'unloadRetiredRecall',
                     'pluginReloadPreservedWorkerAndCorrection', 'workerClosed',
                     'busyAgentUnloadRevokedBeforeMaintenanceCompleted', 'busyAgentNextStepRetiredRecall'):
            self.assertIs(receipt[flag], True, flag)
        for flag in ('storageStandin', 'formalDesktopLoaded', 'pluginCreatedContext', 'pluginCreatedOwner'):
            self.assertIs(receipt[flag], False, flag)
        engine = json.loads((root / 'actual-worker/engine-result.json').read_text(encoding='utf8'))
        # Windows venv launchers can own the actual interpreter process.
        # Preserve both observed IDs and require that exact direct parent.
        if os.name == 'nt' and engine['pid'] != receipt['sharedWorkerPid']:
            self.assertEqual(engine['parent_pid'], receipt['sharedWorkerPid'])
        else:
            self.assertEqual(engine['pid'], receipt['sharedWorkerPid'])
        self.assertNotEqual(engine['pid'], os.getpid())
        self.assertEqual(engine['engine_type'], 'MemoryEngine')
        self.assertIs(engine['engine_initialized'], True)
        self.assertEqual(engine['ledger_revision'], 4)
        self.assertEqual(engine['current']['value'], '7')
        self.assertEqual(engine['current']['status'], 'verified')
        self.assertTrue(all(set(row)=={'original','claim'} for row in engine['reviews']))
        self.assertTrue(any('记错' in row['original'] for row in engine['reviews']))
        self.assertEqual(engine['current']['kind'],'user')
        self.assertTrue(all(ref.startswith('user-turn-') for ref in engine['current']['evidence']))

        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
        documents = await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1', self.bank)
        self.assertCountEqual([row['original_text'] for row in documents],
            ['driver / version = 6', 'driver / version = 6', '之前driver版本记错了，正确是7。'])
        retained = [row for row in engine['storage_trace']
                    if row['operation'] == 'observe' and row['status'] == 'retained']
        self.assertEqual(len(retained), 3)
        self.assertEqual({row['document_id'] for row in retained}, {row['id'] for row in documents})
        self.assertTrue(all(row['trace_mode'] == 'metadata' for row in retained))
        self.assertEqual(engine['extraction_calls'], ['retain_extract_facts'] * 3)
        units = await self.db.fetch('''SELECT u.id::text,u.document_id,u.text,u.fact_type,
            d.original_text,d.retain_params->'metadata' AS metadata FROM memory_units u JOIN documents d
            ON u.bank_id=d.bank_id AND u.document_id=d.id WHERE u.bank_id=$1''', self.bank)
        self.assertEqual(len(units), 3)
        self.assertEqual({row['document_id'] for row in units}, {row['id'] for row in documents})
        for row in units:
            self.assertEqual(row['fact_type'], 'world')
            self.assertIn(row['original_text'], row['text'])
            metadata = json.loads(row['metadata']) if isinstance(row['metadata'], str) else row['metadata']
            self.assertEqual(metadata['client'], 'dsh')
            self.assertEqual(metadata['project'], self.bank)
            self.assertTrue(metadata['revision'])
        self.assertEqual(await self.db.fetchval(
            "SELECT count(*) FROM async_operations WHERE bank_id=$1 AND status<>'completed'", self.bank), 0)
        self.assertEqual(self.script.calls, [])
        self.evidence.append(dict(scenario='M017', stage='dsh-async-intent-node-python-real-engine',
            synthetic=True, providers='scripted', realModelCalls=0, receipt=receipt, engine=engine,
            readonly_sql_documents=len(documents), readonly_sql_linked_facts=len(units),
            formal_desktop_integration=False,
            model_accuracy_established=False))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(DshIntent(name) for name in loader.getTestCaseNames(DshIntent)
                             if name in vars(DshIntent))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    args = parser.parse_args()
    DshIntent.package, DshIntent.sdk = args.package.resolve(strict=True), args.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(args.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(DshIntent, __doc__, metadata=True)
