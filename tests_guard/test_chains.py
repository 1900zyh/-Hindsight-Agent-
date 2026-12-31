"""Collection and offline validation of the supplemental drill receipts."""
from contextlib import ExitStack
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from tests_guard import (test_archive_chain, test_dual_session_chain, test_environment_chain, test_experience_chain,
                         test_no_record_chain)
from tests_guard.chains import run_drills, validate_drills


class DrillReceipts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = json.loads(json.dumps(run_drills(), ensure_ascii=False, allow_nan=False))

    def test_existing_cases_and_observation_counts(self):
        self.assertIs(validate_drills(self.rows), True)
        self.assertEqual([row['cases'] for row in self.rows], [
            ['M012', 'M030', 'M037'], ['M013', 'M095'], ['M020', 'M097'], ['M029', 'M035'], ['M100']])
        self.assertEqual([row['denominators'] for row in self.rows], [
            dict(sessions=2, writes=2, revoked_attempts=2), dict(phases=2, sessions=2, readings=4),
            dict(offline_attempts=2, queued=1, learning_modes=3),
            dict(versions=3, before_approval=3, after_approval=3),
            dict(references=100, preview_calls=1, publish_calls=0)])
        self.assertEqual(len({row['name'] for row in self.rows}), 5)
        for row in self.rows:
            self.assertIs(row['synthetic'], True)
            self.assertIn('临时', row['scope'])

    def test_collection_keeps_observations_and_validation_never_reruns(self):
        modules = (test_dual_session_chain, test_environment_chain, test_no_record_chain, test_experience_chain,
                   test_archive_chain)
        receipts = [deepcopy(r['receipt']) for r in self.rows]
        receipts[0]['effects_after_retry'] = 2
        receipts[1]['readings'].pop()
        receipts[2]['marker_hits'] = 1
        receipts[3]['host_calls'] = 2
        receipts[4]['publish_calls'] = 1
        with ExitStack() as stack:
            runs = [stack.enter_context(patch.object(module, 'run_drill', return_value=receipt))
                    for module, receipt in zip(modules, receipts)]
            rows = run_drills()
            self.assertEqual([r['receipt'] for r in rows], receipts)
            self.assertEqual(rows[1]['denominators']['readings'], 3)
            self.assertIs(validate_drills(rows), False)
            self.assertIs(validate_drills(self.rows), True)
            for run in runs:
                run.assert_called_once_with()

    def test_incomplete_duplicate_or_unexpected_data(self):
        for rows in (None, {}, tuple(self.rows), [], self.rows[1:], self.rows * 2,
                     [self.rows[1], *self.rows[1:]], [None, *self.rows[1:]]):
            self.assertIs(validate_drills(rows), False)
        for i, row in enumerate(self.rows):
            for field in row:
                rows = deepcopy(self.rows)
                del rows[i][field]
                self.assertIs(validate_drills(rows), False, field)
            for field in row['denominators']:
                rows = deepcopy(self.rows)
                rows[i]['denominators'][field] -= 1
                self.assertIs(validate_drills(rows), False, field)
            rows = deepcopy(self.rows)
            rows[i]['receipt']['extra'] = 'unchecked'
            self.assertIs(validate_drills(rows), False)

    def reject(self, index, *path, value):
        rows = deepcopy(self.rows)
        target = rows[index]['receipt']
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        self.assertIs(validate_drills(rows), False, path)

    def test_counts_are_integers_and_boolean_flags_are_literal(self):
        self.reject(0, 'reconciled', value=1)
        self.reject(0, 'retry', 'executed', value=0)
        self.reject(0, 'effects_after_revoke', value=False)
        self.reject(2, 'retained', value=1)
        self.reject(2, 'accepted', value=True)
        self.reject(2, 'learning_calls', 'full', value=0.0)
        self.reject(3, 'cases', 'known', 'applicable', value=1)
        self.reject(3, 'replay_executed', value=0)
        self.reject(4, 'publish_calls', value=False)
        self.reject(4, 'preview_calls', value=True)

    def test_M100_only_current_preview_has_authority(self):
        for name, value in dict(references=99, archive_confirmations_blocked=99, learning_excluded=99,
                                analyzer_calls=1, preferences_added=1, live_confirmation='blocked',
                                preview_calls=2, publish_calls=1, replay_executed=True,
                                publish_authority='approved').items():
            self.reject(4, name, value=value)

    def test_wrong_status_evidence_or_observation_fails(self):
        self.reject(0, 'writes', value=['saved', 'saved'])
        self.reject(0, 'first', 'status', value='succeeded')
        self.reject(0, 'revoked_attempts', value=['blocked'])
        self.reject(0, 'replay', 'evidence', value='ack-2')
        self.reject(2, 'marker_hits', value=1)
        self.reject(2, 'excluded_backfills', value=1)
        self.reject(2, 'learning_calls', 'full', value=1)
        self.reject(3, 'archive', value='approved')
        self.reject(3, 'cases', 'changed', 'after_approval', value='succeeded')
        self.reject(3, 'cases', 'unknown', 'fix_shown', value=True)
        self.reject(3, 'host_calls', value=2)

    def test_every_environment_session_needs_the_right_receipt_for_its_phase(self):
        readings = self.rows[1]['receipt']['readings']
        for i, row in enumerate(readings):
            with self.subTest(phase=row['phase'], session=row['session']):
                other_phase = readings[2] if row['phase'] == 'old_only' else readings[0]
                self.reject(1, 'readings', i, 'session', value='new' if row['session'] == 'same' else 'same')
                self.reject(1, 'readings', i, 'answer', value=other_phase['answer'])
                self.reject(1, 'readings', i, 'injected', value=row['injected'] + ['other-20'])
        answer = readings[2]['answer']
        self.reject(1, 'readings', 2, 'answer', value=answer.replace('C830', 'C832'))
        self.reject(1, 'readings', 2, 'answer', value=answer.replace('production-21', 'staging-19'))
        self.reject(1, 'readings', 3, 'injected', 0, value='staging-19')
