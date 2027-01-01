"""A noisy result still needs an explicit, distinct successful test ID."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from tests_guard import codex_wire as wire

from tests_guard.report import codex_boundary, dsh_steps, run_suites, suite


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
              redirect_stdout(StringIO())):
            run.return_value.stdout = json.dumps(valid)
            groups = run_suites(root, root, skip_m099=True, codex_cli=self.executable)
            result = groups['codex_boundary']
            native_child.assert_called_once()
            self.assertEqual(native_child.call_args.args[:2], (self.executable, root))
            self.assertEqual(groups['codex_native_child'], {'count': 2})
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
            self.assertIn('tests_guard/test_dsh_steps.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_owner_intake.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_owner_skip.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_controller.mjs', plain['node'])
            self.assertIn('tests_guard/test_dsh_prepared.mjs', plain['node'])
            with_sdk = run_suites(root, root, skip_m099=True, dsh_sdk_root=root)
            intake.assert_called_once()
            task_sdk.assert_called_once()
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


class SuiteOutput(unittest.TestCase):
    prefix = 'test_read (__main__.Source.test_read) ... '
    warning = '[DB POOL] Slow acquire: 0.060s\n'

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
