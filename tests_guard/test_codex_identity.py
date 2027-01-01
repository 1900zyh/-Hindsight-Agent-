"""Identity checks use inert local bytes and mocked processes, with no model calls."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError
from io import StringIO
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import warnings

from tests_guard import codex_boundary as boundary
from tests_guard import codex_wire as wire
from tests_guard import report


CURRENT = '0.180.0-alpha.5.1'


class CLIIdentity(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='guard-identity-unit-')
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.codex = self.home / 'codex-fixture'
        self.codex.write_bytes(b'inert CLI fixture, never executed')
        self.digest = wire.executable_sha256(self.codex)
        self.expected = wire.CLIIdentity(CURRENT, self.digest)

    def test_options_require_both_values_and_explicit_executable(self):
        self.assertIsNone(wire.identity_from_options())
        for version, digest, executable in (
                (CURRENT, None, self.codex), (None, self.digest, self.codex),
                (CURRENT, self.digest, None)):
            with self.subTest(version=version, digest=digest, executable=executable):
                with self.assertRaises(ValueError):
                    wire.identity_from_options(version, digest, explicit_cli=executable)
        identity = wire.identity_from_options(CURRENT, self.digest.upper(), explicit_cli=self.codex)
        self.assertEqual(identity, self.expected)
        with self.assertRaises(FrozenInstanceError):
            identity.version = '1.2.3'

    def test_invalid_versions_and_hashes_are_rejected(self):
        for version in ('', '0.180', 'v0.180.0', '0.180.0\n', '01.2.3', '0.180.0; echo bad', 180):
            with self.subTest(version=version), self.assertRaises(ValueError):
                wire.CLIIdentity(version, self.digest)
        for digest in ('', 'a' * 63, 'a' * 65, 'g' * 64, 'a' * 64 + '\n', 1):
            with self.subTest(digest=digest), self.assertRaises(ValueError):
                wire.CLIIdentity(CURRENT, digest)

    def test_hash_mismatch_prevents_any_cli_execution(self):
        with patch.object(wire, 'run') as execute, self.assertRaisesRegex(ValueError, 'cli-sha256'):
            wire.verify_cli(self.codex, self.home, {}, wire.CLIIdentity(CURRENT, '0' * 64))
        execute.assert_not_called()

    def test_version_mismatch_rejects_exact_and_extra_output(self):
        for output in ('codex-cli 0.177.4', 'codex-cli ' + CURRENT + '\nextra', 'other-cli ' + CURRENT):
            with self.subTest(output=output), patch.object(wire, 'run', return_value=output):
                with self.assertRaisesRegex(ValueError, 'cli-version'):
                    wire.verify_cli(self.codex, self.home, {}, self.expected)

    def test_default_binding_stays_at_historical_version(self):
        self.assertEqual(wire.CLIIdentity().version, '0.177.4')
        with patch.object(wire, 'run', return_value='codex-cli ' + CURRENT):
            with self.assertRaisesRegex(ValueError, 'cli-version'):
                wire.verify_cli(self.codex, self.home, {})
        with patch.object(wire, 'run', return_value='codex-cli 0.177.4'):
            actual = wire.verify_cli(self.codex, self.home, {})
        self.assertEqual(actual, wire.CLIIdentity('0.177.4', self.digest))
        receipt = wire.identity_receipt(actual)
        self.assertIs(receipt['sha256_pinned'], False)
        self.assertIsNone(receipt['expected_cli_sha256'])
        self.assertEqual(receipt['cli_sha256'], self.digest)

    def test_explicit_receipt_binds_version_and_digest(self):
        with patch.object(wire, 'run', return_value='codex-cli ' + CURRENT):
            actual = wire.verify_cli(self.codex, self.home, {}, self.expected)
        receipt = wire.identity_receipt(actual, self.expected)
        self.assertIs(receipt['sha256_pinned'], True)
        self.assertIs(receipt['cli_verified'], True)
        self.assertIs(receipt['cli_binary_unchanged'], True)
        self.assertEqual(receipt['expected_cli_version'], CURRENT)
        self.assertEqual(receipt['expected_cli_sha256'], self.digest)

    def test_version_execution_cannot_replace_binary(self):
        def mutate(*args):
            self.codex.write_bytes(b'changed during --version')
            return 'codex-cli ' + CURRENT
        with patch.object(wire, 'run', side_effect=mutate), self.assertRaisesRegex(ValueError, 'cli-binary-changed'):
            wire.verify_cli(self.codex, self.home, {}, self.expected)

    def test_runtime_change_is_rejected_after_success_or_error(self):
        for failure in (False, True):
            self.codex.write_bytes(b'inert CLI fixture, never executed')
            with self.subTest(failure=failure), patch.object(wire, 'run', return_value='codex-cli ' + CURRENT):
                with self.assertRaisesRegex(ValueError, 'cli-binary-changed'):
                    with wire.verified_cli(self.codex, self.home, {}, self.expected):
                        self.codex.write_bytes(b'changed during test')
                        if failure:
                            raise RuntimeError('business assertion failed')

    def test_wrappers_preserve_business_data_and_use_verified_identity(self):
        for module, wrapper, implementation, extra in (
                (wire, wire.probe, '_probe', ()),
                (boundary, boundary.exercise, '_exercise', (object(),))):
            result = dict(cli='untrusted metadata', requests=9, outputs={'initial': ['6']})
            with (self.subTest(wrapper=wrapper.__name__), patch.object(module, implementation, return_value=result) as exercise,
                  patch.object(wire, 'run', return_value='codex-cli ' + CURRENT) as execute,
                  patch.dict(os.environ, {'OPENAI_API_KEY': 'never-inherit-fixture'})):
                actual = wrapper(self.codex, self.home, object(), *extra, self.home, expected_cli=self.expected)
            self.assertEqual(actual['cli'], CURRENT)
            self.assertEqual(actual['cli_sha256'], self.digest)
            self.assertEqual(actual['outputs'], {'initial': ['6']})
            self.assertEqual(actual['requests'], 9)
            self.assertIs(actual['sha256_pinned'], True)
            self.assertEqual(exercise.call_count, 1)
            self.assertEqual(execute.call_args.args[0], [self.codex, '--version'])
            isolated = execute.call_args.args[2]
            self.assertEqual(isolated['HOME'], str(self.home))
            self.assertEqual(isolated['CODEX_HOME'], str(self.home / 'codex'))
            self.assertNotIn('OPENAI_API_KEY', isolated)
            self.assertEqual(wire.VERSION, '0.177.4')

    def test_boundary_wrapper_never_emits_receipt_after_binary_mutation(self):
        def mutate(*args):
            self.codex.write_bytes(b'changed after native turns')
            return {'requests': 9}
        with (patch.object(boundary, '_exercise', side_effect=mutate),
              patch.object(wire, 'run', return_value='codex-cli ' + CURRENT),
              patch.object(wire, 'identity_receipt') as receipt):
            with self.assertRaisesRegex(ValueError, 'cli-binary-changed'):
                boundary.exercise(self.codex, self.home, object(), object(), self.home, expected_cli=self.expected)
        receipt.assert_not_called()

    def test_legacy_four_argument_main_operation_is_preserved(self):
        operation = Mock(return_value={'legacy': True})
        argv = ['codex_wire', '--codex', str(self.codex), '--package', str(self.home)]
        with (patch.object(sys, 'argv', argv), patch.object(wire, 'HTTPServer') as server,
              patch.object(wire.threading, 'Thread'), patch.object(wire, 'run') as execute):
            self.assertEqual(wire.main(operation), {'legacy': True})
        self.assertEqual(len(operation.call_args.args), 4)
        self.assertEqual(operation.call_args.kwargs, {})
        execute.assert_not_called()

    def test_main_passes_explicit_identity_without_global_changes(self):
        operation = Mock(return_value={'explicit': True})
        argv = ['codex_wire', '--codex', str(self.codex), '--package', str(self.home),
                '--expected-cli-version', CURRENT, '--expected-cli-sha256', self.digest]
        with (patch.object(sys, 'argv', argv), patch.object(wire, 'HTTPServer'),
              patch.object(wire.threading, 'Thread'), patch.object(wire, 'run') as execute):
            self.assertEqual(wire.main(operation), {'explicit': True})
        self.assertEqual(operation.call_args.kwargs, {'expected_cli': self.expected})
        self.assertEqual(wire.VERSION, '0.177.4')
        execute.assert_not_called()

    def test_entrypoint_parse_errors_and_help_never_run_binary_or_suites(self):
        for module in ('tests_guard.codex_wire', 'tests_guard.codex_boundary', 'tests_guard.report'):
            required = (['--package', str(self.home), '--pg-bin', str(self.home), '--output', str(self.home / 'out.json')]
                        if module.endswith('report') else [])
            cli_flag = '--codex-cli' if module.endswith('report') else '--codex'
            cases = [(['--help'], 0),
                     (required + ['--expected-cli-version', CURRENT], 2),
                     (required + ['--expected-cli-sha256', self.digest], 2),
                     (required + ['--expected-cli-version', CURRENT, '--expected-cli-sha256', self.digest], 2),
                     (required + [cli_flag, str(self.codex), '--expected-cli-version', 'invalid',
                                  '--expected-cli-sha256', self.digest], 2),
                     (required + [cli_flag, str(self.codex), '--expected-cli-version', CURRENT,
                                  '--expected-cli-sha256', 'invalid'], 2)]
            for arguments, code in cases:
                with (self.subTest(module=module, arguments=arguments), patch.object(sys, 'argv', [module, *arguments]),
                      patch('subprocess.run') as execute, patch.object(wire, 'HTTPServer') as server,
                      patch.object(report, 'run_suites') as suites, redirect_stdout(StringIO()), redirect_stderr(StringIO()),
                      warnings.catch_warnings()):
                    warnings.simplefilter('ignore', RuntimeWarning)
                    with self.assertRaises(SystemExit) as error:
                        runpy.run_module(module, run_name='__main__')
                    self.assertEqual(error.exception.code, code)
                    execute.assert_not_called()
                    suites.assert_not_called()
                    server.assert_not_called()


class ReportIdentity(unittest.TestCase):
    setUp = CLIIdentity.setUp

    def valid_receipt(self):
        outputs = dict(initial=['6'], freshCorrection=['7'], resumedCorrection=['7'], legacyCorrection=['7'],
                       unavailable=['unavailable'], resumedRemoval=['unknown'], freshRemoval=['unknown'],
                       legacyRemoval=['unknown'])
        return dict(wire.identity_receipt(self.expected, self.expected), package=wire.PACKAGE_VERSION,
                    provider='loopback-forwarder-and-stub', requests=9, turnsVerified=8, modelCalls=0,
                    outputs=outputs, userAndAssistantHistoryPreserved=True, legacyReceiptMatched=True)

    def test_report_requires_verified_exact_identity_and_business_receipt(self):
        valid = self.valid_receipt()
        mutations = [dict(cli=wire.VERSION), dict(cli_sha256='0' * 64), dict(cli_verified=False),
                     dict(cli_binary_unchanged=False), dict(expected_cli_version=wire.VERSION),
                     dict(expected_cli_sha256=None), dict(sha256_pinned=False), dict(sha256_pinned=1),
                     dict(outputs={'initial': ['6']}), dict(turnsVerified=7), dict(requests=8),
                     dict(userAndAssistantHistoryPreserved=False), dict(legacyReceiptMatched=False)]
        with (patch.object(wire, 'run', return_value='codex-cli ' + CURRENT),
              patch('tests_guard.report.subprocess.run') as execute, redirect_stdout(StringIO())):
            execute.return_value.stdout = json.dumps(valid)
            result = report.codex_boundary(self.codex, {}, expected_cli=self.expected)
            self.assertEqual(result['count'], 8)
            self.assertEqual(execute.call_args.args[0][-4:],
                             ['--expected-cli-version', CURRENT, '--expected-cli-sha256', self.digest])
            for change in mutations:
                with self.subTest(change=change):
                    execute.return_value.stdout = json.dumps(dict(valid, **change))
                    with self.assertRaisesRegex(ValueError, 'Codex'):
                        report.codex_boundary(self.codex, {}, expected_cli=self.expected)
            for field in wire.identity_receipt(self.expected, self.expected):
                with self.subTest(missing=field):
                    incomplete = dict(valid)
                    del incomplete[field]
                    execute.return_value.stdout = json.dumps(incomplete)
                    with self.assertRaisesRegex(ValueError, 'Codex'):
                        report.codex_boundary(self.codex, {}, expected_cli=self.expected)

    def test_report_independently_rejects_version_or_digest_before_boundary(self):
        with (patch.object(wire, 'run', return_value='codex-cli ' + wire.VERSION),
              patch('tests_guard.report.subprocess.run') as execute):
            with self.assertRaisesRegex(ValueError, 'cli-version'):
                report.codex_boundary(self.codex, {}, expected_cli=self.expected)
            execute.assert_not_called()
        with patch('tests_guard.report.subprocess.run') as execute:
            with self.assertRaisesRegex(ValueError, 'cli-sha256'):
                report.codex_boundary(self.codex, {}, expected_cli=wire.CLIIdentity(CURRENT, '0' * 64))
            execute.assert_not_called()

    def test_report_rejects_post_run_binary_change_despite_valid_receipt(self):
        def mutate(*args, **kwargs):
            self.codex.write_bytes(b'replaced during boundary child')
            return subprocess.CompletedProcess([], 0, json.dumps(self.valid_receipt()))
        with (patch.object(wire, 'run', return_value='codex-cli ' + CURRENT),
              patch('tests_guard.report.subprocess.run', side_effect=mutate), redirect_stdout(StringIO())):
            with self.assertRaisesRegex(ValueError, 'cli-binary-changed'):
                report.codex_boundary(self.codex, {}, expected_cli=self.expected)

    def test_run_suites_requires_explicit_cli_for_identity_before_launch(self):
        with patch.object(report, 'suite') as suites:
            with self.assertRaisesRegex(ValueError, 'explicit CLI'):
                report.run_suites(self.home, self.home, expected_cli=self.expected)
        suites.assert_not_called()

    def test_run_suites_identity_preflight_precedes_every_suite(self):
        for expected, output, error in (
                (self.expected, 'codex-cli ' + wire.VERSION, 'cli-version'),
                (wire.CLIIdentity(CURRENT, '0' * 64), 'codex-cli ' + CURRENT, 'cli-sha256')):
            with (self.subTest(error=error), patch.object(report, 'suite') as suites,
                  patch.object(wire, 'run', return_value=output),
                  patch('tests_guard.report.subprocess.run') as execute):
                with self.assertRaisesRegex(ValueError, error):
                    report.run_suites(self.home, self.home, codex_cli=self.codex, expected_cli=expected)
                suites.assert_not_called()
                execute.assert_not_called()

    def test_report_api_rejects_incomplete_or_untyped_expected_identity(self):
        for expected in (wire.CLIIdentity(CURRENT), object(), {'version': CURRENT, 'sha256': self.digest}):
            for operation in (
                    lambda: report.codex_boundary(self.codex, {}, expected_cli=expected),
                    lambda: report.run_suites(self.home, self.home, codex_cli=self.codex, expected_cli=expected)):
                with (self.subTest(expected=expected), patch.object(report, 'suite') as suites,
                      patch.object(wire, 'run') as version, patch('tests_guard.report.subprocess.run') as execute):
                    with self.assertRaises(ValueError):
                        operation()
                    suites.assert_not_called()
                    version.assert_not_called()
                    execute.assert_not_called()


if __name__ == '__main__':
    unittest.main()
