"""M020. Actual Python and SDK host restarts automatically release consumed originals.

The parent never invokes preparation confirmation, outbox enqueue or delivery.
Independent child hosts execute the production runtime and real SDK controller.
Only language/vector responses and the trusted startup permission are scripted.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from uuid import uuid4
from .lifecycle_process import execution, executions

from . import pg_reprocess


class HostLifecycle(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M020_live_host_prompt_consumes_and_stores_without_recovery(self):
        root = self.database[0].parent / 'dsh-lifecycle-live'
        root.mkdir()
        checkout = root / 'checkout'
        checkout.mkdir()
        repo = Path(__file__).resolve().parents[1]
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        identity = await asyncio.create_subprocess_exec('node',
            str(repo / 'memory_guard/bridge/identity.mjs'), 'dsh', self.scope.project, str(checkout),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=repo, env=environment,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        stamp, error = await identity.communicate()
        self.assertEqual(identity.returncode, 0, error.decode('utf8', errors='replace'))
        config = dict(root=str(root), repo=str(repo), settings=self.database[1],
            bank=self.bank, guard=str(self.ledger.directory.parent.parent), stamp=stamp.decode().strip(),
            sdk=str(self.sdk), package=str(self.package))
        config_path = root / 'worker-config.json'
        config_path.write_text(json.dumps(config), encoding='utf8')
        try:
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
            self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank), 0)
            launch_nonce = str(uuid4())
            child = await asyncio.create_subprocess_exec(sys.executable, '-B', '-m',
                'tests_guard.dsh_lifecycle_worker', str(config_path), 'live', launch_nonce, cwd=repo, env=dict(os.environ),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            try:
                out, err = await asyncio.wait_for(child.communicate(), 180)
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.communicate()
            self.assertEqual(child.returncode, 0, err.decode('utf8', errors='replace')[-12000:] +
                             out.decode('utf8', errors='replace')[-4000:])
            value = json.loads((root / 'worker-live.json').read_text(encoding='utf8'))
            self.assertEqual(value['hostPid'], value['execution']['pid'])
            host_execution = execution(value['execution'], launch_nonce=launch_nonce, launcher_pid=child.pid,
                returncode=child.returncode, expected_exit=0, parent_pid=os.getpid(), allow_redirector=True)
            executions([host_execution], 1)
            executions([row['execution'] for row in value['results']], 1)
            self.assertEqual(value['phase'], 'live')
            self.assertEqual(value['extractionCalls'], ['retain_extract_facts'])
            self.assertEqual(value['ledgerRevision'], 0)
            self.assertEqual(value['realModelCalls'], 0)
            self.assertNotEqual(value['hostPid'], os.getpid())
            row, = value['results']
            self.assertEqual(row['nodeExit'], 0)
            self.assertEqual(row['ready']['recovery'], [])
            self.assertEqual(row['status']['publicReads'], 1)
            self.assertEqual(row['status']['stored'], 1)
            self.assertEqual(row['status']['intake']['prepared'], 1)
            self.assertEqual(row['status']['intake']['durableAccepted'], 1)
            self.assertEqual(row['status']['intake']['consumptionDurable'], 1)
            self.assertEqual(row['status']['intake']['stored'], 1)
            self.assertEqual(row['receipt']['networkAttempts'], 0)
            self.assertEqual(row['receipt']['realModelCalls'], 0)
            self.assertEqual(row['receipt']['scriptedCalls'], 1)
            self.assertEqual(len(row['receipt']['actualUserMessages']), 1)
            self.assertEqual(row['receipt']['streamErrors'], [])
            self.assertEqual(row['receipt'].get('memoryFailures', []), [])
            docs = await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1', self.bank)
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0]['original_text'], 'driver / version = LIVE52\nsynthetic / note = BLOCK52')
            self.assertEqual(self.script.calls, [])
            self.evidence.append(dict(scenario='M020', stage='dsh-live-host-real-pg', synthetic=True,
                providers='scripted', realModelCalls=0, result=value, launcherPid=child.pid,
                readonly_sql_documents=1, hostExecution=host_execution, nodeExecutions=[row['execution'] for row in value['results']], live_prompt_consumed=True, duplicate_request_extraction_calls=0,
                parent_manually_confirmed_or_enqueued_or_delivered=False, full_desktop_integration=False))
        finally:
            self.assertTrue(root.resolve().is_relative_to(self.database[0].parent.resolve()))
            shutil.rmtree(root)
            self.assertFalse(root.exists())

    async def test_M020_actual_host_startup_recovers_public_consumed_sdk_original(self):
        root = self.database[0].parent / 'dsh-lifecycle'
        root.mkdir()
        checkout = root / 'checkout'
        checkout.mkdir()
        repo = Path(__file__).resolve().parents[1]
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        identity = await asyncio.create_subprocess_exec('node',
            str(repo / 'memory_guard/bridge/identity.mjs'), 'dsh', self.scope.project, str(checkout),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=repo, env=environment,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        stamp, error = await identity.communicate()
        self.assertEqual(identity.returncode, 0, error.decode('utf8', errors='replace'))
        config = dict(root=str(root), repo=str(repo), settings=self.database[1],
            bank=self.bank, guard=str(self.ledger.directory.parent.parent), stamp=stamp.decode().strip(),
            sdk=str(self.sdk), package=str(self.package))
        config_path = root / 'worker-config.json'
        config_path.write_text(json.dumps(config), encoding='utf8')
        results = []

        async def documents():
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
            return await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1', self.bank)

        async def run_phase(phase):
            launch_nonce = str(uuid4())
            child = await asyncio.create_subprocess_exec(sys.executable, '-B', '-m',
                'tests_guard.dsh_lifecycle_worker', str(config_path), phase, launch_nonce, cwd=repo, env=dict(os.environ),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            try:
                out, err = await asyncio.wait_for(child.communicate(), 180)
            finally:
                if child.returncode is None:
                    child.kill(); await child.communicate()
            self.assertEqual(child.returncode, 0,
                'phase=' + phase + '\n' + err.decode('utf8', errors='replace')[-12000:] +
                '\n' + out.decode('utf8', errors='replace')[-4000:])
            value = json.loads((root / ('worker-' + phase + '.json')).read_text(encoding='utf8'))
            # Windows venv redirectors can launch the actual Python host under
            # another PID. Both the launcher and the host have exited here.
            self.assertIs(type(value['hostPid']), int)
            self.assertNotEqual(value['hostPid'], os.getpid())
            value['launcherPid'] = child.pid
            self.assertEqual(value['hostPid'], value['execution']['pid'])
            value['hostExecution'] = execution(value['execution'], launch_nonce=launch_nonce, launcher_pid=child.pid,
                returncode=child.returncode, expected_exit=0, parent_pid=os.getpid(), allow_redirector=True)
            executions([row['execution'] for row in value['results']], 4 if phase == 'prepare' else 1)
            self.assertEqual(value['phase'], phase)
            self.assertEqual(value['ledgerRevision'], 0)
            self.assertEqual(value['realModelCalls'], 0)
            for row in value['results']:
                self.assertIs(row['receipt']['actualCommands'], True)
                self.assertEqual(row['receipt']['networkAttempts'], 0)
                self.assertEqual(row['receipt']['realModelCalls'], 0)
                self.assertEqual(row['receipt']['streamErrors'], [])
                self.assertEqual(row['receipt'].get('memoryFailures', []), [])
            results.append(value)
            return value

        try:
            self.assertEqual(await documents(), [])
            prepared = await run_phase('prepare')
            self.assertEqual(len(prepared['results']), 4)
            self.assertEqual(prepared['extractionCalls'], [])
            self.assertEqual([row['nodeExit'] for row in prepared['results']], [81] * 4)
            for index, row in enumerate(prepared['results']):
                self.assertIs(row['checkpoint']['cleanupBypassed'], True)
                self.assertEqual(row['status']['intake']['durableAccepted'], 1)
                self.assertEqual(row['status']['intake']['prepared'], 1)
                self.assertEqual(row['receipt']['actualUserMessages'], [])
                self.assertEqual(row['ready']['status']['discovered'], index)
                self.assertEqual(row['ready']['status']['publicReads'], 0)
            self.assertEqual(await documents(), [])
            consumed = await run_phase('consume')
            self.assertEqual(consumed['extractionCalls'], [])
            self.assertEqual(consumed['results'][0]['nodeExit'], 82)
            self.assertEqual(consumed['results'][0]['receipt']['scriptedCalls'], 1)
            self.assertEqual(consumed['results'][0]['receipt']['queueFlushes'], 3)
            self.assertIs(consumed['results'][0]['checkpoint']['cleanupBypassed'], True)
            self.assertEqual(await documents(), [])
            denied = await run_phase('noauth')
            self.assertEqual(denied['extractionCalls'], [])
            self.assertEqual([row['status'] for row in denied['results'][0]['ready']['recovery']],
                             ['unauthorized'] * 4)
            self.assertEqual(denied['results'][0]['ready']['status']['publicReads'], 0)
            self.assertEqual(await documents(), [])
            recovered = await run_phase('recover')
            self.assertEqual(recovered['extractionCalls'], ['retain_extract_facts'])
            self.assertEqual([row['status'] for row in recovered['results'][0]['ready']['recovery']],
                             ['queued', 'retained', 'changed', 'removed'])
            self.assertEqual(recovered['results'][0]['ready']['status']['publicReads'], 4)
            self.assertEqual(recovered['results'][0]['ready']['status']['stored'], 1)
            rows = await documents()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]['original_text'], 'driver / version = CONSUMED52')
            replay = await run_phase('replay')
            self.assertEqual(replay['extractionCalls'], [])
            self.assertEqual([row['status'] for row in replay['results'][0]['ready']['recovery']],
                             ['queued', 'duplicate', 'changed', 'removed'])
            self.assertEqual(await documents(), rows)
            host_pids = [value['hostPid'] for value in results]
            node_pids = [row['receipt']['nodePid'] for value in results for row in value['results']]
            host_executions = executions([value['hostExecution'] for value in results], 5)
            node_executions = executions([row['execution'] for value in results for row in value['results']], 8)
            self.assertEqual(self.script.calls, [])
            self.evidence.append(dict(scenario='M020', stage='dsh-actual-host-startup-real-pg',
                synthetic=True, providers='scripted', realModelCalls=0, hostPids=host_pids, nodePids=node_pids,
                hostExecutions=host_executions, nodeExecutions=node_executions, phases=results, prepared=4, retained=1, readonly_sql_documents=1,
                host_and_sdk_restarted=True, startup_recovery_automatic=True,
                parent_manually_confirmed_or_enqueued_or_delivered=False,
                fresh_authorization_required=True, public_sdk_log_fold=True,
                queue_edits_via_actual_controller=True, queued_delivered=False,
                changed_delivered=False, removed_delivered=False, replay_extraction_calls=0,
                full_desktop_integration=False, arbitrary_crash_or_powerloss=False))
        finally:
            self.assertTrue(root.resolve().is_relative_to(self.database[0].parent.resolve()))
            shutil.rmtree(root)
            self.assertFalse(root.exists())


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(HostLifecycle(name)
        for name in loader.getTestCaseNames(HostLifecycle) if name in vars(HostLifecycle))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    args = parser.parse_args()
    HostLifecycle.package = args.package.resolve(strict=True)
    HostLifecycle.sdk = args.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(args.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(HostLifecycle, __doc__, metadata=True)
