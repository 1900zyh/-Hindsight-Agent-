"""Use synthetic traces only. No model, integration provider or saved run needed."""
from copy import deepcopy
import json
import unittest

from tests_guard.diagnostic_metrics import diagnostic_metrics


def _trace(tag='topic', arm='mixed', raw=('target',), sent=True, match=False,
           text='待核验', state='answered', elapsed=10):
    uid = tag + '-' + arm
    data = dict(id=uid, target='target', arm=arm, query='build?', raw_top5=list(raw), retrieved=list(raw),
                raw_top5_ids=['u' + str(i) for i in range(len(raw))], dedup_top5=list(raw),
                recall_ms=elapsed, projection_ms=elapsed * 2, source_labels=['target'] if sent else [],
                injected=['s'] if sent else [], context='{"状态":"已核验","依据":["s"]}' if sent else '')
    reply = dict(id=uid, status=state, elapsed_ms=elapsed * 3, answer=text, delivered='latest',
                 matched=match, checked=dict(matched=True))
    return data, reply


def _score(*pairs):
    q, r = zip(*pairs)
    return diagnostic_metrics(q, r)


class DiagnosticMetrics(unittest.TestCase):
    def test_pairing_preserves_denominators_and_ignores_later_replay(self):
        tag = 'M006-world_pending_43-10'
        observed = _trace(tag, 'observations', raw=(), sent=False)
        observed[1]['checked']['matched'] = False
        observed[1]['replay'] = dict(matched=True)
        selected = _trace(tag)
        before = deepcopy((observed, selected))
        report = _score(observed, selected, _trace('other', match=True))
        self.assertEqual(before, (observed, selected))
        self.assertEqual(report['total'], 3)
        self.assertEqual(report['paired']['mixed']['samples'], 1)
        self.assertEqual(report['labelled']['mixed']['samples'], 2)
        self.assertEqual(report['pending'], report['paired'])
        observation, mixed = report['paired']['observations'], report['paired']['mixed']
        self.assertEqual(observation['empty']['numerator'], 1)
        self.assertEqual(observation['checked']['failures']['not_retrieved']['numerator'], 1)
        self.assertEqual(mixed['raw']['grounded']['numerator'], 0)
        self.assertEqual(mixed['checked']['grounded']['numerator'], 1)
        self.assertEqual(mixed['raw']['unknown_prefix']['numerator'], 1)
        self.assertEqual(mixed['raw']['failures']['other']['denominator'], 1)
        self.assertAlmostEqual(mixed['checked']['matched']['lower95'], .05)
        json.dumps(report, allow_nan=False)

    def test_distinguish_missing_from_not_injected_stale_or_unobserved_tail(self):
        tag = 'M006-stale_observation-1'
        observed = _trace(tag, 'observations', raw=('summary',), sent=False, text='R103')
        mixed = _trace(tag, text='R103')
        held = _trace('held', sent=False, text='R103')
        trial = _trace('trial', text='P080')
        absent = _trace('outside', raw=list('abcde'), sent=False)
        data = _score(observed, mixed, held, trial, absent)['labelled']
        self.assertEqual(data['observations']['raw']['failures']['not_retrieved']['numerator'], 1)
        self.assertEqual(data['observations']['empty']['numerator'], 0)
        self.assertEqual(data['mixed']['raw']['first_failure'], {
            tag + '-mixed': 'stale_adopted', 'held-mixed': 'not_injected',
            'trial-mixed': 'other', 'outside-mixed': 'undetermined'})
        # A correct guess without supporting evidence is not grounded.
        self.assertEqual(data['mixed']['checked']['grounded']['numerator'], 2)

    def test_model_timeout_is_incorrect_and_not_an_empty_search(self):
        rows = [_trace(str(i), elapsed=i, match=True, state='timeout' if i == 1 else 'answered')
                for i in range(1, 21)]
        data = _score(*rows)['labelled']['mixed']
        self.assertEqual(data['model_timeout']['numerator'], 1)
        self.assertEqual(data['empty']['numerator'], 0)
        self.assertEqual(data['raw']['matched']['numerator'], 19)
        self.assertEqual(data['checked']['matched']['denominator'], 20)
        self.assertEqual(data['engine_p95_ms'], 19)
        self.assertEqual(data['projection_p95_ms'], 38)
        self.assertEqual(data['generation_p95_ms'], 57)

    def test_unknown_timeout_and_outside_are_disjoint(self):
        def row(uid, text):
            return dict(id=uid, context=text, injected=[], must=[['待核验']]), dict(
                id=uid, status='answered', matched=False, checked=dict(matched=True))
        report = _score(row('M019', '空库'), row('M093', '检索超时'), row('M092', '冲突'))
        self.assertEqual(report['outside'], ['M092'])
        self.assertEqual(report['no_evidence']['ids'], ['M019'])
        self.assertEqual(report['retrieval_timeout']['checked']['matched']['numerator'], 1)
        self.assertIsNone(report['paired']['mixed']['engine_p95_ms'])
        self.assertEqual(report['model_status']['timeout']['numerator'], 0)

    def test_bad_or_unpaired_traces_are_rejected(self):
        observed = _trace('M006-single-1', 'observations')
        mixed = _trace('M006-single-1', 'mixed')
        for args in [(observed,), (mixed,), (mixed, mixed)]:
            with self.assertRaises(ValueError):
                _score(*args)
        for field, value in [('context', ''), ('query', 'different'), ('target', 'elsewhere'),
                             ('recall_ms', -1), ('injected', []), ('raw_top5_ids', [])]:
            other = deepcopy(mixed)
            other[0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                _score(observed, other)
