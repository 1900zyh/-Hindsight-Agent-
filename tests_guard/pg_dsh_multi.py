"""M015/M020. Two real sessions use one staged public DSH controller.

Separate fixed projects and banks retain originals in a disposable real engine.
The parent dispatches storage RPCs and independently reads the resulting SQL.
Language, vectors, current owner and permission are synthetic fixtures.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4
import unittest

from memory_guard import Ledger, Scope
from memory_guard.dsh_storage import DshHostStorage
from memory_guard.hindsight import HindsightSources
from . import pg_reprocess


class DshMulti(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M015_M020_same_controller_sessions_keep_preparation_cancel_and_unload_isolated(self):
        root = self.database[0].parent / 'dsh-multi'
        root.mkdir()
        repo = Path(__file__).resolve().parents[1]
        projects = dict(a=self.scope.project, b=str(uuid4()))
        banks = dict(a=self.bank, b=projects['b'])
        environment = {key: value for key, value in os.environ.items()
            if key.upper() in {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        environment.update({key: str(root) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR')})
        storages, ledgers, traces = {}, {}, []
        current_permission = dict(a=True, b=True)
        child = None
        try:
            for slot in ('a', 'b'):
                cwd = root / ('checkout-' + slot)
                cwd.mkdir()
                identity = await asyncio.create_subprocess_exec('node',
                    str(repo / 'memory_guard/bridge/identity.mjs'), 'dsh', projects[slot], str(cwd),
                    cwd=repo, env=environment, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                stamp, error = await identity.communicate()
                self.assertEqual(identity.returncode, 0, error.decode('utf8', errors='replace'))
                scope = Scope('dsh', projects[slot])
                ledger = ledgers[slot] = Ledger(self.ledger.directory.parent.parent, scope, create=True)
                sources = HindsightSources(self.engine, self.request, scope, banks[slot])
                storages[slot] = DshHostStorage(ledger, sources, bank_id=banks[slot],
                    scope_identity=stamp.decode().strip(),
                    is_authorized=lambda admission, bound_slot=slot: current_permission[bound_slot])
            child = await asyncio.create_subprocess_exec('node', str(Path(__file__).with_name('dsh_multi_sdk.mjs')),
                str(root), str(self.package), str(self.sdk), str(repo), projects['a'], projects['b'],
                cwd=repo, env=environment, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            last = 0
            async with asyncio.timeout(150):
                while True:
                    raw = await child.stdout.readline()
                    self.assertTrue(raw, 'SDK multi-session process ended before terminal receipt')
                    message = json.loads(raw)
                    if message['type'] == 'done':
                        receipt = message['receipt']
                        break
                    self.assertEqual(message['type'], 'storage')
                    self.assertIs(type(message['id']), int)
                    self.assertEqual(message['id'], last + 1)
                    last = message['id']
                    slot, operation, payload = message['slot'], message['operation'], message['payload']
                    self.assertIn(slot, storages)
                    self.assertIn(operation, ('pending', 'prepare', 'observe', 'excluded', 'status', 'control'))
                    if operation == 'prepare':
                        self.assertEqual(payload['source']['project'], projects[slot])
                        line = payload['source']['text']
                        if line not in self.script.lines:
                            self.script.lines.append(line)
                    if operation == 'control':
                        self.assertEqual(slot, 'a')
                        self.assertIn(payload['action'], ('revoke', 'grant'))
                        current_permission[slot] = payload['action'] == 'grant'
                        result = dict(authorized=current_permission[slot])
                        if not current_permission[slot]:
                            self.assertEqual(storages['a'].outbox.status()['stored'], 1)
                            denied = await storages['a'].dispatch('pending', {},
                                recheck=lambda: current_permission['a'])
                            self.assertEqual(denied['status'], 'blocked')
                            result['parent_denied_after_revocation'] = True
                    else:
                        result = await storages[slot].dispatch(operation, payload,
                            recheck=lambda bound_slot=slot: current_permission[bound_slot])
                    self.assertNotEqual(result.get('status'), 'blocked', (slot, operation, result))
                    traces.append(dict(slot=slot, operation=operation, result=result,
                        requestId=payload.get('admission', {}).get('request_id')))
                    child.stdin.write((json.dumps(dict(type='storage-result', id=last, result=result)) + '\n').encode())
                    await child.stdin.drain()
            child.stdin.close()
            out, err = await asyncio.wait_for(child.communicate(), 15)
            self.assertEqual(child.returncode, 0, err.decode('utf8', errors='replace')[-10000:] +
                '\n' + json.dumps(receipt, ensure_ascii=False)[-5000:])
            self.assertFalse(out.strip())
            self.assertEqual(receipt['status'], 'passed')
            self.assertIs(receipt['actualCommands'], True)
            self.assertIs(receipt['sameController'], True)
            self.assertIs(receipt['controllerUnloadBlockedRecoveryAndRead'], True)
            self.assertEqual(receipt['controllerUnloadRejectedCallsAddedRpc'], 0)
            self.assertEqual(receipt['scriptedCalls'], 9)
            self.assertEqual(receipt['networkAttempts'], 0)
            self.assertEqual(receipt['realModelCalls'], 0)
            initial, cancelled, revoked, disposed, unloaded = (receipt['stages'][name] for name in
                ('initial', 'cancelled', 'revoked', 'agentDisposed', 'controllerUnloaded'))
            self.assertEqual([initial[slot]['stored'] for slot in ('a', 'b')], [1, 1])
            self.assertEqual([cancelled[slot]['stored'] for slot in ('a', 'b')], [1, 2])
            self.assertEqual([revoked[slot]['stored'] for slot in ('a', 'b')], [1, 3])
            self.assertEqual([disposed[slot]['stored'] for slot in ('a', 'b')], [1, 4])
            self.assertEqual([unloaded[slot]['stored'] for slot in ('a', 'b')], [0, 4])
            self.assertEqual(cancelled['a']['intake']['cancelled'], 1)
            self.assertEqual(disposed['a']['state'], 'revoked')
            self.assertIs(disposed['a']['intake']['disposed'], True)
            self.assertEqual(disposed['b']['state'], 'running')
            self.assertIs(disposed['b']['intake']['disposed'], False)
            self.assertTrue(all(unloaded[slot]['intake']['disposed'] is True for slot in ('a', 'b')))
            self.assertTrue(all(unloaded[slot]['intake']['controllerBound'] is False for slot in ('a', 'b')))
            self.assertTrue(all(unloaded[slot]['state'] == 'revoked' for slot in ('a', 'b')))
            self.assertEqual(unloaded['b']['intake']['errors'], [])
            self.assertEqual(receipt['memoryFailures']['b'], [])
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
            expected = dict(a=['driver / version = A54'], b=[
                'driver / version = B54', 'driver / version = NEXTB54', 'driver / version = REVOKEB54',
                'driver / version = DISPOSEDB54'])
            for slot in ('a', 'b'):
                rows = await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1', banks[slot])
                self.assertCountEqual([row['original_text'] for row in rows], expected[slot])
                self.assertEqual(storages[slot].outbox.status()['stored'], len(expected[slot]))
                self.assertEqual(ledgers[slot].revision, 0)
                log = receipt['publicLogs'][slot]
                self.assertEqual(log['inheritedEventCount'], 0)
                self.assertEqual(log['actualRequests'], ['shared54', 'cancel54', 'revoke54'] if slot == 'a' else
                                 ['shared54', 'cancel54', 'revoke54', 'disposed54', 'unload54'])
                self.assertGreater(log['events'], 0)
                self.assertTrue(all(row['state'] == 'consumed' for row in log['preparedStates']))
            self.assertNotEqual(receipt['publicLogs']['a']['sessionId'], receipt['publicLogs']['b']['sessionId'])
            self.assertIn(receipt['publicLogs']['a']['sessionId'], receipt['agentDisposedEvents'])
            replacement = receipt['publicLogs']['aReplacement']
            self.assertEqual(replacement['actualRequests'], ['unload54'])
            self.assertNotEqual(replacement['sessionId'], receipt['publicLogs']['a']['sessionId'])
            self.assertEqual([row['state'] for row in replacement['preparedStates']], ['consumed'])
            events = receipt['actualUsers']
            self.assertEqual(len(events), 9)
            self.assertEqual(len({row['messageId'] for row in events}), 9)
            self.assertEqual(len({row['sessionId'] for row in events}), 3)
            for name in ('a', 'b', 'aReplacement'):
                log = receipt['publicLogs'][name]
                self.assertEqual([row['requestId'] for row in events if row['sessionId'] == log['sessionId']],
                                 log['actualRequests'])
            observed = [row for row in traces if row['operation'] == 'observe']
            self.assertEqual(len([row for row in observed if row['slot'] == 'a']), 1)
            self.assertEqual(len([row for row in observed if row['slot'] == 'b']), 4)
            self.assertEqual(self.script.calls, ['retain_extract_facts'] * 5)
            controls = [row for row in traces if row['operation'] == 'control']
            self.assertEqual([row['result']['authorized'] for row in controls], [False, True])
            self.assertIs(controls[0]['result']['parent_denied_after_revocation'], True)
            self.evidence.append(dict(scenario='M020', stage='shared-dsh-controller-multisession-real-pg',
                synthetic=True, providers='scripted', realModelCalls=0, sdk=receipt, storage=traces,
                projects=projects, banks=banks, same_controller=True, retained=5,
                readonly_sql_documents=5, explicit_session_cancellation=True,
                cancelled_original_retained=False, unloaded_original_retained=False,
                revoked_original_retained=False, controlled_fresh_permission=True,
                real_agent_disposed=True, real_controller_unloaded=True,
                replacement_primary_session_registered=True, parent_live_recheck=True,
                second_session_survived_cancel_revoke_and_agent_disposal=True, independent_project_ledger=True,
                parent_direct_admit_or_session_event=False, formal_desktop_integration=False,
                two_session_task_resume_verified=False))
        finally:
            if child is not None and child.returncode is None:
                child.kill()
                await child.communicate()
            self.assertTrue(root.resolve().is_relative_to(self.database[0].parent.resolve()))
            shutil.rmtree(root)
            self.assertFalse(root.exists())


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(DshMulti(name) for name in loader.getTestCaseNames(DshMulti) if name in vars(DshMulti))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    args = parser.parse_args()
    DshMulti.package, DshMulti.sdk = args.package.resolve(strict=True), args.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(args.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(DshMulti, __doc__, metadata=True)
