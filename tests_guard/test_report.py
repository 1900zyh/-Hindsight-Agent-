"""A noisy result still needs an explicit, distinct successful test ID."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from tests_guard import codex_wire as wire

from tests_guard.report import (codex_boundary, codex_native_cancel, dsh_steps, run_suites, suite,
                                task_selection_sdk, validate_task_selection_receipt, owner_task_card_sdk, validate_task_card_receipt)


class CodexBoundary(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='guard-report-unit-')
        self.addCleanup(folder.cleanup)
        self.executable = Path(folder.name) / 'codex-fixture'
        self.executable.write_bytes(b'non-executable CLI fixture')
        self.digest = wire.executable_sha256(self.executable)

    def test_native_receipt_requires_clean_resume_and_evidence_loss(self):
        root = Path('.').resolve()
        outputs = dict(initial=['6'], freshCorrection=['7'], resumedCorrection=['7'], legacyCorrection=['7'],
                       unavailable=['unavailable'], resumedRemoval=['unknown'], freshRemoval=['unknown'],
                       legacyRemoval=['unknown'])
        valid = dict(cli='0.177.4', package='0.10.1', provider='loopback-forwarder-and-stub', requests=9, turnsVerified=8,
                     modelCalls=0, outputs=outputs, userAndAssistantHistoryPreserved=True, legacyReceiptMatched=True,
                     cli_sha256=self.digest, cli_verified=True, cli_binary_unchanged=True,
                     expected_cli_version=wire.VERSION, expected_cli_sha256=None, sha256_pinned=False)
        with (patch('tests_guard.report.suite') as groups_mock, patch('tests_guard.report.subprocess.run') as run,
              patch('tests_guard.codex_wire.run', return_value='codex-cli ' + wire.VERSION),
              patch('tests_guard.report.codex_native_child', return_value={'count': 2}) as native_child,
              patch('tests_guard.report.codex_native_cancel', return_value={'count': 1}) as native_cancel,
              redirect_stdout(StringIO())):
            run.return_value.stdout = json.dumps(valid)
            groups = run_suites(root, root, skip_m099=True, codex_cli=self.executable)
            result = groups['codex_boundary']
            native_child.assert_called_once()
            self.assertEqual(native_child.call_args.args[:2], (self.executable, root))
            self.assertEqual(groups['codex_native_child'], {'count': 2})
            native_cancel.assert_called_once()
            self.assertEqual(native_cancel.call_args.args[:2], (self.executable, root))
            self.assertEqual(native_cancel.call_args.args[2], native_child.call_args.args[2])
            self.assertIsNone(native_cancel.call_args.args[3])
            self.assertEqual(groups['codex_native_cancel'], {'count': 1})
            simultaneous, = [call for call in groups_mock.call_args_list if call.args[0] == 'pg_codex_simultaneous']
            self.assertIn('tests_guard.pg_codex_simultaneous', simultaneous.args[1])
            self.assertEqual(simultaneous.args[1][simultaneous.args[1].index('--codex-cli') + 1], str(self.executable))
            application,=[call for call in groups_mock.call_args_list if call.args[0]=='pg_codex_app_restart']
            self.assertIn('tests_guard.pg_codex_app_restart',application.args[1])
            self.assertEqual(application.args[1][application.args[1].index('--codex-cli')+1],str(self.executable))
            abrupt,=[call for call in groups_mock.call_args_list if call.args[0]=='pg_codex_app_abrupt']
            self.assertIn('tests_guard.pg_codex_app_restart',abrupt.args[1])
            self.assertIn('--abrupt-prepare',abrupt.args[1])
            interrupted,=[call for call in groups_mock.call_args_list if call.args[0]=='pg_codex_interrupted']
            self.assertIn('tests_guard.pg_codex_interrupted',interrupted.args[1])
            self.assertNotIn('--abrupt-prepare',interrupted.args[1])
            server,=[call for call in groups_mock.call_args_list if call.args[0]=='pg_codex_server_restart']
            self.assertIn('tests_guard.pg_codex_server_restart',server.args[1])
            self.assertNotIn('--abrupt-prepare',server.args[1])
            self.assertEqual(server.args[1][server.args[1].index('--codex-cli')+1],str(self.executable))
            self.assertEqual(server.args[1][server.args[1].index('--package')+1],str(root))
            self.assertEqual(server.args[1][server.args[1].index('--repository')+1],str(root))
            self.assertIn('pg_codex_server_restart',groups)
            fork,=[call for call in groups_mock.call_args_list if call.args[0]=='pg_codex_fork']
            self.assertIn('tests_guard.pg_codex_fork',fork.args[1])
            self.assertNotIn('--abrupt-prepare',fork.args[1])
            self.assertNotIn('--dsh-sdk-root',fork.args[1])
            self.assertEqual(fork.args[1][fork.args[1].index('--codex-cli')+1],str(self.executable))
            self.assertEqual(fork.args[1][fork.args[1].index('--package')+1],str(root))
            self.assertIn('pg_codex_fork',groups)
            self.assertIn('tests_guard/test_codex_reference.mjs',
                          next(c.args[1] for c in groups_mock.call_args_list if c.args[0] == 'node'))
            self.assertEqual(result['count'], len(set(result['tests'])))
            self.assertEqual(result['count'], 8)
            self.assertTrue(result['diagnostics'][0]['synthetic'])
            self.assertEqual(run.call_args.args[0][-3:], ['tests_guard.codex_boundary', '--codex', str(self.executable)])
            for change in (dict(outputs=dict(outputs, resumedCorrection=['6', '7'])),
                           dict(outputs=dict(outputs, legacyRemoval=['7'])), dict(legacyReceiptMatched=False),
                           dict(userAndAssistantHistoryPreserved=False), dict(requests=8), dict(modelCalls=1),
                           dict(turnsVerified=7), dict(turnsVerified=8.0), dict(turnsVerified=None),
                           dict(requests=9.0), dict(modelCalls=False), dict(cli='old'), dict(package='unverified'),
                           dict(cli_sha256='0' * 64), dict(cli_sha256=None), dict(cli_verified=False),
                           dict(cli_verified=1), dict(cli_binary_unchanged=False), dict(cli_binary_unchanged=1),
                           dict(expected_cli_version='0.180.0'), dict(expected_cli_sha256=self.digest),
                           dict(sha256_pinned=True), dict(sha256_pinned=0)):
                run.return_value.stdout = json.dumps(dict(valid, **change))
                with self.assertRaisesRegex(ValueError, 'Codex'):
                    codex_boundary(self.executable, {})

    def test_failed_native_process_preserves_original_stdout_and_raises(self):
        from tests_guard.report import _codex_boundary
        for output in ('{"error": "ValueError"}\n', b'{"error": "ValueError"}\n'):
            error = subprocess.CalledProcessError(1, ['synthetic-codex-boundary'], output=output)
            captured = StringIO()
            with patch('tests_guard.report.subprocess.run', side_effect=error), redirect_stderr(captured):
                with self.assertRaises(subprocess.CalledProcessError) as raised:
                    _codex_boundary(self.executable, {}, wire.CLIIdentity(), None)
            self.assertIs(raised.exception, error)
            self.assertEqual(captured.getvalue(), '{"error": "ValueError"}\n')

    def test_failed_native_process_without_stdout_does_not_invent_a_receipt(self):
        from tests_guard.report import _codex_boundary
        error = subprocess.CalledProcessError(1, ['synthetic-codex-boundary'])
        captured = StringIO()
        with patch('tests_guard.report.subprocess.run', side_effect=error), redirect_stderr(captured):
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                _codex_boundary(self.executable, {}, wire.CLIIdentity(), None)
        self.assertIs(raised.exception, error)
        self.assertEqual(captured.getvalue(), '')


class NativeCancelReport(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='guard-cancel-unit-')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cli = self.root / 'codex-fixture'
        self.cli.write_bytes(b'non-executable cancellation CLI fixture')
        self.digest = wire.executable_sha256(self.cli)

    def receipt(self, version=wire.VERSION):
        identity = wire.CLIIdentity(version, self.digest)
        return dict(status='passed', actualCLI=True, actualOfficialNodeHooks=True, actualPrivateIPC=True,
            actualLocalStores=True, nativeInterrupted=True, preparedBeforeInterrupt=True, beforeReadBlocked=True,
            signalAcknowledged=True, hostCancelCalled=False, hostCancelCalls=0, qualificationCalls=1, engineCalls=0,
            realModelCalls=0, cliExitCode=1, operations=['prepare', 'readTranscript', 'foldTranscript', 'qualify'],
            folds=[dict(state='consumed', terminal_kind='turn_aborted', terminal_reason='interrupted')],
            currentStoragePermissionRevoked=True, qualifiedOriginals=0,
            storageResults=[dict(operation='prepare', status='prepared', qualified=False),
                            dict(operation='qualify', status='blocked', qualified=False)],
            host=dict(recoverRejected=True, readBlocked=True), ledger=dict(value='6', revision=1),
            nativeUserOrdinal=1, nativeNoticeOrdinal=2, nativeAbortOrdinal=3,
            native_interruption=dict(format='codex-native-interruption-v1',
                user=dict(ordinal=1, type='event_msg', payload_type='item_completed',
                          item_type='UserMessage', turn_id='synthetic-turn'),
                notice=dict(ordinal=2, type='response_item', content_item_kinds=['generic.turn_aborted']),
                abort=dict(ordinal=3, type='event_msg', payload_type='turn_aborted', reason='interrupted',
                           turn_id='synthetic-turn', root_turn_id='synthetic-turn')),
            cli=wire.identity_receipt(identity, identity), automaticRecoveryEstablished=False, formalDeployment=False)

    def test_one_native_interrupt_group_is_bound_to_the_explicit_cli(self):
        for expected in (None, wire.CLIIdentity('0.180.0-alpha.5.1', self.digest)):
            version = expected.version if expected else wire.VERSION
            with (self.subTest(expected=expected), patch('tests_guard.codex_native_cancel.run_native_cancel',
                    new_callable=AsyncMock, return_value=self.receipt(version)) as run, redirect_stdout(StringIO())):
                result = codex_native_cancel(self.cli, self.root, {'SYNTHETIC': '1'}, expected)
            run.assert_awaited_once()
            arguments = run.await_args.kwargs
            self.assertEqual(arguments['cli'], self.cli)
            self.assertEqual(arguments['package'], self.root)
            self.assertEqual(arguments['repository'], Path(__file__).resolve().parents[1])
            self.assertEqual(arguments['expected_cli_version'], version)
            self.assertEqual(arguments['expected_cli_sha256'], self.digest)
            self.assertTrue(Path(arguments['output_root']).name.startswith('gnc-'))
            self.assertFalse(Path(arguments['output_root']).exists())
            self.assertEqual(result['count'], 1)
            self.assertEqual(len(result['tests']), 1)
            row, = result['diagnostics']
            self.assertEqual(row['stage'], 'codex-native-interrupt-review')
            self.assertIs(row['synthetic'], True)
            self.assertIs(row['formal_deployment'], False)
            self.assertIs(row['automaticRecoveryEstablished'], False)

    def test_native_scope_identity_and_interruption_failures_are_not_counted(self):
        for change in (dict(automaticRecoveryEstablished=True), dict(automaticRecoveryEstablished=0),
                dict(formalDeployment=True), dict(formalDeployment=0), dict(nativeInterrupted=False),
                dict(realModelCalls=1), dict(ledger=dict(value='7', revision=2)), dict(cli=None),
                dict(cli=dict(self.receipt()['cli'], cli_sha256='0' * 64)),
                dict(cli=dict(self.receipt()['cli'], cli_verified=1)),
                dict(cli=dict(self.receipt()['cli'], cli='0.1.0'))):
            with (self.subTest(change=change), patch('tests_guard.codex_native_cancel.run_native_cancel',
                    new_callable=AsyncMock, return_value=dict(self.receipt(), **change)),
                    self.assertRaises(ValueError), redirect_stdout(StringIO())):
                codex_native_cancel(self.cli, self.root, {})

    def test_failed_native_interrupt_propagates_and_cleans_temporary_profile(self):
        error = RuntimeError('synthetic native interruption failure')
        with (patch('tests_guard.codex_native_cancel.run_native_cancel', new_callable=AsyncMock,
                side_effect=error) as run, self.assertRaises(RuntimeError) as raised):
            codex_native_cancel(self.cli, self.root, {})
        self.assertIs(raised.exception, error)
        self.assertFalse(Path(run.await_args.kwargs['output_root']).exists())


class DshSteps(unittest.TestCase):
    samples = [dict(scenario=name, stale=False, modelCalls=2, toolCalls=1, before='driver / version = 6', after=after)
               for name, after in [('correction', 'driver / version = 7'), ('read-failure',
                   '本端项目记忆查询失败。请告知用户本端读取受限，当前状态待核验。请勿用旧记录或其他客户端的数据推断现状或执行任务。')]]

    def output(self, samples):
        return subprocess.CompletedProcess([], 0, json.dumps({
            'versions': {'dsh-agent-loop': '0.4.0-rc.2', 'cordis': '4.3.0'}, 'results': samples}))

    def test_required_node_tests_and_optional_offline_sdk_receipt(self):
        root = Path('.').resolve()
        with (patch('tests_guard.report.suite', side_effect=lambda name, args, env, **kwargs: args),
              patch('tests_guard.report.subprocess.run', return_value=self.output(self.samples)) as run,
              patch('tests_guard.report.dsh_owner_intake', return_value={'count': 1}) as intake,
              patch('tests_guard.report.task_execution_sdk', return_value={'count': 2}) as task_sdk,
              patch('tests_guard.report.task_selection_sdk', return_value={'count': 1}) as selection_sdk,
              patch('tests_guard.report.owner_task_card_sdk', return_value={'count': 1}) as card_sdk,
              patch('tests_guard.report.task_worker_sdk', return_value={'count': 3}) as worker_sdk,
              redirect_stdout(StringIO())):
            plain = run_suites(root, root, skip_m099=True)
            run.assert_not_called()
            self.assertNotIn('dsh_steps', plain)
            self.assertNotIn('pg_dsh_owner_retain', plain)
            self.assertNotIn('pg_dsh_retain_control', plain)
            self.assertNotIn('pg_dsh_controller', plain)
            self.assertNotIn('pg_dsh_prepared', plain)
            intake.assert_not_called()
            task_sdk.assert_not_called()
            selection_sdk.assert_not_called()
            card_sdk.assert_not_called()
            worker_sdk.assert_not_called()
            self.assertNotIn('task_worker_sdk', plain)
            self.assertNotIn('owner_task_card_sdk', plain)
            self.assertNotIn('task_selection_sdk', plain)
            self.assertNotIn('pg_semantic_pages', plain)
            self.assertNotIn('pg_semantic_maintenance', plain)
            self.assertNotIn('pg_semantic_correction',plain)
            self.assertNotIn('pg_compact_reviewer', plain)
            self.assertNotIn('pg_dsh_isolated_factory', plain)
            self.assertNotIn('pg_dsh_progress_entry', plain)
            self.assertNotIn('pg_dsh_correction_intent', plain)
            self.assertNotIn('pg_dsh_intent_factory', plain)
            self.assertNotIn('pg_dsh_latest_progress', plain)
            self.assertNotIn('pg_dsh_task_factory', plain)
            self.assertEqual(plain['node'].count('tests_guard/test_correction_progress_command.mjs'), 1)
            self.assertNotIn('pg_codex_subtask_scope',plain)
            self.assertEqual(plain['pg_lexical_candidates'],[sys.executable,'-B','-X','utf8','-m',
                'tests_guard.pg_lexical_candidates','--pg-bin',str(root)])
            self.assertEqual(plain['pg_provider_cost'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_provider_cost', '--pg-bin', str(root)])
            self.assertNotIn('codex_native_cancel', plain)
            self.assertNotIn('pg_codex_simultaneous', plain)
            self.assertIn('tests_guard/test_dsh_steps.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_owner_intake.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_owner_skip.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_controller.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_prepared.mjs', plain['node'])
            with_sdk = run_suites(root, root, skip_m099=True, dsh_sdk_root=root)
            intake.assert_called_once()
            task_sdk.assert_called_once()
            selection_sdk.assert_called_once()
            card_sdk.assert_called_once()
            worker_sdk.assert_called_once()
            self.assertEqual(worker_sdk.call_args.args[:1], (root,))
            self.assertEqual(worker_sdk.call_args.args[1]['MEMORY_GUARD_TEST_PACKAGE'], str(root))
            self.assertEqual(with_sdk['task_worker_sdk'], {'count': 3})
            self.assertEqual(card_sdk.call_args.args[:1], (root,))
            self.assertEqual(card_sdk.call_args.args[1]['MEMORY_GUARD_TEST_PACKAGE'], str(root))
            self.assertEqual(with_sdk['owner_task_card_sdk'], {'count': 1})
            self.assertEqual(selection_sdk.call_args.args[:1], (root,))
            self.assertEqual(selection_sdk.call_args.args[1]['MEMORY_GUARD_TEST_PACKAGE'], str(root))
            self.assertEqual(with_sdk['task_selection_sdk'], {'count': 1})
            self.assertEqual(with_sdk['pg_semantic_pages'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_semantic_pages', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_semantic_maintenance'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_semantic_maintenance', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_semantic_correction'],[sys.executable,'-B','-X','utf8','-m',
                'tests_guard.pg_semantic_correction','--pg-bin',str(root),'--package',str(root),'--dsh-sdk-root',str(root)])
            self.assertEqual(with_sdk['pg_compact_reviewer'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_compact_reviewer', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_isolated_factory'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_dsh_isolated_factory', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_progress_entry'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_dsh_progress_entry', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_correction_intent'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_dsh_correction_intent', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_intent_factory'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_dsh_intent_factory', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_latest_progress'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_dsh_latest_progress', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_task_factory'], [sys.executable, '-B', '-X', 'utf8', '-m',
                'tests_guard.pg_dsh_task_factory', '--pg-bin', str(root), '--package', str(root),
                '--dsh-sdk-root', str(root)])
            self.assertEqual(task_sdk.call_args.args[:2], (root, root))
            self.assertEqual(with_sdk['task_execution_sdk'], {'count': 2})
            self.assertEqual(intake.call_args.args[:2], (root, root))
            self.assertEqual(with_sdk['pg_dsh_owner_retain'], [
                sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_dsh_owner_retain',
                '--pg-bin', str(root), '--package', str(root), '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_retain_control'], [
                sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_dsh_retain_control',
                '--pg-bin', str(root), '--package', str(root), '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_controller'], [
                sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_dsh_controller',
                '--pg-bin', str(root), '--package', str(root), '--dsh-sdk-root', str(root)])
            self.assertEqual(with_sdk['pg_dsh_prepared'], [
                sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_dsh_prepared',
                '--pg-bin', str(root), '--package', str(root), '--dsh-sdk-root', str(root)])
        self.assertEqual(with_sdk['node'], plain['node'])
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ['node', 'tests_guard/dsh_steps.mjs', str(root)])
        self.assertEqual(run.call_args.kwargs['env']['MEMORY_GUARD_TEST_PACKAGE'], str(root))
        self.assertIs(run.call_args.kwargs['check'], True)
        group = with_sdk['dsh_steps']
        self.assertEqual(group['count'], 2)
        self.assertEqual(len(set(group['tests'])), 2)
        receipt, = group['diagnostics']
        self.assertEqual(receipt['scenario'], 'M017')
        self.assertIs(receipt['synthetic'], True)
        self.assertEqual(receipt['generations'], 0)
        self.assertEqual(receipt['samples'], self.samples)

    def test_incomplete_or_stale_sdk_receipts_fail(self):
        first, last = self.samples
        for samples in ([first], [first, first], [first, dict(last, stale=True)], [dict(first, toolCalls=0), last],
                        [first, dict(last, toolCalls=True)], [dict(first, after=first['before']), last],
                        [first, dict(last, after='待核验，driver / version = 6')], [dict(first, before='other'), last]):
            with (self.subTest(samples=samples), patch('tests_guard.report.subprocess.run',
                  return_value=self.output(samples)), self.assertRaisesRegex(ValueError, 'DSH')):
                dsh_steps(Path('.'), {})


class TaskSelectionSDK(unittest.TestCase):
    """Authored receipt fixture. Unit tests never load an SDK or run a child."""
    @staticmethod
    def valid():
        user = lambda index, turn, body: dict(sessionId='synthetic-session', id='user-' + str(index),
                                              rpcId=turn, text=body)
        phases = ['ambiguous', 'selected', 'confirm', 'running', 'unknown', 'finished']
        prompts = ['继续', '继续 UI-4 任务', '确认', '继续', '继续', '继续']
        users = [user(index, turn, body) for index, (turn, body) in enumerate(zip(phases, prompts, strict=True))]
        proposal = dict(status='pending', version=1, revision=1, execute=False, task_id='UI-4', action='compute')
        question = dict(id='assistant-question', role='assistant',
                        content=[dict(type='text', text='当前方案 ' + json.dumps(proposal, ensure_ascii=False) + '。请确认。')])
        base = dict(task_id='UI-4', status='active', revision=1, title='界面校验', goal='界面校验',
                    phase='准备', progress='待运行', next_step='计算', constraints=['不得发布'],
                    environment=dict(build='A', attempt=1), allowed_actions=['compute'])
        running = dict(base, revision=2, phase='运行', progress='运行中',
                       run=dict(build='A', attempt=1, id='owned-UI-4', status='started'))
        selected = dict(running, revision=3, phase='复核', progress='通过', next_step='读取报告',
                        evidence=['result.json'], run=dict(build='A', attempt=1, id='owned-UI-4',
                                                          status='passed', evidence='result.json'))
        other = dict(base, task_id='API-8', title='接口校验', goal='接口校验')
        tool_rows = [dict(operation='start', result=dict(status='unknown', executed=None,
                         checkpoint=dict(status='saved', revision=2, task=deepcopy(running)))),
                     dict(operation='continue', result=dict(status='track', executed=False,
                         checkpoint=dict(status='duplicate', revision=2, task=deepcopy(running),
                                         applied_revision=2, conflicts=[]))),
                     dict(operation='continue', result=dict(status='verify', executed=False)),
                     dict(operation='continue', result=dict(status='read_result', executed=False,
                         outcome='succeeded', evidence='result.json',
                         checkpoint=dict(status='saved', revision=3, task=deepcopy(selected))))]
        states = ['choose', 'ready', 'approved', 'track', 'verify', 'read_result']
        ingress = []
        for index, row in enumerate(users):
            result = dict(status=states[index], execute=False, task_id=None if index == 0 else 'UI-4')
            if index == 2:
                result['confirmation'] = dict(status='approved', version=1, revision=1)
            ingress.append(dict(payload=dict(session=row['sessionId'], turn=row['rpcId'], source=row['id'],
                text=row['text'], reply_to=question['id'] if index == 2 else ''), result=result))
        views = []
        view_states = ['choose', 'ready', 'ready', 'track', 'track', 'track', 'verify', 'verify', 'read_result', 'ready']
        inputs = []
        for index, (last, replies, state) in enumerate(zip([0, 1, 2, 2, 3, 3, 4, 4, 5, 5],
                [0, 0, 0, 1, 1, 2, 2, 3, 3, 4], view_states, strict=True)):
            checkpoint = ([dict(task_id='API-8', title='接口校验'), dict(task_id='UI-4', title='界面校验')]
                          if index == 0 else [deepcopy(selected if index == 9 else base)])
            view = dict(status=state, task_id=None if index == 0 else 'UI-4',
                        view={'任务': state, '允许执行': False, '检查点': checkpoint})
            views.append(view)
            messages = [dict(id=row['id'], role='user', source=dict(kind='user', rpcId=row['rpcId']),
                             content=[dict(type='text', text=row['text'])]) for row in users[:last + 1]]
            if last >= 2:
                messages.append(deepcopy(question))
            for tool_index in range(replies):
                tool_id = 'tool-' + ['confirm', 'running', 'unknown', 'finished'][tool_index]
                messages.extend([dict(role='assistant', content=[dict(type='tool-call',
                    name='task_run' if tool_index == 0 else 'task_continue', id=tool_id, arguments='{}')]),
                    dict(role='tool', toolCallId=tool_id, isError=False,
                         content=[dict(type='text', text=json.dumps(tool_rows[tool_index]['result'], ensure_ascii=False))])])
            messages.append(dict(id='view-' + str(index), role='user',
                source=dict(kind='plugin:task-selection', form='checkpoint'),
                content=[dict(type='text', text=json.dumps(view, ensure_ascii=False))]))
            inputs.append(messages)
        return dict(status='passed', synthetic=True, actualSdkTools=True, currentOwnerIngressAttested=True,
            realOwnedSubprocess=True, originalRunOnlyObserved=True, realSemanticInterpreter=False,
            formalDesktopLoaded=False, liveAuthorizationCollected=False, realModelCalls=0,
            networkAttempts=0, processExit=0, publicUsers=users, ingress=ingress, inputs=inputs,
            questionMessageId=question['id'], publicAssistant=[question], proposal=proposal, views=views,
            toolResults=tool_rows, versions={'cordis': '4.3.0', 'dsh-agent-loop': '0.4.0-rc.2',
                'dsh-tool-registry-native': '0.4.0-rc.2'},
            final=dict(processStarts=1, selectedTask=selected, otherTask=other,
                receipt=dict(operation='owned-UI-4', task='UI-4', action='compute', version=1,
                             status='succeeded', evidence='result.json')))

    def test_one_complete_flow_is_one_group_and_uses_explicit_sdk(self):
        root = Path('.').resolve()
        row = self.valid()
        with patch('tests_guard.report.subprocess.run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(row, ensure_ascii=False))) as run, redirect_stdout(StringIO()):
            group = task_selection_sdk(root, {'SYNTHETIC': '1'})
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [sys.executable, '-B', '-X', 'utf8', '-m',
                                               'tests_guard.task_selection_sdk', str(root)])
        self.assertEqual(run.call_args.kwargs['env'], {'SYNTHETIC': '1'})
        self.assertIs(run.call_args.kwargs['check'], True)
        self.assertEqual(group['count'], 1)
        self.assertEqual(len(group['tests']), 1)
        self.assertEqual(len(group['diagnostics']), 1)
        self.assertIs(group['diagnostics'][0]['suiteCounted'], True)
        self.assertEqual(group['diagnostics'][0]['stage'], 'synthetic-sdk-task-selection')

    def test_partial_scope_or_mismatched_receipts_are_rejected_without_running_sdk(self):
        mutations = {
            'missing_input': lambda row: row['inputs'].pop(),
            'duplicate_user': lambda row: row['publicUsers'][1].update(id=row['publicUsers'][0]['id']),
            'sibling_session': lambda row: row['ingress'][2]['payload'].update(session='other'),
            'old_question': lambda row: row['ingress'][2]['payload'].update(reply_to='old-question'),
            'proposal_version': lambda row: row['proposal'].update(version=2),
            'confirmation_revision': lambda row: row['ingress'][2]['result']['confirmation'].update(revision=2),
            'another_selected_task': lambda row: row['final']['selectedTask'].update(task_id='API-8'),
            'other_task_advanced': lambda row: row['final']['otherTask'].update(revision=2),
            'receipt_other_task': lambda row: row['final']['receipt'].update(task='API-8'),
            'repeated_start': lambda row: row['final'].update(processStarts=2),
            'bool_start': lambda row: row['final'].update(processStarts=True),
            'bool_version': lambda row: row['proposal'].update(version=True),
            'unknown_as_success': lambda row: row['toolResults'][2]['result'].update(status='read_result'),
            'changed_tool_reply': lambda row: row['inputs'][3][-2].update(toolCallId='wrong'),
            'changed_question': lambda row: row['publicAssistant'][0]['content'][0].update(text='确认旧方案'),
            'claimed_live_authorization': lambda row: row.update(liveAuthorizationCollected=True),
            'claimed_model_understanding': lambda row: row.update(realSemanticInterpreter=True),
            'model_called': lambda row: row.update(realModelCalls=1),
        }
        with patch('tests_guard.report.subprocess.run') as run:
            for name, change in mutations.items():
                with self.subTest(name=name):
                    row = self.valid()
                    change(row)
                    with self.assertRaises(ValueError):
                        validate_task_selection_receipt(row)
            for row in (None, {}, {'status': 'passed'}, self.valid() | {'inputs': None}):
                with self.assertRaises(ValueError):
                    validate_task_selection_receipt(row)
            run.assert_not_called()

    def test_failed_sdk_subprocess_is_not_counted(self):
        error = subprocess.CalledProcessError(1, ['synthetic-sdk'])
        with patch('tests_guard.report.subprocess.run', side_effect=error), self.assertRaises(subprocess.CalledProcessError):
            task_selection_sdk(Path('.'), {})


def task_card_receipt_fixture():
    def message(identity, role, source, value):
        return dict(id=identity, role=role, source=source, content=[dict(type='text', text=value)])
    details = dict(task_id='UI-4', action='compute', version=1, revision=1)
    card = dict(cardId='actual-card', turn=1, action='memory-task', title='确认 UI-4 计算',
                brief='核验界面结果，保留接口任务原状', details=details)
    shown = message('actual-card', 'assistant', dict(kind='model', provider='fixture', model='scripted'),
                    '请核对当前任务计算方案后选择确认。\n' + chr(96) * 3 + 'action-card\n' +
                    json.dumps({k: card[k] for k in ('action', 'title', 'brief', 'details')}, ensure_ascii=False) +
                    '\n' + chr(96) * 3)
    phases, prompts = ['select-task', 'execute-task', 'repeat-task'], ['继续 UI-4 任务', '继续', '继续']
    users = [message('user-' + str(i), 'user', dict(kind='user', rpcId=phase), prompt)
             for i, (phase, prompt) in enumerate(zip(phases, prompts, strict=True))]
    notice = message('status-notice', 'user', dict(kind='action-cards', through=11, form='notice'),
                     'Synthetic status notice\n' + json.dumps([dict(action='memory-task', title=card['title'], phase='approved')]))
    base = dict(task_id='UI-4', title='界面校验', goal='界面校验', status='active', revision=1,
                phase='准备', progress='待运行', next_step='计算', constraints=['不得发布'],
                allowed_actions=['compute'], environment=dict(build='A', attempt=1))
    running = dict(base, revision=2, phase='运行', progress='运行中',
                   run=dict(build='A', attempt=1, id='owned-UI-4', status='started'))
    selected = dict(base, revision=3, phase='复核', progress='通过', next_step='读取报告',
                    evidence=['result.json'], run=dict(build='A', attempt=1, id='owned-UI-4',
                                                      status='passed', evidence='result.json'))
    other = dict(base, task_id='API-8', title='接口校验', goal='接口校验')
    tools = [dict(operation='start', result=dict(status='unknown', executed=None,
                    checkpoint=dict(status='saved', revision=2, task=deepcopy(running)))),
             dict(operation='start', result=dict(status='track', executed=False,
                    checkpoint=dict(status='duplicate', revision=2, applied_revision=2, conflicts=[], task=deepcopy(running))))]
    inputs = [[deepcopy(users[0])], [deepcopy(users[0]), deepcopy(shown), deepcopy(users[1]), deepcopy(notice)]]
    assistants = [shown]
    for index in range(2):
        call_id = 'approved-task-' + str(2 + index * 2)
        call = dict(id='assistant-tool-' + str(index), role='assistant', source=dict(kind='model'),
                    content=[dict(type='tool-call', id=call_id, name='task_run', arguments='{}')])
        output = message('tool-result-' + str(index), 'tool', dict(kind='tool', callId=call_id), json.dumps(tools[index]['result']))
        output.update(toolCallId=call_id, isError=False)
        after_tool = deepcopy(inputs[-1]) + [call, output]
        inputs.append(after_tool)
        assistants.append(call)
        if index == 0:
            answer = message('assistant-progress', 'assistant', dict(kind='model'), 'scripted')
            assistants.append(answer)
            inputs.append(deepcopy(after_tool) + [answer, deepcopy(users[2])])
    admissions = []
    for index, user in enumerate(users):
        admissions.append(dict(admission=dict(session_id='synthetic-session', message_id=user['id'],
            request_id=phases[index], owner=True, primary_session=True, scope_identity='a' * 64),
            input=dict(session='synthetic-session', turn=phases[index], source=user['id'], text=prompts[index]),
            result=dict(status='track' if index == 2 else 'ready', task_id='UI-4', execute=False,
                        view={'允许执行': False})))
    return dict(status='passed', syntheticProvider=True, syntheticPeerScope=True, actualGateway=True,
        actualCardProjection=True, actualControllerOwnerAdmission=True, exactCardBinding=True,
        unmodifiedInstallation=True, realOwnedSubprocess=True, nonOwnerDenied=True,
        liveRemoteLoginTested=False, actualHumanConsentCollected=False, formalDesktopLoaded=False,
        realModelCalls=0, networkAttempts=0, nodeExit=0, processExit=0, errors=[], nodeStderr='',
        cardId='actual-card', proposal=dict(details, status='pending', execute=False), publicCard=card,
        assistantEvents=assistants, userEvents=[users[0], users[1], notice, users[2]], inputs=inputs,
        cardCalls=[dict(details, id='card-call-' + str(i), peer_id='synthetic-local-owner',
                        session='synthetic-session', card_id='actual-card') for i in range(2)],
        approvals=[dict(status='approved', version=1, revision=1)],
        approved=dict(status='settled', decision=dict(cardId='actual-card', action='memory-task', phase='approved')),
        unknown=dict(status='refused', reason='unknown'), duplicate=dict(status='refused', reason='task-card-unconfirmed'),
        admissions=admissions, toolResults=tools,
        final=dict(processStarts=1, selectedTask=selected, otherTask=other,
            operationReceipt=dict(operation='owned-UI-4', task='UI-4', action='compute', version=1,
                                  status='succeeded', evidence='result.json')),
        installedSourceHashes={'/synthetic-sdk/' + name: 'b' * 64 for name in (
            'dsh-action-cards/lib/index.js', 'dsh-action-cards/lib/typert.host.js',
            'dsh-api-gateway/lib/index.js', 'dsh-api-remote-access/lib/index.js', 'dsh-api-session-controller/lib/index.js')},
        versions={name: '1.0.0' for name in ('cordis', 'dsh-api-gateway', 'dsh-action-cards',
                                           'dsh-api-remote-access', 'dsh-api-session-controller')})


class TaskCardReceiptTests(unittest.TestCase):
    def test_owner_card_wrapper_uses_explicit_sdk_and_preserves_complete_receipt(self):
        row = task_card_receipt_fixture()
        root = Path('.').resolve()
        with patch('tests_guard.report.subprocess.run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(row, ensure_ascii=False))) as run, redirect_stdout(StringIO()):
            group = owner_task_card_sdk(root, {'SYNTHETIC': '1'})
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], [sys.executable, '-B', '-X', 'utf8', '-m',
                                               'tests_guard.task_card_host', str(root)])
        self.assertEqual(run.call_args.kwargs['cwd'], Path(__file__).resolve().parents[1])
        self.assertEqual(run.call_args.kwargs['env'], {'SYNTHETIC': '1'})
        self.assertEqual(run.call_args.kwargs['timeout'], 60)
        self.assertIs(run.call_args.kwargs['check'], True)
        self.assertEqual(group['count'], 1)
        self.assertEqual(len(group['tests']), 1)
        self.assertEqual(group['diagnostics'], [dict(row, stage='synthetic-sdk-owner-task-card', suiteCounted=True)])

    def test_failed_owner_card_process_is_never_counted(self):
        error = subprocess.CalledProcessError(1, ['synthetic'])
        with patch('tests_guard.report.subprocess.run', side_effect=error), self.assertRaises(subprocess.CalledProcessError):
            owner_task_card_sdk(Path('.'), {})

    def test_authored_card_receipt_correlates_actual_message_shapes(self):
        validate_task_card_receipt(task_card_receipt_fixture())

    def test_incomplete_card_receipts_and_unsupported_claims_are_rejected(self):
        changes = [
            lambda r: r.update(actualHumanConsentCollected=True),
            lambda r: r.update(liveRemoteLoginTested=True),
            lambda r: r.update(formalDesktopLoaded=True),
            lambda r: r.update(realModelCalls=1),
            lambda r: r.update(realModelCalls=False),
            lambda r: r.update(processExit=True),
            lambda r: r.update(nonOwnerDenied=False),
            lambda r: r.update(unmodifiedInstallation=False),
            lambda r: r['inputs'].pop(),
            lambda r: r['userEvents'][0]['source'].update(rpcId='old-question'),
            lambda r: r['admissions'][0]['admission'].update(owner=1),
            lambda r: r['admissions'][1]['input'].update(session='sibling'),
            lambda r: r['cardCalls'][0].update(card_id='old-card'),
            lambda r: r['cardCalls'][1].update(id='card-call-0'),
            lambda r: r['cardCalls'][0].update(version=True),
            lambda r: r['cardCalls'][0].update(task_id='API-8'),
            lambda r: r['proposal'].update(version=2),
            lambda r: r['approvals'].append(dict(status='approved', version=1, revision=1)),
            lambda r: r['approved']['decision'].update(cardId='other-card'),
            lambda r: r['duplicate'].update(status='settled'),
            lambda r: r['final'].update(processStarts=2),
            lambda r: r['final']['otherTask'].update(revision=2),
            lambda r: r['final']['operationReceipt'].update(task='API-8'),
            lambda r: r['toolResults'][1]['result'].update(status='read_result'),
            lambda r: r['installedSourceHashes'].pop(next(iter(r['installedSourceHashes']))),
        ]
        for index, change in enumerate(changes):
            receipt = task_card_receipt_fixture()
            change(receipt)
            with self.subTest(index=index), self.assertRaises(ValueError):
                validate_task_card_receipt(receipt)
        for receipt in (None, [], {}, dict(status='passed')):
            with self.subTest(receipt=receipt), self.assertRaises(ValueError):
                validate_task_card_receipt(receipt)


class ProductTaskWorkerWrapper(unittest.TestCase):
    def test_actual_worker_wrapper_uses_explicit_sdk_and_validates_three_scenarios(self):
        from tests_guard.report import task_worker_sdk
        from tests_guard.test_task_worker_sdk import receipt_fixture
        value = receipt_fixture()
        root = Path('.').resolve()
        with patch('tests_guard.report.subprocess.run', return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(value, ensure_ascii=False))) as run, redirect_stdout(StringIO()):
            group = task_worker_sdk(root, {'SYNTHETIC': '1'})
        self.assertEqual(run.call_args.args[0], [sys.executable, '-B', '-X', 'utf8', '-m',
                                              'tests_guard.task_worker_sdk', str(root)])
        self.assertEqual(run.call_args.kwargs['cwd'], Path(__file__).resolve().parents[1])
        self.assertEqual(run.call_args.kwargs['env'], {'SYNTHETIC': '1'})
        self.assertIs(run.call_args.kwargs['check'], True)
        self.assertEqual(run.call_args.kwargs['timeout'], 180)
        self.assertEqual(group['count'], 3)
        self.assertEqual(len(set(group['tests'])), 3)
        self.assertEqual(group['diagnostics'], [dict(row, stage='synthetic-sdk-product-task-worker',
            synthetic=True, formal_deployment=False, boundaries=value['boundaries'],
            sourceUnchanged=True) for row in value['scenarios']])

    def test_failed_or_incomplete_actual_worker_run_is_not_counted(self):
        from tests_guard.report import task_worker_sdk
        from tests_guard.test_task_worker_sdk import receipt_fixture
        root = Path('.').resolve()
        for change in (lambda r: r.update(realModelCalls=1), lambda r: r.update(sourceUnchanged=False),
                       lambda r: r['scenarios'].pop(), lambda r: r['boundaries']['scenarios'][1].update(rejected=8),
                       lambda r: r['scenarios'][2]['final'].update(processStarts=2)):
            value = receipt_fixture()
            change(value)
            with patch('tests_guard.report.subprocess.run', return_value=subprocess.CompletedProcess(
                    [], 0, json.dumps(value))), self.assertRaises(ValueError):
                task_worker_sdk(root, {})
        error = subprocess.CalledProcessError(1, ['synthetic-worker'])
        with patch('tests_guard.report.subprocess.run', side_effect=error), self.assertRaises(subprocess.CalledProcessError):
            task_worker_sdk(root, {})


class SuiteOutput(unittest.TestCase):
    prefix = 'test_read (__main__.Source.test_read) ... '
    warning = '[DB POOL] Slow acquire: 0.060s\n'

    def test_source_review_pg_runs_once_with_explicit_binaries_without_sdk(self):
        with tempfile.TemporaryDirectory(prefix='guard-source-review-registration-') as folder:
            root = Path(folder)
            binaries = root / 'postgres-binaries'
            binaries.mkdir()
            with (patch('tests_guard.report.suite', side_effect=lambda name, args, env, **kwargs: args) as run,
                  redirect_stdout(StringIO())):
                groups = run_suites(root, binaries, skip_m099=True)
            calls = [call for call in run.call_args_list if call.args[0] == 'pg_source_review']
            self.assertEqual(len(calls), 1)
            command = [sys.executable, '-B', '-X', 'utf8', '-m',
                       'tests_guard.pg_source_review', '--pg-bin', str(binaries.resolve())]
            self.assertEqual(calls[0].args[1], command)
            self.assertEqual(groups['pg_source_review'], command)
            self.assertNotIn('--dsh-sdk-root', command)
            self.assertNotIn('pg_dsh_isolated_factory', groups)

    def test_original_outbox_real_engine_suite_runs_when_m099_is_skipped(self):
        root = Path('.').resolve()
        with (patch('tests_guard.report.suite', side_effect=lambda name, args, env, **kwargs: args),
              redirect_stdout(StringIO())):
            groups = run_suites(root, root, skip_m099=True)
        self.assertEqual(groups['pg_original_outbox'], [
            sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_original_outbox',
            '--pg-bin', str(root)])
        self.assertNotIn('pg_erasure', groups)

    def collect(self, body, *, code=0, total=1):
        result = subprocess.CompletedProcess([], code, body + f'\nRan {total} tests in 1.0s\nOK\n')
        with patch('tests_guard.report.subprocess.run', return_value=result), redirect_stderr(StringIO()), \
                redirect_stdout(StringIO()):
            return suite('pg_sources', [], {})

    def test_pool_notice_keeps_the_actual_verdict(self):
        for notice in ('', self.warning, self.warning + '[DB POOL] Slow acquire: 1.041s | size=3, idle=2\n'):
            self.assertEqual(self.collect(self.prefix + notice + 'ok')['tests'], ['pg_sources.Source.test_read'])

    def test_unknown_incomplete_duplicate_or_unsuccessful_output_never_passes(self):
        for gap in ('UNEXPECTED\nok', self.warning, self.warning + 'ERROR', self.warning + 'skipped'):
            with self.subTest(gap=gap), self.assertRaises(RuntimeError):
                self.collect(self.prefix + gap)
        with self.assertRaises(RuntimeError):
            self.collect(self.prefix + self.warning + 'ok', code=1)
        with self.assertRaises(RuntimeError):
            self.collect((self.prefix + 'ok\n') * 2, total=2)
