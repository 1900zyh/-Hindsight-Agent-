"""Capture successful unittest IDs regardless of messages printed inside a test."""
import argparse
import re
import sys
import unittest


# Older unit tests devoted to the erasure scenario predate numbered IDs.
_ERASURE_METHODS = {
    'test_negative_controls_stop_even_with_clean_prevention_case',
    'test_expiry_sweep_cannot_clear_immediate_residue_or_hide_missing_evidence',
    'test_incomplete_cleanup_is_reported_without_sensitive_exception_text',
    'test_negative_controls_cannot_be_overridden_by_a_summary',
    'test_missing_or_inconsistent_controlled_erasure_stops_before_export',
}


def erasure_only(uid):
    """Keep shared checks for other cases, e.g. M020 and M087."""
    method = uid.rsplit('.', 1)[-1]
    return method in _ERASURE_METHODS or set(re.findall(r'M[0-9]{3}', method)) == {'M099'}


def scoped_tests(tests):
    """Filter before running tests, leaving errors from discovery visible."""
    for test in tests:
        if isinstance(test, unittest.TestSuite):
            yield from scoped_tests(test)
        elif not erasure_only(test.id()):
            yield test


class Results(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.successes = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.successes.append(test.id())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--skip-m099', action='store_true', help='omit tests exclusive to M099')
    args = parser.parse_args()
    tests = unittest.defaultTestLoader.discover('tests_guard')
    if args.skip_m099:
        tests = unittest.TestSuite(scoped_tests(tests))
    result = unittest.TextTestRunner(resultclass=Results).run(tests)
    if (not result.wasSuccessful() or result.skipped or result.expectedFailures or
            not result.testsRun or len(set(result.successes)) != result.testsRun):
        sys.exit(1)
    for uid in result.successes:
        print('# guard-unit ' + uid)
