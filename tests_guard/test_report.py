"""A noisy result still needs an explicit, distinct successful test ID."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from tests_guard.report import dsh_steps, run_suites, suite


class DshSteps(unittest.TestCase):
    samples = [dict(scenario=name, stale=False, modelCalls=2, toolCalls=1)
               for name in ('correction', 'read-failure')]

    def output(self, samples):
        return subprocess.CompletedProcess([], 0, json.dumps({
            'versions': {'dsh-agent-loop': 'fixture'}, 'results': samples}))

    def test_required_node_tests_and_optional_offline_sdk_receipt(self):
        root = Path('.').resolve()
        with (patch('tests_guard.report.suite', side_effect=lambda name, args, env, **kwargs: args),
              patch('tests_guard.report.subprocess.run', return_value=self.output(self.samples)) as run,
              redirect_stdout(StringIO())):
            plain = run_suites(root, root, skip_m099=True)
            run.assert_not_called()
            self.assertNotIn('dsh_steps', plain)
            self.assertIn('tests_guard/test_dsh_steps.mjs', plain['node'])
            with_sdk = run_suites(root, root, skip_m099=True, dsh_sdk_root=root)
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
        for samples in ([first], [first, first], [first, dict(last, stale=True)], [dict(first, toolCalls=0), last]):
            with (self.subTest(samples=samples), patch('tests_guard.report.subprocess.run',
                  return_value=self.output(samples)), self.assertRaisesRegex(ValueError, 'DSH')):
                dsh_steps(Path('.'), {})


class SuiteOutput(unittest.TestCase):
    prefix = 'test_read (__main__.Source.test_read) ... '
    warning = '[DB POOL] Slow acquire: 0.060s\n'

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
