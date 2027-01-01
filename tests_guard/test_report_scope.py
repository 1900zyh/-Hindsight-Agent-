"""Check scope selection using test IDs and in-memory receipts only."""
from pathlib import Path
import unittest
from unittest.mock import patch

from memory_guard.readiness import assess_readiness
from memory_guard.trial import _require_evidence
from tests_guard import report
from tests_guard.test_readiness import regression
from tests_guard.unit_receipts import erasure_only, scoped_tests


class ReportScopeTests(unittest.TestCase):
    def test_skip_markers_veto_even_a_complete_inventory_with_a_clear_stop_flag(self):
        full = regression()
        self.assertTrue(assess_readiness(full, pilot_confirmed=True)['pilot']['ready'])
        for marker in (dict(skipped_cases=['M099']), dict(skipped_suites=['pg_delete']),
                       dict(skipped_cases=None), dict(skipped_suites=False),
                       dict(pilot_eligible=False), dict(pilot_eligible=1), dict(pilot_eligible=None),
                       dict(pilot_eligible=True, skipped_cases=['M099'])):
            with self.subTest(marker=marker):
                scoped = dict(full, **marker)
                result = assess_readiness(scoped, pilot_confirmed=True)
                self.assertEqual(result['regression']['passed'], 100)
                self.assertIn('scoped_report', result['pilot']['reasons'])
                self.assertFalse(result['pilot']['ready'])
                self.assertFalse(result['rollout']['ready'])
                with self.assertRaisesRegex(PermissionError, 'scoped report'):
                    _require_evidence(scoped)

    def test_nested_units_keep_general_and_shared_coverage(self):
        def unit(uid):
            case = unittest.FunctionTestCase(lambda: None)
            case.id = lambda: uid
            return case

        ids = ['misc.test_M099_one', 'mixed.test_M020_M099_shared', 'general.test_safety',
               'test_evidence.ReceiptTests.test_expiry_sweep_cannot_clear_immediate_residue_or_hide_missing_evidence']
        cases = unittest.TestSuite([unit(ids[0]), unittest.TestSuite(map(unit, ids[1:]))])
        self.assertEqual([test.id() for test in scoped_tests(cases)], ids[1:3])
        self.assertFalse(erasure_only('unittest.loader._FailedTest.test_module'))

    def test_scheduled_groups_and_sequential_timing(self):
        def fake(name, args, env, **kwargs):
            return args

        with patch.object(report, 'suite', side_effect=fake) as run:
            scoped = report.run_suites(Path('.'), Path('.'), skip_m099=True)
            postgres = [call.args[0] for call in run.call_args_list if call.args[0].startswith('pg_')]
            self.assertEqual(postgres[-3:], ['pg_recall', 'pg_pair', 'pg_prompt'])
            full = report.run_suites(Path('.'), Path('.'))
        self.assertEqual(full.keys() - scoped.keys(), report.ERASURE_SUITES)
        self.assertIn('pg_guarded', scoped)
        self.assertIn('--skip-m099', scoped['python'])
        self.assertNotIn('--skip-m099', full['python'])

    def test_scoped_report_keeps_unverified_scope_separate_from_a_safety_stop(self):
        cases = [f'M{i:03d}' for i in range(1, 101) if i != 99]
        group = dict(tests=['test_' + case for case in cases], count=len(cases), diagnostics=[])
        results = {'python': group}

        def score(case, row, suites, answers, reviews):
            self.assertIn(case, cases)
            self.assertIs(suites, results)
            self.assertEqual(answers['frozen'], 'fixture')
            row.update(result='通过', requires=['python'], answer=False)

        with (patch.object(report, 'evaluate_case', side_effect=score) as scorer,
              patch.object(report, 'summarize_erasure', side_effect=AssertionError),
              patch.object(report, 'validate_drills', return_value=True),
              patch.object(report, 'validate_client_cycles', return_value=True),
              patch.object(report, 'source_hashes', return_value={'file': 'a' * 64})):
            summary = report.report(results, {'frozen': 'fixture'}, skip_m099=True)
            self.assertEqual(scorer.call_count, len(cases))
            self.assertEqual(list(summary['scenarios']), cases)
            self.assertEqual(summary['skipped_cases'], ['M099'])
            self.assertEqual(summary['counts'], {'通过': 99})
            self.assertNotIn('erasure', summary)
            self.assertIs(summary['stop'], False)
            self.assertIs(summary['pilot_eligible'], False)
            self.assertFalse(assess_readiness(summary, pilot_confirmed=True)['pilot']['ready'])
            # A deliberately limited inventory cannot erase an observed incident.
            for issue in (dict(stop=True), dict(violations=['cross_bank']),
                          dict(onlineMarkerAbsent=False), dict(immediateDeletionPassed=False),
                          dict(independentScanClean=False)):
                group['diagnostics'] = [issue]
                self.assertIs(report.report(results, {'frozen': 'fixture'}, skip_m099=True)['stop'], True)
            group['diagnostics'] = []
            with patch.object(report, 'validate_drills', return_value=False):
                self.assertIs(report.report(results, {'frozen': 'fixture'}, skip_m099=True)['stop'], True)
            with patch.object(report, 'validate_client_cycles', return_value=False):
                self.assertIs(report.report(results, {'frozen': 'fixture'}, skip_m099=True)['stop'], True)
            def failed(case, row, suites, answers, reviews):
                score(case, row, suites, answers, reviews)
                if case == 'M020':
                    row['result'] = '未通过'
            with patch.object(report, 'evaluate_case', side_effect=failed):
                self.assertIs(report.report(results, {'frozen': 'fixture'}, skip_m099=True)['stop'], True)
            for other in (dict(results, pg_delete={}), {'python': {'tests': ['test_M099_one']}}):
                with self.assertRaisesRegex(ValueError, 'exclusive'):
                    report.report(other, skip_m099=True)
            with self.assertRaisesRegex(ValueError, 'missing executed test for M099'):
                report.report(results, {'frozen': 'fixture'})
