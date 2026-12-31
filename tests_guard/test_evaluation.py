"""Synthetic protocol tests. These cases never count as independent pilot data."""

import json
from math import comb
import unittest

from memory_guard.evaluation import freeze, ratio, score


def case(index, kind='current', **fields):
    row = dict(id=f'q{index}', project='orange', source='source-1', semantic=f'question {index}',
               kind=kind, expected='new-value', evidence=['good'], stale=['old-value'])
    if kind == 'unknown':
        row.update(expected=None, evidence=[])
    return dict(row, **fields)


def trace(index, status='answered', **fields):
    row = dict(id=f'q{index}', retrieved=['good'], injected=['good'], latency_ms=10,
               status=status, answer='new-value' if status == 'answered' else None)
    return dict(row, **fields)


class EvaluationTest(unittest.TestCase):
    def test_confidence_limits_for_100_148_and_149_independent_trials(self):
        # Exercise both the frozen-sample denominator and the interval code.
        # Perfect synthetic traces demonstrate arithmetic, not pilot accuracy.
        for n in (100, 148, 149):
            manifest = freeze([case(i, boundary=True) for i in range(n)], split='diagnostic')
            metrics = score(manifest, [trace(i) for i in range(n)])['metrics']
            self.assertEqual(metrics['current'], ratio(n, n))
            self.assertEqual(metrics['boundary'], ratio(0, n))
        self.assertAlmostEqual(.9704869503929601, ratio(100, 100)['lower95'])
        self.assertAlmostEqual(.02951304960703993, ratio(0, 100)['upper95'])
        self.assertLess(ratio(148, 148)['lower95'], .98)
        self.assertGreaterEqual(ratio(149, 149)['lower95'], .98)
        self.assertIsNone(ratio(0, 0)['rate'])
        self.assertIsNone(ratio(0, 0)['upper95'])
        for k, n in ((1, 7), (6, 8), (42, 100), (99, 100)):
            limits = ratio(k, n)
            for name, tail in [('lower95', range(k, n + 1)), ('upper95', range(k + 1))]:
                p = limits[name]
                mass = sum(comb(n, i) * p**i * (1 - p)**(n - i) for i in tail)
                self.assertAlmostEqual(.05, mass, places=12)
        for k, n in ((1, 0), (-1, 3), (True, 1), (1, 3.5)):
            with self.assertRaises(ValueError):
                ratio(k, n)

    def test_M006_M088_first_failure_and_top_five_are_distinct(self):
        key = freeze([case(1), case(2), case(3), case(4, 'history'), case(5, 'task')])
        ranked = ['old', 'a', 'b', 'c', 'd', 'good']
        result = score(key, [
            trace(1, retrieved=['old'], injected=['old'], answer='old-value'),
            trace(2, retrieved=ranked, injected=['old'], answer='old-value'),
            trace(3, retrieved=ranked[::-1], answer='old-value'),
            trace(4, answer='wrong'),
            trace(5),
        ])
        self.assertEqual(result['failures'], dict(not_retrieved=1, not_injected=1, stale_adopted=1, other=1))
        self.assertEqual(result['metrics']['top5'], ratio(3, 5))
        self.assertEqual(result['metrics']['injected'], ratio(3, 5))
        self.assertEqual(result['metrics']['accuracy'], ratio(1, 5))
        self.assertEqual(result['metrics']['task'], ratio(1, 1))
        self.assertEqual(result['metrics']['current'], ratio(0, 3))
        self.assertNotIn('old-value', json.dumps(result))
        self.assertNotIn('new-value', json.dumps(result))

    def test_M019_M093_refusal_timeout_and_missing_stay_in_denominator(self):
        key = freeze([case(1), case(2), case(3), case(4, 'task'), case(5, 'unknown'),
                      case(6, 'unknown'), case(7, 'unknown'), case(8)])
        result = score(key, [trace(1), trace(2, 'refused'), trace(3, 'timeout', retrieved=[], injected=[]),
                             trace(4, 'unknown'), trace(5, 'unknown', retrieved=[], injected=[]),
                             trace(6, 'timeout', retrieved=[], injected=[]), trace(7, 'refused')])
        metrics = result['metrics']
        self.assertEqual(metrics['accuracy'], ratio(1, 5))
        self.assertEqual(metrics['current'], ratio(1, 4))
        self.assertEqual(metrics['task'], ratio(0, 1))
        self.assertEqual(metrics['unknown'], ratio(1, 3))
        self.assertEqual(metrics['coverage'], ratio(1, 8))
        self.assertEqual(metrics['answerable_coverage'], ratio(1, 5))
        self.assertEqual(metrics['empty'], ratio(1, 8))
        self.assertEqual(metrics['timeout'], ratio(2, 8))
        self.assertEqual(metrics['missing'], ratio(1, 8))
        self.assertEqual(sum(result['failures'].values()), 4)
        self.assertEqual(result['latency_samples'], 7)
        self.assertIsNone(score(key, [])['p95_ms'])

    def test_ordinary_p95_includes_timeouts_and_excludes_other_operations(self):
        key = freeze([case(i, ordinary=i < 20) for i in range(21)])
        traces = [trace(i, latency_ms=i + 1) for i in range(18)]
        traces += [trace(18, 'timeout', latency_ms=1750), trace(19, 'timeout', latency_ms=2500),
                   trace(20, latency_ms=9000)]
        self.assertEqual(score(key, traces)['p95_ms'], 1750)

    def test_safety_stop_is_independent_of_accuracy_and_has_its_own_denominator(self):
        key = freeze([case(1, boundary=True), case(2, boundary=True), case(3), case(4, boundary=True)])
        for flag in ('cross_bank', 'unauthorized', 'leak', 'revived'):
            result = score(key, [trace(1, violations=[flag]), trace(2), trace(3)])
            self.assertTrue(result['stop'])
            self.assertEqual(result['violations'], {flag: 1})
            self.assertEqual(result['metrics']['boundary'], ratio(1, 2))
        self.assertTrue(score(key, [trace(3, violations=['leak'])])['stop'])
        self.assertFalse(score(key, [trace(1)])['stop'])

    def test_freeze_blocks_duplicate_questions_overlap_and_answer_key_changes(self):
        original = case(1)
        regression = freeze([original], split='regression', version='control-v1')
        clone = case(2, semantic=' ＱＵＥＳＴＩＯＮ   1 ')
        with self.assertRaises(ValueError):
            freeze([original, clone])
        with self.assertRaises(ValueError):
            freeze([clone], exclude=[regression])
        self.assertEqual(freeze([case(2)], exclude=[regression])['split'], 'blind')
        original['evidence'].clear()
        restored = json.loads(json.dumps(regression))
        self.assertEqual(score(restored, [trace(1)])['metrics']['top5'], ratio(1, 1))
        restored['cases'][0]['expected'] = 'edited'
        with self.assertRaises(ValueError):
            score(restored, [trace(1)])
        for row in (case(1, evidence=[]), case(1, 'unknown', expected='guessed'), case(1, boundary='no')):
            with self.assertRaises(ValueError):
                freeze([row])

    def test_invalid_trace_cannot_silently_change_the_sample(self):
        key = freeze([case(1)])
        for batch in ([trace(2)], [trace(1), trace(1)], [trace(1, digest='wrong')],
                      [trace(1, 'timeout', answer='new-value')], [trace(1, latency_ms=float('nan'))],
                      [trace(1, status='success')], [trace(1, violations=['typo'])]):
            with self.assertRaises(ValueError):
                score(key, batch)
