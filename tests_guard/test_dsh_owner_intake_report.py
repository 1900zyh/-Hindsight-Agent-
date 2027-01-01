"""Report consumers require actual intake and preference transition receipts."""
from copy import deepcopy
import unittest

from tests_guard.report import validate_dsh_owner_intake


class DshOwnerIntakeReceiptTests(unittest.TestCase):
    def receipt(self):
        return dict(status='passed', production=False, realModelCalls=0, networkAttempts=0,
                    scriptedCalls=3, admissionCount=3, temporaryDirectoryRemoved=True,
                    duplicateEventChecked=True, streamErrors=[], turnOutcomes=[], authorizationChecks=16,
                    sourceKinds=['user', 'goal'] + ['plugin:hindsight'] * 3,
                    versions={'cordis': '4.3.0', 'dsh-agent-loop': '0.4.0-rc.2'},
                    modelInputChecks=[dict(phase=n, manual=True, automatic=automatic)
                                      for n, automatic in enumerate((False, True, False), 1)],
                    intakeStatus=dict(admitted=3, stored=3, duplicate=1, rejected=0, cancelled=0,
                                      pending=0, retainedPayloads=0, awaitingEvent=0, errors=[], filtered=4),
                    helperReceipts=[dict(stored=True)] * 3 +
                        [dict(syntheticInferCalls=1), dict(syntheticInferCalls=1,
                         action='withdraw-during-infer', outcomes=['stale'], preferences={'format': 'MANUAL_KEEP'})])

    def test_complete_transition_is_required(self):
        validate_dsh_owner_intake(self.receipt())
        for field in self.receipt():
            with self.subTest(field=field):
                receipt = self.receipt()
                del receipt[field]
                with self.assertRaises((ValueError, TypeError)):
                    validate_dsh_owner_intake(receipt)

    def test_boolean_counts_or_incomplete_state_are_rejected(self):
        for field in ('realModelCalls', 'networkAttempts', 'scriptedCalls', 'admissionCount'):
            with self.subTest(field=field):
                receipt = self.receipt()
                receipt[field] = False
                with self.assertRaises(ValueError):
                    validate_dsh_owner_intake(receipt)
        for field in self.receipt()['intakeStatus']:
            with self.subTest(state=field):
                receipt = self.receipt()
                del receipt['intakeStatus'][field]
                with self.assertRaises(ValueError):
                    validate_dsh_owner_intake(receipt)

    def test_missing_manual_or_unretired_automatic_value_cannot_pass(self):
        for index, field, value in ((0, 'manual', False), (1, 'automatic', False), (2, 'automatic', True),
                                    (0, 'phase', True), (1, 'manual', 1), (2, 'automatic', 0)):
            with self.subTest(index=index, field=field):
                receipt = self.receipt()
                receipt['modelInputChecks'][index][field] = value
                with self.assertRaises(ValueError):
                    validate_dsh_owner_intake(receipt)
        receipt = self.receipt()
        receipt['helperReceipts'][-1]['preferences']['theme'] = 'SDK_AUTO'
        with self.assertRaises(ValueError):
            validate_dsh_owner_intake(receipt)

    def test_missing_storage_or_source_retirement_receipts_are_rejected(self):
        for mutate in (lambda r: r['helperReceipts'].pop(0),
                       lambda r: r['helperReceipts'].pop(),
                       lambda r: r['helperReceipts'][-1].update(outcomes=['active'])):
            with self.subTest(mutate=mutate):
                receipt = deepcopy(self.receipt())
                mutate(receipt)
                with self.assertRaises(ValueError):
                    validate_dsh_owner_intake(receipt)
