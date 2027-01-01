"""Capture successful unittest IDs regardless of messages printed inside a test."""
import argparse
import sys
import unittest

from memory_guard.scope_policy import _ERASURE_METHODS, erasure_only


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
