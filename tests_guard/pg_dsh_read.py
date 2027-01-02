"""M017/M020. Non-test SDK composition reads a real local correction next turn.

The isolated Python worker owns its engine, ledger and host. The parent only
starts that process and independently checks the disposable database. Language,
vector replies and the trusted semantic review are synthetic and explicitly set.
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

from . import pg_reprocess


class DshRead(pg_reprocess.Reprocess):
    client = 'dsh'
    sdk = package = None
    evidence = []

    async def test_M017_M020_real_sdk_helper_natural_correction_changes_next_actual_model_input(self):
        root = self.database[0].parent / 'dsh-host-reads'
        root.mkdir()
        checkout = root / 'checkout'
        checkout.mkdir()
        repo = Path(__file__).resolve().parents[1]
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        identity = await asyncio.create_subprocess_exec('node',
            str(repo / 'memory_guard/bridge/identity.mjs'), 'dsh', self.scope.project, str(checkout),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, cwd=repo, env=environment,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        stamp, error = await identity.communicate()
        self.assertEqual(identity.returncode, 0, error.decode('utf8', errors='replace'))
        config = dict(root=str(root), repo=str(repo), settings=self.database[1], bank=self.bank,
            guard=str(self.ledger.directory.parent.parent), stamp=stamp.decode().strip(),
            sdk=str(self.sdk), package=str(self.package))
        config_path = root / 'read-worker-config.json'
        config_path.write_text(json.dumps(config), encoding='utf8')
        try:
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
            self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1', self.bank), 0)
            child = await asyncio.create_subprocess_exec(sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.dsh_read_worker', str(config_path), cwd=repo, env=dict(os.environ),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            try:
                out, err = await asyncio.wait_for(child.communicate(), 180)
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.communicate()
            self.assertEqual(child.returncode, 0, err.decode('utf8', errors='replace')[-16000:] +
                             out.decode('utf8', errors='replace')[-4000:])
            result = json.loads((root / 'read-worker-result.json').read_text(encoding='utf8'))
            self.assertNotEqual(result['host_pid'], os.getpid())
            self.assertEqual(result['ledger_revision'], 2)
            self.assertEqual(result['current']['status'], 'verified')
            self.assertEqual(result['current']['value'], '7')
            self.assertEqual(result['real_model_calls'], 0)
            self.assertIs(result['parent_manually_recorded_correction'], False)
            self.assertIs(result['parent_manually_qualified'], False)
            self.assertIs(result['explicit_flush_before_questions'], False)
            self.assertEqual(result['extraction_calls'], ['retain_extract_facts'] * 2)
            self.assertEqual(result['extraction_progress'], dict(started=2, finished=2))
            live, restart = result['phases']
            self.assertEqual(live['extraction_before_release'], dict(started=1, finished=0))
            self.assertEqual(live['captured_model_calls_before_remote_release'], 4)
            self.assertEqual(live['ready']['recovery'], [])
            self.assertEqual(live['ledger_revision'], 2)
            self.assertEqual(restart['ledger_revision'], 2)
            self.assertEqual(restart['extraction_calls'], live['extraction_calls'])
            self.assertEqual(len(live['sdk']['calls']), 4)
            self.assertEqual(len(restart['sdk']['calls']), 1)
            self.assertEqual(live['sdk']['primarySessionId'], restart['sdk']['primarySessionId'])
            self.assertNotEqual(live['sdk']['pid'], restart['sdk']['pid'])
            query_inputs = []
            for phase in result['phases']:
                sdk = phase['sdk']
                self.assertEqual(phase['node_exit'], 0)
                self.assertEqual(sdk['networkAttempts'], 0)
                self.assertEqual(sdk['realModelCalls'], 0)
                self.assertEqual(sdk['streamErrors'], [])
                self.assertEqual(sdk['memoryFailures'], [])
                self.assertIs(phase['public_log']['publicPersistenceRead'], True)
                self.assertEqual(phase['public_log']['sessionId'], sdk['primarySessionId'])
                self.assertEqual(phase['public_log']['inheritedEventCount'], 0)
                self.assertGreater(phase['public_log']['eventCount'], 0)
            self.assertEqual(live['public_log']['ownerRequestIds'],
                             ['first53', 'query653', 'correct53', 'query753'])
            self.assertEqual(restart['public_log']['ownerRequestIds'],
                             ['first53', 'query653', 'correct53', 'query753', 'restart-query53'])
            trace = result['read_trace']
            self.assertEqual([item['operation'] for item in trace], ['context', 'revision'] * 5)
            for index in range(0, len(trace), 2):
                context, revision = trace[index:index + 2]
                self.assertEqual(context['scope'], revision['scope'])
                self.assertEqual(context['phase'], revision['phase'])
                self.assertEqual(context['result']['revision'], revision['result']['revision'])
                self.assertEqual(revision['result']['context'], '')
            self.assertTrue(all(item['extraction_progress']['finished'] == 0 for item in trace
                                if item['phase'] == 'live'))
            for phase in result['phases']:
                sdk = phase['sdk']
                self.assertEqual(sdk['sdk']['controllerSourceSha256'],
                                 '4f717863f9ec0a3d0350bd62591cb3b2564d55673ff3c3ec52b655b38899a9c3')
                self.assertEqual(sdk['sdk']['versions']['cordis'], '4.3.0')
                for messages in sdk['calls']:
                    latest = next(row for row in reversed(messages) if row.get('source', {}).get('kind') == 'user')
                    request = latest['source']['rpcId']
                    if request not in ('query653', 'query753', 'restart-query53'):
                        continue
                    memory_messages = [row for row in messages if row.get('source', {}).get('kind') == 'plugin:hindsight']
                    injections = [row for row in memory_messages if row['source'].get('form') == 'recall']
                    retired = [row for row in memory_messages if row['source'].get('form') == 'retired-recall']
                    self.assertEqual(len(memory_messages), len(injections) + len(retired))
                    for placeholder in retired:
                        self.assertEqual(placeholder['content'],
                            [dict(type='text', text='此前召回上下文已停用。')])
                    self.assertEqual(len(injections), 1)
                    injected, = injections
                    self.assertEqual(injected['source']['form'], 'recall')
                    self.assertGreater(messages.index(injected), messages.index(latest))
                    content = injected['content'][0]['text']
                    records = [json.loads(line) for line in content.splitlines() if line.startswith('{')]
                    rows = [row for row in records if row.get('对象') == 'driver / version']
                    self.assertEqual(len(rows), 1, content)
                    current, = rows
                    expected = '6' if request == 'query653' else '7'
                    self.assertEqual(current['值'], expected, content)
                    self.assertEqual(current['状态'], '已核验')
                    self.assertTrue(current['依据'])
                    query_inputs.append(dict(request=request, injected=content, value=current['值'],
                                             sources=current['依据'], messages=messages))
            self.assertEqual([row['value'] for row in query_inputs], ['6', '7', '7'])
            self.assertNotEqual(query_inputs[0]['sources'], query_inputs[1]['sources'])
            self.assertEqual(query_inputs[1]['sources'], query_inputs[2]['sources'])
            documents = await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1', self.bank)
            self.assertEqual(len(documents), 2)
            self.assertCountEqual([row['original_text'] for row in documents],
                                 ['driver 当前版本是6。', '之前driver版本记错了，正确是7。'])
            self.assertEqual(self.script.calls, [])
            self.evidence.append(dict(scenario='M017', stage='dsh-composed-host-read-correction-real-pg',
                synthetic=True, providers='scripted', realModelCalls=0, result=result, model_inputs=query_inputs,
                actual_helper='memory_guard.bridge.dsh_sdk_host', actual_host_runtime=True,
                same_runtime_natural_correction=True, restart_same_session=True,
                explicit_flush_before_questions=False, readonly_sql_documents=2,
                model_accuracy_established=False, formal_desktop_integration=False))
        finally:
            self.assertTrue(root.resolve().is_relative_to(self.database[0].parent.resolve()))
            shutil.rmtree(root)
            self.assertFalse(root.exists())


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(DshRead(name) for name in loader.getTestCaseNames(DshRead) if name in vars(DshRead))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    parser.add_argument('--package', required=True, type=Path)
    parser.add_argument('--dsh-sdk-root', required=True, type=Path)
    args = parser.parse_args()
    DshRead.package, DshRead.sdk = args.package.resolve(strict=True), args.dsh_sdk_root.resolve(strict=True)
    sys.argv = [sys.argv[0], '--pg-bin', str(args.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(DshRead, __doc__, metadata=True)
