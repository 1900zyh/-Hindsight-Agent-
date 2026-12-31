"""Capture successful unittest IDs regardless of messages printed inside a test."""
import sys
import unittest


class Results(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.successes = []

    def addSuccess(self, test):
        super().addSuccess(test)
        self.successes.append(test.id())


if __name__ == '__main__':
    tests = unittest.defaultTestLoader.discover('tests_guard')
    result = unittest.TextTestRunner(resultclass=Results).run(tests)
    if (not result.wasSuccessful() or result.skipped or result.expectedFailures or
            not result.testsRun or len(set(result.successes)) != result.testsRun):
        sys.exit(1)
    for uid in result.successes:
        print('# guard-unit ' + uid)
