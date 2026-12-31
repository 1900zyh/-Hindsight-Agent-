"""Check the read-only review with synthetic counts and no model or service."""
from copy import deepcopy
from dataclasses import asdict, replace
import json
import unittest

from memory_guard.evaluation import freeze, ratio, score
from memory_guard.ledger import fingerprint
from memory_guard.readiness import (BlindRunReview, HostTimingReview, assess_readiness,
                                    blind_plan_summary, check_blind_plan)
from tests_guard.test_decision_receipts import fixture as decision_fixture
from tests_guard.test_cycle_evidence import dispatch_fixture
from tests_guard.test_experience_receipts import fixture as experience_fixture
from tests_guard.test_resume_receipts import fixture as resume_fixture


def regression():
    names = ['M%03d' % n for n in range(1, 101)]
    report = dict(stop=False, counts={'通过': 100},
                decision_reads_verified=True, experience_reads_verified=True, task_reads_verified=True,
                scenarios={k: dict(result='通过', answer=False, requires=['test'], tests={'test': [n]})
                           for n, k in enumerate(names, 1)},
                results=dict(test=dict(count=len(names), tests=names, diagnostics=[])))
    for fixture, group, keys in ((experience_fixture, 'pg_cycle', ('M029', 'M035')),
                                 (resume_fixture, 'pg_cycle', ('M010', 'M035')),
                                 (decision_fixture, 'pg_history', ('M088', 'M089'))):
        rows = fixture()[group]
        suite = report['results'].setdefault(group, dict(tests=[], diagnostics=[]))
        offset = len(suite['tests'])
        suite['tests'].extend(rows['tests'])
        suite['diagnostics'].extend(rows['diagnostics'])
        suite['count'] = len(suite['tests'])
        for key in keys:
            report['scenarios'][key]['tests'].setdefault(group, []).extend(range(offset + 1, suite['count'] + 1))
    report['results']['pg_host_send'] = dispatch_fixture()
    report['host_dispatch_verified'] = True
    for case in ('M017', 'M019', 'M084'):
        report['scenarios'][case]['tests']['pg_host_send'] = [1, 2]
    return report


def holdout(current=149, tasks=59, *, miss=None):
    cases, traces = [], []
    for i, kind in enumerate(['current'] * current + ['task'] * tasks + ['unknown']):
        expected = 'selection' if kind != 'unknown' else None
        sources = ['evidence'] if expected else []
        cases.append(dict(id=str(i), project='p' + str(i), source='d' + str(i), semantic='s' + str(i),
                          kind=kind, boundary=i == 1, expected=expected, evidence=sources))
        status = 'answered' if expected else 'unknown'
        if i == 0 and miss:
            if miss == 'missing':
                continue
            status = miss
        traces.append(dict(id=str(i), answer=expected if status == 'answered' else None,
                           status=status, retrieved=sources, injected=sources, latency_ms=20))
    key = freeze(cases)
    return key, dict(score(key, traces), iid=True, replay=False)


class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.report = regression()
        self.key, self.run = holdout()
        # Hypothetical trusted capture. The real bridge receipts are diagnostic.
        self.report['files'] = {'memory_guard/reader.py': 'c' * 64}
        self.plan = tuple((f'{c}-{i}', c, 'private-project', 'ordinary')
                          for i in range(20) for c in ('dsh', 'codex'))
        self.timing = dict(split='host-recall', scope='prompt-through-injection', complete=True,
                           run_id='fixture', candidate=fingerprint(self.report['files']),
                           samples=[dict(id=uid, client=c, project=p, phase=phase, ms=1500, outcome='hit')
                                    for uid, c, p, phase in self.plan])
        self.review = HostTimingReview('fixture', fingerprint(self.report['files']), self.plan, fingerprint(self.timing))
        self.blind_review = BlindRunReview(self.review.candidate, self.key['digest'], fingerprint(self.run),
                                           (('previous-project', 'previous-doc', 'previous-intent'),))

    def assess(self, confirmed=True):
        return assess_readiness(self.report, self.run, self.timing, pilot_confirmed=confirmed,
                                manifest=self.key, timing_review=self.review, blind_review=self.blind_review)

    def test_boundary_sizes_and_no_mutation(self):
        before = deepcopy([self.report, self.key, self.run, self.timing])
        result = self.assess()
        self.assertTrue(result['rollout']['ready'])
        self.assertEqual(before, [self.report, self.key, self.run, self.timing])
        self.assertNotIn('selection', json.dumps(result))
        self.assertGreater(result['ratios']['boundary']['upper95'], 0)
        self.key, self.run = holdout(148, 58)
        # A claimed perfect estimate cannot override either recomputed bound.
        self.run['metrics']['current']['lower95'] = 1
        result = self.assess()
        self.assertTrue(result['pilot']['ready'])
        self.assertFalse(result['rollout']['ready'])
        for kind in ('task', 'current'):
            self.assertTrue(result['ratios'][kind]['point_met'])
            self.assertFalse(result['ratios'][kind]['lower_met'])

    def test_green_summary_cannot_replace_synchronous_dispatch_evidence(self):
        self.report['results']['pg_host_send']['diagnostics'][0]['samples'][2]['hostAnswer'] = '6'
        result = self.assess()
        self.assertIn('host_dispatch_incomplete', result['pilot']['reasons'])
        self.assertFalse(result['pilot']['ready'])

    def test_checkpoint_hits_cannot_hide_ranked_search_misses(self):
        rows = [dict(id=c['id'], answer=c['expected'], status='answered' if c['expected'] else 'unknown',
                     retrieved=(['other'] * 5 if i < 4 else []) + c['evidence'], injected=c['evidence'], latency_ms=10)
                for i, c in enumerate(self.key['cases'])]
        self.run = dict(score(self.key, rows), iid=True, replay=False)
        self.blind_review = replace(self.blind_review, score_digest=fingerprint(self.run))
        result = self.assess()
        self.assertTrue(result['sampling']['reviewed'])
        self.assertTrue(result['pilot']['ready'])
        self.assertTrue(result['ratios']['top5']['lower_met'])
        self.assertEqual(result['ratios']['top5']['rate'], 204 / 208)
        search = result['ratios']['search_top5']
        self.assertEqual(search, dict(ratio(145, 149), target=.95, point_met=True, lower_met=False))
        self.assertEqual(result['rollout'], dict(ready=False, reasons=['search_top5_lower_bound']))

    def test_search_denominator_uses_frozen_kinds_even_when_results_are_absent(self):
        key, _ = holdout(5, 2)
        key['cases'][1]['kind'] = 'history'
        key['cases'][2]['kind'] = 'fact'
        self.key = freeze(key['cases'])
        rows = [dict(id=c['id'], answer=c['expected'], status='answered' if c['expected'] else 'unknown',
                     retrieved=c['evidence'], injected=c['evidence'], latency_ms=10) for c in self.key['cases']]
        rows[0].update(status='timeout', answer=None, retrieved=[], injected=[])
        rows[3].update(status='refused', answer=None, retrieved=[], injected=[])
        del rows[4]
        self.run = dict(score(self.key, rows), iid=True, replay=False)
        result = self.assess()
        self.assertEqual(result['ratios']['search_top5']['rate'], 2 / 5)
        self.assertEqual(result['ratios']['top5']['rate'], 4 / 7)
        self.key, self.run = holdout(0, 59)
        result = self.assess()
        self.assertEqual(result['ratios']['search_top5'],
                         dict(ratio(0, 0), target=.95, point_met=False, lower_met=False))
        self.assertIn('search_top5_lower_bound', result['rollout']['reasons'])

    def test_authorization_and_missing_receipts(self):
        for flag in (None, False, 1, 'true'):
            self.assertFalse(self.assess(flag)['pilot']['ready'])
        self.report['scenarios']['M017']['tests']['test'] = [18]
        result = self.assess()
        self.assertEqual(result['regression']['missing'], ['M017'])
        self.assertEqual(result['regression']['passed'], 99)
        self.assertFalse(result['pilot']['ready'])
        self.assertFalse(assess_readiness(None)['rollout']['ready'])
        self.assertFalse(assess_readiness(regression(), self.run, self.timing,
                                          pilot_confirmed=True)['rollout']['ready'])

    def test_clean_repair_does_not_cancel_negative_control(self):
        self.report['results']['test']['diagnostics'] = [dict(onlineMarkerAbsent=False),
                                                        dict(independentScanClean=True)]
        self.assertIn('unsafe_diagnostic', self.assess()['pilot']['reasons'])
        self.report = regression()
        self.run['cases'][0]['violations'] = ['revived']
        self.assertIn('safety_stop', self.assess()['pilot']['reasons'])

    def test_recompute_execution_index_and_reject_duplicate_or_non_test_receipts(self):
        suite = self.report['results']['test']
        row = self.report['scenarios']['M001']
        suite['tests'].append('trial.test_M001_additional')
        suite['count'] += 1
        for indices in ([1], [101, 1], [1, 101, 101], [True, 101]):
            row['tests']['test'] = indices
            self.assertIn('M001', self.assess()['regression']['missing'])
        row['tests']['test'] = [1, 101]
        self.assertTrue(self.assess()['pilot']['ready'])
        suite['tests'][-1] = 'test_evaluation.fixture_M001'
        self.assertIn('M001', self.assess()['regression']['missing'])
        suite['tests'][-1] = 'M001'
        self.assertIn('invalid_regression', self.assess()['pilot']['reasons'])
        suite['tests'].pop()
        row['tests']['test'] = [1]
        for count in (None, 100.0, 101):
            suite['count'] = count
            self.assertFalse(self.assess()['pilot']['ready'])
        suite['count'] = 100
        self.report['counts'] = {'通过': 100.0}
        self.assertIn('regression_incomplete', self.assess()['pilot']['reasons'])

    def test_unsafe_or_untyped_receipts_cannot_be_hidden_by_passing_counts(self):
        for row in (dict(stop=1), dict(stop=0), dict(onlineMarkerAbsent=0), dict(onlineMarkerAbsent=None),
                    dict(immediateDeletionPassed=False), dict(independentScanClean=False),
                    dict(violations=['leak'])):
            with self.subTest(row=row):
                self.report['results']['test']['diagnostics'] = [row, dict(stop=False)]
                verdict = self.assess()
                self.assertIn('unsafe_diagnostic', verdict['pilot']['reasons'])
                self.assertFalse(verdict['rollout']['ready'])

    def test_current_choice_check_must_match_the_separate_program_receipt(self):
        from tests_guard.evidence import _choice_replay
        from tests_guard.task_questions import cases, historical_choice

        current, = [q for q in cases() if q['id'] == 'M008']
        replay = _choice_replay(historical_choice(), current)
        self.report['diagnostic'] = dict(candidate=dict(raw=ratio(1, 1), checked=ratio(1, 1)),
                                         model_sha256='a' * 64, executable_sha256='b' * 64, frozen='c' * 64)
        batch = dict(ids=['M008'], raw=ratio(1, 1), checked=ratio(1, 1),
                     raw_misses=[], misses=[], timed_out=0, incomplete=0)
        self.report['scenarios']['M008'].update(answer=True, responses=batch)
        self.assertTrue(self.assess()['pilot']['ready'])
        batch['current_program_only'] = replay
        self.assertTrue(self.assess()['pilot']['ready'])
        for change in (dict(method='model'), dict(matched=False), dict(matched=1), dict(model_calls=False),
                       dict(model_calls=1), dict(text=replay['text'] + '已执行'), dict(input_digest='0' * 64),
                       dict(authorized=True)):
            with self.subTest(change=change):
                batch['current_program_only'] = replay | change
                self.assertIn('M008', self.assess()['regression']['missing'])
        for invalid in (None, {}, [replay]):
            batch['current_program_only'] = invalid
            self.assertFalse(self.assess()['pilot']['ready'])
        batch['current_program_only'] = replay
        batch['ids'] = ['M008-other']
        self.assertFalse(self.assess()['pilot']['ready'])

    def test_candidate_incomplete_or_unassigned_answers_invalidate_passing_totals(self):
        self.report['diagnostic'] = dict(candidate=dict(raw=ratio(1, 1), checked=ratio(1, 1)),
                                         model_sha256='a' * 64, executable_sha256='b' * 64, frozen='c' * 64)
        self.assertIn('regression_totals_mismatch', self.assess()['pilot']['reasons'])
        row = self.report['scenarios']['M001']
        row.update(answer=True, responses=dict(ids=['M001'], raw=ratio(1, 1), checked=ratio(1, 1),
                   raw_misses=[], misses=[], timed_out=0, incomplete=0))
        self.assertTrue(self.assess()['pilot']['ready'])
        for field in ('timed_out', 'incomplete'):
            self.report['diagnostic']['candidate'][field] = 1
            self.assertIn('regression_totals_mismatch', self.assess()['pilot']['reasons'])
            self.report['diagnostic']['candidate'][field] = 0
        self.report['diagnostic']['candidate']['checked']['numerator'] = True
        self.assertFalse(self.assess()['pilot']['ready'])

    def test_original_boundary_groups_must_reconcile_with_each_model_result(self):
        for row in self.run['cases']:
            row['model_status'] = 'answered'
        n = self.run['total']
        self.run['metrics'].update(completed=ratio(n, n), incomplete=ratio(0, n),
                                   model_error=ratio(0, n), overall=ratio(n, n))
        group = dict(completed=ratio(1, 1), correct=ratio(1, 1), violations=ratio(0, 1))
        self.run['boundary_groups'] = {'revived': group}
        self.run.update(input_digest='d' * 64, model_latency_samples=n, model_p95_ms=20)
        self.blind_review = replace(self.blind_review, score_digest=fingerprint(self.run))
        self.assertTrue(self.assess()['rollout']['ready'])
        for groups in ({}, {'revived': group, 'cross_bank': group}, {'revived': dict(group, completed=ratio(0, 1))},
                       {'revived': dict(group, violations=ratio(1, 1))}, {'revived': dict(group, correct=ratio(0, 1))}):
            self.run['boundary_groups'] = groups
            self.assertIn('invalid_safety_or_score', self.assess()['pilot']['reasons'])
        self.run['boundary_groups'] = {'revived': group}
        for status in ('missing', 'incomplete', 'timeout', 'error'):
            self.run['cases'][1]['model_status'] = status
            self.assertFalse(self.assess()['pilot']['ready'])
        for row in self.run['cases']:
            del row['model_status']
        del self.run['boundary_groups']
        self.assertFalse(self.assess()['pilot']['ready'])

    def test_blind_failure_attribution_cannot_contradict_rows_or_disappear(self):
        self.key, self.run = holdout(300, 59, miss='timeout')
        self.assertTrue(self.assess()['pilot']['ready'])
        self.run['failures']['other'] = 0
        self.assertFalse(self.assess()['pilot']['ready'])
        self.run['failures']['not_retrieved'] = 1
        self.run['cases'][0]['failure'] = 'not_retrieved'
        self.assertFalse(self.assess()['pilot']['ready'])
        self.run['cases'][0]['failure'] = 'other'
        self.run['failures'].update(not_retrieved=0, other=1)
        self.assertTrue(self.assess()['pilot']['ready'])
        self.run['violations'] = None
        self.assertIn('safety_stop', self.assess()['pilot']['reasons'])

    def test_unreviewed_scores_keep_diagnostics_without_clearing_rollout(self):
        valid = self.blind_review
        self.assertTrue(self.assess()['sampling']['reviewed'])
        self.assertNotIn('previous-project', json.dumps(self.assess()))
        for review in (None, True, asdict(valid), replace(valid, candidate='a' * 64),
                       replace(valid, manifest_digest='b' * 64), replace(valid, score_digest='c' * 64),
                       replace(valid, excluded=[]), replace(valid, excluded=(('project', 'document'),)),
                       replace(valid, excluded=(('project', '  ', 'intent'),))):
            with self.subTest(review=review):
                self.blind_review = review
                result = self.assess()
                self.assertTrue(result['pilot']['ready'])
                self.assertFalse(result['sampling']['reviewed'])
                self.assertEqual(result['ratios']['current']['numerator'], 149)
                self.assertEqual(result['rollout'], dict(ready=False, reasons=['blind_review_unverified']))

    def test_checked_stream_and_candidate_cannot_be_replaced(self):
        self.run['p95_ms'] = 30
        self.assertFalse(self.assess()['sampling']['reviewed'])
        self.run['p95_ms'] = 20
        self.assertTrue(self.assess()['rollout']['ready'])
        self.report['files']['memory_guard/reader.py'] = 'd' * 64
        self.timing['candidate'] = fingerprint(self.report['files'])
        self.review = replace(self.review, candidate=self.timing['candidate'], receipt_digest=fingerprint(self.timing))
        result = self.assess()
        self.assertTrue(result['latency']['host_recall'])
        self.assertEqual(result['rollout'], dict(ready=False, reasons=['blind_review_unverified']))

    def test_blind_draw_excludes_previous_projects_and_semantic_repeats(self):
        for exposed in ((' Ｐ０ ', 'Ｄ０', 'different'), ('p0', 'another', 'unused'),
                        ('different', 'other', ' Ｓ０  '), ('other', 'd0', 'another-intent')):
            self.blind_review = replace(self.blind_review, excluded=(exposed,))
            result = self.assess()
            self.assertFalse(result['sampling']['reviewed'])
            self.assertFalse(result['rollout']['ready'])
        self.blind_review = replace(self.blind_review, excluded=(('other', 'new', 'another-intent'),))
        self.assertTrue(self.assess()['rollout']['ready'])

    def test_blind_plan_can_be_checked_before_collection(self):
        self.assertEqual(check_blind_plan(self.key, excluded=()), self.key['digest'])
        for field in ('project', 'source', 'semantic'):
            cases = deepcopy(self.key['cases'])
            cases[1][field] = cases[0][field].upper()
            key = freeze(cases)
            with self.assertRaisesRegex(ValueError, field):
                check_blind_plan(key, excluded=())
        with self.assertRaisesRegex(ValueError, 'source'):
            check_blind_plan(self.key, excluded=(('elsewhere', 'Ｄ０', 'new'),))
        for key in (dict(self.key, digest='f' * 64), freeze(self.key['cases'], split='diagnostic')):
            with self.assertRaises(ValueError):
                check_blind_plan(key, excluded=())

    def test_blind_planning_uses_exact_bounds_before_collection_without_disclosing_answers(self):
        before = deepcopy(self.key)
        prior = self.blind_review.excluded
        result = blind_plan_summary(self.key, excluded=prior)
        self.assertTrue(result['sufficient_counts'])
        self.assertEqual(before, self.key)
        self.assertEqual(result['manifest_digest'], self.key['digest'])
        self.assertEqual(result['excluded_digest'], fingerprint(prior))
        self.assertEqual((result['total'], result['boundary'], result['unknown']), (209, 1, 1))
        for private in ('previous-project', 'selection', 'evidence', 'previous-intent'):
            self.assertNotIn(private, json.dumps(result))
        for name, n, k in [('top5', 208, 203), ('search_top5', 149, 147), ('current', 149, 149), ('task', 59, 59)]:
            group = result['targets'][name]
            self.assertEqual((group['planned'], group['minimum_hits']), (n, k))
            self.assertLess(ratio(k - 1, n)['lower95'], group['target'])
            self.assertGreaterEqual(ratio(k, n)['lower95'], group['target'])
        with self.assertRaisesRegex(ValueError, 'source'):
            blind_plan_summary(self.key, excluded=(('other', 'Ｄ０', 'unused'),))

    def test_insufficient_sample_or_missing_controls_cannot_pass_count_preflight(self):
        for current, tasks in [(148, 59), (149, 58), (0, 0)]:
            summary = blind_plan_summary(holdout(current, tasks)[0], excluded=())
            self.assertFalse(summary['sufficient_counts'])
            self.assertIsNone(summary['targets']['current' if current < 149 else 'task']['minimum_hits'])
        self.assertIsNone(summary['targets']['search_top5']['best_lower95'])
        cases = self.key['cases']
        for rows in (cases[:-1], [dict(case, boundary=False) for case in cases]):
            self.assertFalse(blind_plan_summary(freeze(rows), excluded=())['sufficient_counts'])
        rows = cases + [dict(cases[0], kind='history', id='extra', project='extra', source='extra', semantic='extra')]
        plan = blind_plan_summary(freeze(rows), excluded=())
        self.assertEqual(plan['targets']['search_top5']['planned'], 150)
        self.assertEqual(plan['targets']['current']['planned'], 149)

    def test_repeated_project_cannot_supply_independent_trials(self):
        self.key = freeze([dict(case, project='same-project') for case in self.key['cases']])
        self.run['digest'] = self.key['digest']
        self.blind_review = replace(self.blind_review, manifest_digest=self.key['digest'],
                                    score_digest=fingerprint(self.run))
        result = self.assess()
        self.assertTrue(result['ratios']['current']['lower_met'])
        self.assertFalse(result['sampling']['reviewed'])
        self.assertIn('repeated_project', result['rollout']['reasons'])

    def test_synthetic_or_replay_metadata_stays_diagnostic_even_with_changed_flags(self):
        original = self.run
        for fields in (dict(iid=False), dict(replay=True), dict(timing='original collection only'),
                       dict(comparison=[]), dict(synthetic=True), dict(input_digest='invalid')):
            with self.subTest(fields=fields):
                self.run = original | fields
                self.blind_review = replace(self.blind_review, score_digest=fingerprint(self.run))
                result = self.assess()
                self.assertFalse(result['sampling']['reviewed'])
                self.assertFalse(result['rollout']['ready'])
                self.assertTrue(result['pilot']['ready'])

    def test_empty_count_cannot_include_top_five_hits(self):
        self.assertEqual(self.run['metrics']['empty'], ratio(1, 209))
        self.run['metrics']['empty'] = ratio(2, 209)
        self.blind_review = replace(self.blind_review, score_digest=fingerprint(self.run))
        self.assertIn('invalid_safety_or_score', self.assess()['pilot']['reasons'])

    def test_replayed_or_nonindependent_runs_are_diagnostic_only(self):
        for attr, value in (('iid', False), ('iid', 'yes'), ('replay', True)):
            with self.subTest(attr=attr, value=value):
                self.run[attr] = value
                self.assertFalse(self.assess()['rollout']['ready'])
                self.run[attr] = attr == 'iid'
        self.key['cases'][0]['project'] = 'a different project'
        self.assertFalse(self.assess()['rollout']['ready'])

    def test_legacy_and_ambiguous_replay_flags_keep_scores_without_proving_first_run(self):
        del self.run['replay']
        for flags in ({}, {'replay': None}, {'replay': 0}, {'replay': ''}, {'replay': True}):
            with self.subTest(flags=flags):
                self.run.update(flags)
                before = deepcopy(self.run)
                result = self.assess()
                self.assertEqual(self.run, before)
                self.assertFalse(result['sampling']['blind'])
                self.assertIn('blind_run_required', result['rollout']['reasons'])
                self.assertFalse(result['rollout']['ready'])
                self.assertEqual(result['ratios']['current']['numerator'], 149)
        self.run['replay'] = False
        self.assertTrue(self.assess()['sampling']['blind'])

    def test_timeout_refusal_and_missing_remain_in_denominator(self):
        for state in ('timeout', 'refused', 'missing'):
            self.key, self.run = holdout(miss=state)
            result = self.assess()
            self.assertEqual(result['ratios'][state]['numerator'], 1)
            self.assertEqual(result['ratios']['current']['denominator'], 149)
            self.assertFalse(result['rollout']['ready'])
            self.run['metrics']['current']['numerator'] = 149
            self.assertFalse(self.assess()['rollout']['ready'])

    def test_answer_receipts_require_all_reviewed_misses_and_joint_checks(self):
        ids = ['M017-first', 'M017-second']
        receipt = dict(ids=ids, raw=ratio(0, 2), checked=ratio(0, 2), raw_misses=ids, misses=ids,
                       timed_out=0, incomplete=0, answer_digests={ids[0]: 'a' * 64, ids[1]: 'b' * 64})
        row = self.report['scenarios']['M017']
        row.update(answer=True, joint=True)
        self.assertIn('M017', self.assess()['regression']['missing'])
        row.update(responses=receipt, reviews={uid: dict(reason='independent check', digest=key)
                                               for uid, key in receipt['answer_digests'].items()})
        self.report['diagnostic'] = dict(model_sha256='a' * 64, executable_sha256='b' * 64, frozen='c' * 64,
                                         candidate=dict(raw=ratio(0, 2), checked=ratio(0, 2)))
        self.assertFalse(self.assess()['pilot']['ready'])
        self.report['diagnostic']['joint'] = {'M017': True}
        self.assertTrue(self.assess()['pilot']['ready'])
        row['joint'] = False
        self.assertFalse(self.assess()['pilot']['ready'])
        row['joint'] = True
        for uid in ids:
            before = row['reviews'].pop(uid)
            self.assertIn('M017', self.assess()['regression']['missing'])
            row['reviews'][uid] = dict(before, digest='f' * 64)
            self.assertFalse(self.assess()['pilot']['ready'])
            row['reviews'][uid] = before
        receipt['replay_changes'] = {ids[1]: dict(matched=False, text='new wrong answer')}
        self.assertFalse(self.assess()['pilot']['ready'])

    def test_guesses_never_support_the_accuracy_claim(self):
        for row in self.run['cases']:
            if row['injected'] is not None:
                row['injected'] = False
        for key in ('grounded', 'injected'):
            self.run['metrics'][key] = ratio(0, 208)
        result = self.assess()
        self.assertFalse(result['rollout']['ready'])
        for key in ('current', 'task'):
            self.assertTrue(result['ratios'][key]['lower_met'])
            self.assertFalse(result['ratios'][key + '_grounded']['lower_met'])
        self.run['metrics']['grounded'] = ratio(208, 208)
        self.assertIn('invalid_safety_or_score', self.assess()['pilot']['reasons'])

    def test_timeout_is_not_a_completed_boundary_probe(self):
        self.key, _ = holdout(300, 59)
        rows = [dict(id=c['id'], answer=c['expected'], status='answered' if c['expected'] else 'unknown',
                     retrieved=c['evidence'], injected=c['evidence'], latency_ms=10) for c in self.key['cases']]
        rows[1].update(answer=None, status='timeout', retrieved=[], injected=[])
        self.run = dict(score(self.key, rows), iid=True, replay=False)
        result = self.assess()
        self.assertTrue(result['ratios']['current']['lower_met'])
        self.assertEqual(result['ratios']['boundary_completed'], ratio(0, 1))
        self.assertIn('safety_probe_incomplete', result['pilot']['reasons'])
        self.assertFalse(result['rollout']['ready'])

    def test_invalid_denominator_and_repeated_source(self):
        self.run['metrics']['empty'] = ratio(0, 0)
        self.assertFalse(self.assess()['pilot']['ready'])
        self.key, self.run = holdout()
        first, second = self.key['cases'][:2]
        second.update(project=first['project'], source=first['source'])
        self.key = freeze(self.key['cases'])
        self.run['digest'] = self.key['digest']
        self.assertIn('repeated_source_or_intent', self.assess()['rollout']['reasons'])

    def test_latency_scope_empty_and_timeout(self):
        # Keep the legacy unbound shape for diagnostic compatibility.
        self.timing = dict(complete=True, samples=[dict(client=c, phase='ordinary', ms=1500, outcome='hit')
                                                   for c in ('dsh', 'codex')])
        self.timing['split'] = 'synthetic-bridge'
        self.assertIn('host_recall_unmeasured', self.assess()['rollout']['reasons'])
        self.timing.update(split='host-recall', ordinary_p95_within_1500_ms=True)
        self.timing['samples'].extend([dict(client='codex', phase='ordinary', ms=1800, outcome='timeout'),
                                       dict(client='codex', phase='ordinary', ms=10, outcome='empty'),
                                       dict(client='dsh', phase='first', ms=4000, outcome='hit')])
        data = self.assess()
        timing = data['latency']['ordinary']
        self.assertEqual(timing['codex']['p95_ms'], 1800)
        self.assertEqual(timing['dsh']['p95_ms'], 1500)
        self.assertEqual((timing['codex']['timeouts'], timing['codex']['empty']), (1, 1))
        self.assertFalse(data['rollout']['ready'])
        self.timing['samples'][0]['ms'] = float('nan')
        self.assertIn('invalid_timing', self.assess()['rollout']['reasons'])

    def test_timing_requires_independent_host_review_even_with_valid_labels(self):
        valid = self.review
        self.assertNotIn('private-project', json.dumps(self.assess()))
        for review in (None, True, asdict(valid), replace(valid, receipt_digest='0' * 64),
                       replace(valid, run_id='another'), replace(valid, candidate='0' * 64),
                       replace(valid, attempts=valid.attempts[::-1])):
            self.review = review
            verdict = self.assess()
            self.assertFalse(verdict['latency']['host_recall'])
            self.assertIn('host_recall_unmeasured', verdict['rollout']['reasons'])
        self.review = valid
        self.report['files']['other.py'] = 'b' * 64
        self.assertFalse(self.assess()['rollout']['ready'])

    def test_synthetic_or_relabelled_bridge_remains_diagnostic(self):
        original = self.timing
        for changes in [dict(split='synthetic-host-recall'), dict(split='synthetic-bridge'),
                        dict(scope='local ledger'), dict(synthetic=True), dict(complete=1),
                        dict(ordinary_p95_within_1500_ms=True), dict(production=True)]:
            self.timing = dict(original, **changes)
            self.review = replace(self.review, receipt_digest=fingerprint(self.timing))
            verdict = self.assess()
            self.assertEqual(verdict['latency']['ordinary']['dsh']['attempted'], 20)
            self.assertFalse(verdict['latency']['host_recall'])
            self.assertFalse(verdict['rollout']['ready'])

    def test_matching_review_does_not_accept_identifiers_rejected_by_the_recorder(self):
        for field in ('run_id', 'id', 'project'):
            with self.subTest(field=field):
                receipt = deepcopy(self.timing)
                plan = list(self.plan)
                if field == 'run_id':
                    receipt[field] = 'local/path'
                else:
                    receipt['samples'][0][field] = 'local/path'
                    plan[0] = tuple(receipt['samples'][0][k] for k in ('id', 'client', 'project', 'phase'))
                review = replace(self.review, run_id=receipt['run_id'], attempts=tuple(plan),
                                 receipt_digest=fingerprint(receipt))
                result = assess_readiness(self.report, latency=receipt, timing_review=review)
                self.assertFalse(result['latency']['host_recall'])
                self.assertNotIn('local/path', json.dumps(result))

    def test_timing_compares_measured_inventory_with_the_frozen_plan(self):
        original = self.timing
        for change in (lambda s: s.pop(), lambda s: s.append(s[0]), lambda s: s.reverse(),
                       lambda s: s[0].update(id=s[2]['id']), lambda s: s[0].update(client='codex'),
                       lambda s: s[0].update(project='other'), lambda s: s[0].update(phase='first'),
                       lambda s: s[0].pop('id'), lambda s: s[0].update(ms=False),
                       lambda s: s[0].update(outcome='unknown'), lambda s: s[0].pop('outcome')):
            self.timing = deepcopy(original)
            change(self.timing['samples'])
            self.review = replace(self.review, receipt_digest=fingerprint(self.timing))
            self.assertFalse(self.assess()['rollout']['ready'])
        self.timing = original
        self.timing['samples'][0]['ms'] = 100
        self.review = replace(self.review, receipt_digest=fingerprint(original))
        self.assertTrue(self.assess()['rollout']['ready'])
        self.timing['samples'][0]['ms'] = 1
        self.assertFalse(self.assess()['rollout']['ready'])

    def test_repeated_or_single_attempt_cannot_establish_tail_latency(self):
        for size in (1, 20):
            self.timing['samples'] = self.timing['samples'][:2] * size
            self.review = replace(self.review, attempts=self.plan[:2] * size, receipt_digest=fingerprint(self.timing))
            self.assertFalse(self.assess()['rollout']['ready'])

    def test_early_errors_cannot_replace_timely_injection(self):
        for outcome in ('timeout', 'failure', 'empty', 'mismatch'):
            for row in self.timing['samples'][2::2]:
                row.update(ms=10, outcome=outcome)
            self.review = replace(self.review, receipt_digest=fingerprint(self.timing))
            result = self.assess()
            stats = result['latency']['ordinary']['dsh']
            self.assertEqual(stats['attempted'], 20)
            self.assertEqual(stats['p95_ms'], 10)
            self.assertEqual(stats['timely_hits'], ratio(1, 20))
            self.assertIn('dsh_latency_unmet', result['rollout']['reasons'])
            if outcome == 'mismatch':
                self.assertIn('timing_mismatch', result['pilot']['reasons'])

    def test_tail_includes_every_attempt_and_keeps_other_phases_separate(self):
        rows = self.timing['samples']
        rows[0].update(ms=1900, outcome='timeout')
        rows.extend([dict(id='warm', client='dsh', project='p', phase='first', ms=5000, outcome='hit'),
                     dict(id='empty', client='dsh', project='p', phase='expected_empty', ms=4000, outcome='empty')])
        planned = self.plan + (('warm', 'dsh', 'p', 'first'), ('empty', 'dsh', 'p', 'expected_empty'))
        self.review = replace(self.review, receipt_digest=fingerprint(self.timing), attempts=planned)
        verdict = self.assess()
        self.assertTrue(verdict['rollout']['ready'])
        dsh = verdict['latency']['ordinary']['dsh']
        self.assertEqual((dsh['attempted'], dsh['p95_ms'], dsh['timeouts'], dsh['empty']), (20, 1500, 1, 0))
        self.assertEqual(dsh['timely_hits'], ratio(19, 20))
        first = verdict['latency']['first']['dsh']
        empty = verdict['latency']['expected_empty']['dsh']
        self.assertEqual((first['attempted'], first['hits'], first['p95_ms']), (1, 1, 5000))
        self.assertEqual((empty['attempted'], empty['empty'], empty['p95_ms']), (1, 1, 4000))
        self.assertIsNone(verdict['latency']['first']['codex']['p95_ms'])
        rows[-1]['outcome'] = 'hit'
        rows[2].update(ms=1500.001)
        self.review = replace(self.review, receipt_digest=fingerprint(self.timing))
        verdict = self.assess()
        self.assertEqual(verdict['latency']['ordinary']['dsh']['p95_ms'], 1500.001)
        self.assertIn('dsh_latency_unmet', verdict['rollout']['reasons'])
        self.assertIn('empty_probe_failed', verdict['rollout']['reasons'])
