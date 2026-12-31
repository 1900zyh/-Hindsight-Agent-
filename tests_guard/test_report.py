"""A noisy result still needs an explicit, distinct successful test ID."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import subprocess
import unittest
from unittest.mock import patch

from tests_guard.report import suite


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
