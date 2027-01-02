"""Process-local unittest completion records for metadata PostgreSQL suites.

The parent binds records to this invocation with an environment nonce. This
detects accidental or stale output, without treating test stdout as a security
boundary against arbitrary code already executing inside the test process.
"""
import json
import os
import re
import unittest

PREFIX = '# guard-test '
ENVIRONMENT_KEY = 'MEMORY_GUARD_TEST_RESULT_NONCE'
FORMAT = 'guard-unittest-result-v1'


def _ids(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _ids(item)
        else:
            yield item.id()


class CompletionResult(unittest.TextTestResult):
    def _emit(self, phase, **fields):
        record = dict(format=FORMAT, nonce=self.receipt_nonce, phase=phase, **fields)
        # One write on the same stream as unittest. The preceding newline keeps
        # an earlier partial warning or test description out of the record.
        self.stream.write('\n' + PREFIX + json.dumps(record, ensure_ascii=True, separators=(',', ':')) + '\n')
        self.stream.flush()

    def startTestRun(self):
        self.completed_ids = []
        super().startTestRun()
        self._emit('begin', tests=self.expected_ids)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.completed_ids.append(test.id())
        self._emit('success', test=test.id(), sequence=len(self.completed_ids))

    def stopTestRun(self):
        super().stopTestRun()
        self._emit('end', tests_run=self.testsRun, successes=len(self.completed_ids),
                   failures=len(self.failures), errors=len(self.errors), skipped=len(self.skipped),
                   expected_failures=len(self.expectedFailures), unexpected_successes=len(self.unexpectedSuccesses))


class CompletionRunner(unittest.TextTestRunner):
    resultclass = CompletionResult

    def run(self, test):
        self._receipt_ids = list(_ids(test))
        self._receipt_nonce = os.environ.get(ENVIRONMENT_KEY, '')
        return super().run(test)

    def _makeResult(self):
        result = super()._makeResult()
        result.expected_ids = self._receipt_ids
        result.receipt_nonce = self._receipt_nonce
        return result


def _object_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate completion field')
        value[key] = item
    return value


def completed_tests(output, nonce, total):
    """Return exact IDs or None for a legacy process without this protocol."""
    records = []
    end_position = None
    lines = output.splitlines()
    for position, line in enumerate(lines):
        if line.startswith(PREFIX):
            records.append(json.loads(line[len(PREFIX):], object_pairs_hook=_object_pairs))
            end_position = position
    if not records:
        return None
    if type(nonce) is not str or re.fullmatch(r'[0-9a-f]{32}', nonce) is None:
        raise ValueError('invalid parent completion binding')
    for record in records:
        if (type(record) is not dict or record.get('format') != FORMAT or record.get('nonce') != nonce):
            raise ValueError('unbound completion record')
    first, last = records[0], records[-1]
    common = {'format', 'nonce', 'phase'}
    if set(first) != common | {'tests'} or first['phase'] != 'begin':
        raise ValueError('missing completion inventory')
    expected = first['tests']
    if (type(expected) is not list or not expected or any(type(uid) is not str or
            re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+\.test_\w+', uid) is None for uid in expected) or
            len(set(expected)) != len(expected)):
        raise ValueError('invalid completion inventory')
    end_fields = {'tests_run', 'successes', 'failures', 'errors', 'skipped', 'expected_failures', 'unexpected_successes'}
    if set(last) != common | end_fields or last['phase'] != 'end':
        raise ValueError('missing completion summary')
    if any(type(last[key]) is not int or last[key] < 0 for key in end_fields):
        raise ValueError('invalid completion count')
    totals = re.findall(r'^Ran (\d+) tests? in ', '\n'.join(lines[end_position + 1:]), re.M)
    if len(totals) != 1 or (total is not None and int(totals[0]) != total):
        raise ValueError('ambiguous final unittest total')
    total = int(totals[0])
    if (last['tests_run'] != total or last['successes'] != total or len(expected) != total or
            any(last[key] != 0 for key in end_fields - {'tests_run', 'successes'})):
        raise ValueError('unsuccessful completion summary')
    actual = []
    for index, record in enumerate(records[1:-1], 1):
        if (set(record) != common | {'test', 'sequence'} or record['phase'] != 'success' or
                type(record['sequence']) is not int or record['sequence'] != index or
                type(record['test']) is not str):
            raise ValueError('invalid completion sequence')
        actual.append(record['test'])
    if actual != expected:
        raise ValueError('incomplete completion inventory')
    return actual
