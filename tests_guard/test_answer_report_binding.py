"""Historical diagnostics cannot upgrade current regression scenario counts."""
import unittest
from unittest.mock import patch

from memory_guard.ledger import fingerprint
from tests_guard import report
from tests_guard.answer_protocol import FORMAT


class AnswerReportBindingTests(unittest.TestCase):
    def test_different_candidate_is_rejected_before_scoring_any_scenario(self):
        current = {'memory_guard/reader.py': 'a' * 64}
        evidence = dict(answer_protocol=FORMAT, source_candidate_digest=fingerprint({'reader.py': 'b' * 64}))
        with (patch.object(report, 'source_hashes', return_value=current),
              patch.object(report, 'evaluate_case') as score,
              self.assertRaisesRegex(ValueError, 'different candidate')):
            report.report({}, evidence, skip_m099=True)
        score.assert_not_called()

    def test_unknown_format_cannot_borrow_a_matching_candidate_identity(self):
        current = {'memory_guard/reader.py': 'a' * 64}
        with (patch.object(report, 'source_hashes', return_value=current),
              patch.object(report, 'evaluate_case') as score,
              self.assertRaisesRegex(ValueError, 'different candidate')):
            report.report({}, dict(answer_protocol='unknown', source_candidate_digest=fingerprint(current)))
        score.assert_not_called()

    def test_same_candidate_reaches_original_scenario_validation(self):
        current = {'memory_guard/reader.py': 'a' * 64}
        with (patch.object(report, 'source_hashes', return_value=current),
              self.assertRaisesRegex(ValueError, 'missing executed test for M001')):
            report.report({'python': {'tests': []}},
                          dict(answer_protocol=FORMAT, source_candidate_digest=fingerprint(current)),
                          skip_m099=True)

    def test_legacy_diagnostics_keep_original_scope_validation(self):
        with self.assertRaisesRegex(ValueError, 'missing executed test for M001'):
            report.report({'python': {'tests': []}}, {'frozen': 'legacy-fixture'}, skip_m099=True)


if __name__ == '__main__':
    unittest.main()
