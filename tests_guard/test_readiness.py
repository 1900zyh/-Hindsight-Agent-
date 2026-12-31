"""Check the read-only review with synthetic counts and no model or service."""
from copy import deepcopy
import json
import unittest

from memory_guard.evaluation import freeze, ratio, score
from memory_guard.readiness import assess_readiness


def regression():
    names = ['M%03d' % n for n in range(1, 101)]
    return dict(stop=False, counts={'通过': 100},
                scenarios={k: dict(result='通过', answer=False, requires=['test'], tests={'test': [n]})
                           for n, k in enumerate(names, 1)},
                results=dict(test=dict(tests=names, diagnostics=[])))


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
        self.timing = dict(split='host-recall', complete=True,
                           samples=[dict(client=c, phase='ordinary', ms=1500, outcome='hit')
                                    for c in ('dsh', 'codex')])

    def assess(self, confirmed=True):
        return assess_readiness(self.report, self.run, self.timing, pilot_confirmed=confirmed, manifest=self.key)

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
