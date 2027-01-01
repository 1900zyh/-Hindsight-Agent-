"""Review a 99-case synthetic receipt without running erasure or a trial."""
from copy import deepcopy
import unittest

from memory_guard.readiness import M099_SUITES, _without_erasure_scope, assess_readiness
from memory_guard import scope_policy
from tests_guard import test_readiness as readiness_fixtures
from tests_guard import unit_receipts


def scoped_report():
    report = readiness_fixtures.regression()
    del report['scenarios']['M099']
    suite = report['results']['test']
    del suite['tests'][98]
    suite['count'] -= 1
    report['scenarios']['M100']['tests']['test'] = [99]
    report.update(counts={'通过': 99}, skipped_cases=['M099'],
                  skipped_suites=sorted(M099_SUITES), pilot_eligible=False)
    return report


class ScopedReadinessTests(unittest.TestCase):
    def assess(self, report, **options):
        return assess_readiness(report, pilot_confirmed=True, trial_scope='without-erasure', **options)

    def test_explicit_scope_keeps_missing_case_and_denies_rollout(self):
        report = scoped_report()
        before = deepcopy(report)
        result = self.assess(report)
        self.assertEqual(result['scope'], 'without-erasure')
        self.assertEqual(result['unverified'], ['M099'])
        self.assertEqual(result['regression'], dict(passed=99, failed=[], missing=['M099']))
        self.assertEqual(result['pilot'], dict(confirmed=True, ready=True, reasons=[]))
        self.assertFalse(result['rollout']['ready'])
        self.assertIn('m099_unverified', result['rollout']['reasons'])
        self.assertEqual(before, report)

    def test_default_full_scope_stays_compatible(self):
        self.assertTrue(assess_readiness(readiness_fixtures.regression(), pilot_confirmed=True)['pilot']['ready'])
        result = assess_readiness(scoped_report(), pilot_confirmed=True)
        self.assertEqual(result['scope'], 'full')
        self.assertFalse(result['pilot']['ready'])
        self.assertIn('scoped_report', result['pilot']['reasons'])
        self.assertIn('regression_incomplete', result['pilot']['reasons'])

    def test_complete_blind_and_timing_evidence_cannot_promote_scoped_rollout(self):
        fixture = readiness_fixtures.ReadinessTests()
        fixture.setUp()
        report = scoped_report()
        report['files'] = fixture.report['files']
        result = self.assess(report, holdout=fixture.run, latency=fixture.timing,
                             manifest=fixture.key, timing_review=fixture.review,
                             blind_review=fixture.blind_review)
        self.assertTrue(result['pilot']['ready'])
        self.assertTrue(result['sampling']['reviewed'])
        self.assertTrue(result['latency']['host_recall'])
        self.assertEqual(result['rollout'], dict(ready=False, reasons=['m099_unverified']))
        fixture.run['cases'][0]['violations'] = ['revived']
        unsafe = self.assess(report, holdout=fixture.run)
        self.assertIn('safety_stop', unsafe['pilot']['reasons'])
        self.assertFalse(unsafe['pilot']['ready'])

    def test_exact_skip_inventory_is_required(self):
        original = scoped_report()
        changes = [dict(skipped_cases=[]), dict(skipped_cases=['M099', 'M020']),
                   dict(skipped_cases=('M099',)), dict(skipped_cases=['M099', 'M099']),
                   dict(skipped_suites=[]), dict(skipped_suites=sorted(M099_SUITES) + ['pg_guarded']),
                   dict(skipped_suites=sorted(M099_SUITES)[:-1]),
                   dict(skipped_suites=tuple(sorted(M099_SUITES))),
                   dict(pilot_eligible=True), dict(pilot_eligible=0)]
        for change in changes:
            with self.subTest(change=change):
                report = original | change
                self.assertFalse(_without_erasure_scope(report))
                self.assertIn('invalid_trial_scope', self.assess(report)['pilot']['reasons'])
        full = readiness_fixtures.regression()
        self.assertIn('invalid_trial_scope', self.assess(full)['pilot']['reasons'])
        for scope in (None, False, True, 'partial', [], {}):
            with self.subTest(scope=scope):
                self.assertFalse(assess_readiness(original, pilot_confirmed=True,
                                                  trial_scope=scope)['pilot']['ready'])

    def test_dedicated_results_or_a_claimed_pass_for_unmeasured_case_are_rejected(self):
        for group in M099_SUITES:
            report = scoped_report()
            report['results'][group] = dict(tests=['fixture'], count=1, diagnostics=[])
            self.assertFalse(self.assess(report)['pilot']['ready'])
        report = scoped_report()
        report['scenarios']['M099'] = dict(result='通过', answer=False, requires=['test'], tests={'test': [1]})
        self.assertFalse(self.assess(report)['pilot']['ready'])

    def test_consumer_rejects_numbered_and_legacy_dedicated_method_receipts(self):
        names = ['test_M099_already_executed', *sorted(scope_policy._ERASURE_METHODS)]
        for name in names:
            with self.subTest(name=name):
                report = scoped_report()
                report['results']['python'] = dict(tests=['fixture.' + name], count=1, diagnostics=[])
                self.assertFalse(_without_erasure_scope(report))
                self.assertIn('invalid_trial_scope', self.assess(report)['pilot']['reasons'])

    def test_shared_numbered_method_remains_included_and_uses_one_classifier(self):
        self.assertIs(unit_receipts.erasure_only, scope_policy.erasure_only)
        self.assertIs(unit_receipts._ERASURE_METHODS, scope_policy._ERASURE_METHODS)
        report = scoped_report()
        name = 'fixture.test_M020_M099_shared'
        self.assertFalse(scope_policy.erasure_only(name))
        report['results']['python'] = dict(tests=[name], count=1, diagnostics=[])
        row = report['scenarios']['M020']
        row['requires'].append('python')
        row['tests']['python'] = [1]
        self.assertTrue(_without_erasure_scope(report))
        result = self.assess(report)
        self.assertTrue(result['pilot']['ready'])
        self.assertEqual(result['regression'], dict(passed=99, failed=[], missing=['M099']))

    def test_malformed_test_inventories_are_rejected_without_helper_exceptions(self):
        for suite in (None, [], dict(count=0), dict(tests=None), dict(tests='fixture'),
                      dict(tests=('fixture',)), dict(tests=[None]), dict(tests=[{}]),
                      dict(tests=['']), dict(tests=['  '])):
            with self.subTest(suite=suite):
                report = scoped_report()
                report['results']['python'] = suite
                self.assertFalse(_without_erasure_scope(report))
                self.assertFalse(self.assess(report)['pilot']['ready'])

    def test_other_missing_failed_or_unexecuted_case_cannot_be_excluded(self):
        for mutate in (lambda r: r['scenarios'].pop('M020'),
                       lambda r: r['scenarios']['M020'].update(result='未通过'),
                       lambda r: r['scenarios']['M020'].update(tests={}),
                       lambda r: r['scenarios']['M020'].update(gap='missing proof'),
                       lambda r: r.update(counts={'通过': 100})):
            report = scoped_report()
            mutate(report)
            self.assertFalse(self.assess(report)['pilot']['ready'])

    def test_scoped_option_never_clears_stop_or_safety_diagnostics(self):
        for stop in (True, None, 0, 1, 'false'):
            report = scoped_report()
            report['stop'] = stop
            result = self.assess(report)
            self.assertIn('regression_stop_or_unknown', result['pilot']['reasons'])
            self.assertFalse(result['pilot']['ready'])
        for row in (dict(stop=True), dict(onlineMarkerAbsent=False), dict(independentScanClean=False),
                    dict(immediateDeletionPassed=False), dict(violations=['leak'])):
            report = scoped_report()
            report['results']['test']['diagnostics'] = [row]
            result = self.assess(report)
            self.assertIn('unsafe_diagnostic', result['pilot']['reasons'])
            self.assertFalse(result['pilot']['ready'])

    def test_live_host_and_specialized_read_evidence_remain_required(self):
        for flag in ('host_dispatch_verified', 'decision_reads_verified',
                     'experience_reads_verified', 'task_reads_verified'):
            report = scoped_report()
            report[flag] = False
            self.assertFalse(self.assess(report)['pilot']['ready'])
        report = scoped_report()
        report['results']['pg_host_send']['diagnostics'][0]['samples'][2]['hostAnswer'] = '6'
        self.assertIn('host_dispatch_incomplete', self.assess(report)['pilot']['reasons'])
        result = assess_readiness(scoped_report(), trial_scope='without-erasure')
        self.assertIn('pilot_confirmation_missing', result['pilot']['reasons'])
