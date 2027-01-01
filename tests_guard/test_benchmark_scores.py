import copy
import json
import math
import sys
import unittest
from unittest.mock import patch

from memory_guard.benchmark_scores import ScoreValidationError, score_recordings


class ScoringFieldsOnly(dict):
    def get(self, key, *default):
        if key not in {'question_id', 'haystack_session_ids', 'answer_session_ids'}:
            raise AssertionError('source body accessed')
        return super().get(key, *default)


class BenchmarkScoresTests(unittest.TestCase):
    def record(self, qid='synthetic_q', gold=None, candidates=None):
        return {'question_id': qid,
                'haystack_session_ids': candidates if candidates is not None else ['s1', 's2', 's3'],
                'answer_session_ids': gold if gold is not None else ['s1'],
                'question': 'PRIVATE_QUESTION', 'answer': 'PRIVATE_ANSWER',
                'haystack_sessions': 'PRIVATE_CONVERSATION'}

    def ranking(self, qid='synthetic_q', status='ok', retrieved=None, elapsed_ms=10):
        if retrieved is None:
            retrieved = ['s1'] if status == 'ok' else []
        return {'question_id': qid, 'status': status,
                'retrieved': retrieved, 'elapsed_ms': elapsed_ms}

    def reject(self, records, rankings):
        with self.assertRaises(ScoreValidationError) as caught:
            score_recordings(records, rankings)
        self.assertNotIn('SECRET', str(caught.exception))

    def test_single_complete_hit_and_classification(self):
        result = score_recordings([self.record()], [self.ranking()])
        summary = result['summary']
        for field in ('any_gold_hit_at_5', 'all_gold_hit_at_5', 'evidence_recall_at_5'):
            self.assertEqual(summary[field], {'numerator': 1, 'denominator': 1, 'rate': 1.0})
        self.assertEqual(summary['classification'], 'external retrieval diagnostic')
        self.assertFalse(summary['formal_acceptance'])
        self.assertFalse(summary['iid'])
        self.assertFalse(summary['final_answer_evaluation'])
        self.assertTrue(summary['attempts_private'])
        self.assertNotIn('hindsight_evaluation', summary)

    def test_any_all_and_micro_recall_have_distinct_denominators(self):
        records = [self.record('a', ['s1', 's2', 's3']), self.record('b')]
        rankings = [self.ranking('a', retrieved=['s1', 's2']), self.ranking('b')]
        result = score_recordings(records, rankings)
        summary = result['summary']
        self.assertEqual(summary['any_gold_hit_at_5']['numerator'], 2)
        self.assertEqual(summary['all_gold_hit_at_5'],
                         {'numerator': 1, 'denominator': 2, 'rate': .5})
        self.assertEqual(summary['evidence_recall_at_5'],
                         {'numerator': 3, 'denominator': 4, 'rate': .75})
        self.assertFalse(result['attempts'][0]['score']['all_gold_hit'])

    def test_failures_preserve_partial_results_and_score_zero(self):
        statuses = ['ok', 'empty', 'error', 'timeout']
        records = [self.record(status) for status in statuses]
        rankings = [self.ranking(status, status,
                                [] if status == 'empty' else ['s1'], index + 1)
                    for index, status in enumerate(statuses)]
        result = score_recordings(records, rankings)
        summary = result['summary']
        self.assertEqual(summary['any_gold_hit_at_5'],
                         {'numerator': 1, 'denominator': 4, 'rate': .25})
        self.assertEqual(summary['evidence_recall_at_5']['denominator'], 4)
        self.assertEqual(summary['status_counts'], dict.fromkeys(statuses, 1))
        for attempt in result['attempts'][1:]:
            self.assertEqual(attempt['score']['evidence_hits'], 0)
            self.assertFalse(attempt['score']['any_gold_hit'])
        self.assertEqual(result['attempts'][2]['retrieved'], ['s1'])
        self.assertEqual(result['attempts'][3]['retrieved'], ['s1'])
        self.assertIn('score zero', summary['failure_policy'])

    def test_abstention_is_excluded_and_never_measures_refusal(self):
        records = [self.record(), self.record('synthetic_abs', ['missing'])]
        rankings = [self.ranking(), self.ranking('synthetic_abs', 'error')]
        result = score_recordings(records, rankings)
        summary = result['summary']
        self.assertEqual(summary['questions'], 2)
        self.assertEqual(summary['answerable_questions'], 1)
        self.assertEqual(summary['abstention'],
                         {'questions': 1, 'evaluated_for_refusal': False,
                          'refusal_success_claimed': False})
        score = result['attempts'][1]['score']
        self.assertTrue(score['abstention'])
        self.assertTrue(all(score[field] is None for field in
                            ['any_gold_hit', 'all_gold_hit', 'evidence_hits', 'evidence_total']))
        self.assertEqual(summary['latency_ms']['count'], 2)
        self.assertNotIn('refusal_accuracy', summary)

    def test_all_abstention_rates_are_undefined(self):
        result = score_recordings([self.record('a_abs', [], [])],
                                  [self.ranking('a_abs', 'empty')])
        for field in ('any_gold_hit_at_5', 'all_gold_hit_at_5', 'evidence_recall_at_5'):
            self.assertEqual(result['summary'][field],
                             {'numerator': 0, 'denominator': 0, 'rate': None})

    def test_latency_includes_every_status_in_records_order(self):
        statuses = ['ok', 'empty', 'error', 'timeout']
        records = [self.record(status) for status in statuses]
        rankings = [self.ranking(status, status, elapsed_ms=value)
                    for status, value in zip(statuses, [40, 10, 0, 90])]
        result = score_recordings(records, list(reversed(rankings)))
        latency = result['summary']['latency_ms']
        self.assertEqual(latency['samples'], [40., 10., 0., 90.])
        self.assertEqual(latency['count'], 4)
        self.assertEqual(latency['mean'], 35)
        self.assertEqual(latency['min'], 0)
        self.assertEqual(latency['max'], 90)
        self.assertEqual(latency['p50'], 10)
        self.assertEqual(latency['p95'], 90)
        self.assertEqual(latency['percentile_method'], 'nearest rank')
        self.assertTrue(latency['includes_all_attempt_statuses'])

    def test_large_finite_latency_mean_stays_finite(self):
        result = score_recordings([self.record('a'), self.record('b')],
                                  [self.ranking('a', elapsed_ms=1e308),
                                   self.ranking('b', elapsed_ms=1e308)])
        self.assertTrue(math.isfinite(result['summary']['latency_ms']['mean']))
        records = [self.record(str(index)) for index in range(3)]
        rankings = [self.ranking(str(index), elapsed_ms=sys.float_info.max)
                    for index in range(3)]
        summary = score_recordings(records, rankings)['summary']
        self.assertEqual(summary['latency_ms']['mean'], sys.float_info.max)

    def test_inputs_are_unchanged_and_recordings_reorder_stably(self):
        records = [self.record('a'), self.record('b')]
        rankings = [self.ranking('b'), self.ranking('a')]
        original = copy.deepcopy((records, rankings))
        result = score_recordings(records, rankings)
        self.assertEqual((records, rankings), original)
        self.assertEqual([value['question_id'] for value in result['attempts']], ['a', 'b'])
        result['attempts'][0]['retrieved'].append('mutation')
        self.assertEqual((records, rankings), original)

    def test_source_bodies_never_accessed_or_copied(self):
        record = ScoringFieldsOnly(self.record())
        with patch('builtins.open', side_effect=AssertionError('file access')), \
                patch('socket.socket', side_effect=AssertionError('network access')):
            result = score_recordings([record], [self.ranking()])
        text = json.dumps(result)
        self.assertNotIn('PRIVATE_', text)
        self.assertNotIn('synthetic_q', json.dumps(result['summary']))

    def test_repeated_candidates_are_allowed_and_gold_stays_unique(self):
        record = self.record(candidates=['s1', 's1', 's2'])
        self.assertEqual(score_recordings([record], [self.ranking()])
                         ['summary']['any_gold_hit_at_5']['rate'], 1.0)
        record['answer_session_ids'] = ['s1', 's1']
        self.reject([record], [self.ranking()])

    def test_complete_synthetic_500_questions_and_30_abstentions(self):
        records, rankings = [], []
        for index in range(500):
            qid = f'synthetic_{index}' + ('_abs' if index < 30 else '')
            records.append(self.record(qid))
            rankings.append(self.ranking(qid))
        summary = score_recordings(records, rankings)['summary']
        self.assertEqual(summary['questions'], 500)
        self.assertEqual(summary['answerable_questions'], 470)
        self.assertEqual(summary['abstention']['questions'], 30)
        self.assertEqual(summary['latency_ms']['count'], 500)
        self.assertEqual(summary['evidence_recall_at_5']['denominator'], 470)

    def test_incomplete_duplicate_and_unknown_question_sets_reject(self):
        records = [self.record('a'), self.record('b')]
        self.reject(records, [self.ranking('a')])
        self.reject(records, [self.ranking('a'), self.ranking('a')])
        self.reject(records, [self.ranking('a'), self.ranking('SECRET_unknown')])
        self.reject([self.record('a'), self.record('a')],
                    [self.ranking('a'), self.ranking('b')])

    def test_top_five_unique_known_session_ids_are_enforced(self):
        record = self.record(candidates=[f's{i}' for i in range(6)])
        result = score_recordings([record], [self.ranking(retrieved=[f's{i}' for i in range(5)])])
        self.assertEqual(len(result['attempts'][0]['retrieved']), 5)
        for retrieved in ([f's{i}' for i in range(6)], ['s1', 's1'],
                          ['SECRET_session'], [None], [''], 's1', {'s1'}):
            with self.subTest(retrieved=retrieved):
                self.reject([record], [self.ranking(retrieved=retrieved)])

    def test_failure_partial_results_are_also_validated(self):
        for status in ('error', 'timeout'):
            self.reject([self.record()], [self.ranking(status=status, retrieved=['SECRET'])])
            self.reject([self.record()], [self.ranking(status=status, retrieved=['s1', 's1'])])

    def test_status_and_result_consistency(self):
        for status, retrieved in [('SECRET', []), (None, []), ({}, []),
                                  ('ok', []), ('empty', ['s1'])]:
            self.reject([self.record()], [self.ranking(status=status, retrieved=retrieved)])

    def test_latency_required_finite_nonnegative_and_numeric(self):
        for value in (None, -1, float('inf'), float('-inf'), float('nan'),
                      True, '10', {}, 10 ** 1000):
            for status in ('ok', 'empty', 'error', 'timeout'):
                with self.subTest(value_type=type(value), status=status):
                    self.reject([self.record()], [self.ranking(status=status, elapsed_ms=value)])
        ranking = self.ranking()
        del ranking['elapsed_ms']
        self.reject([self.record()], [ranking])

    def test_invalid_record_schema_and_gold_rejected(self):
        for field, value in [('question_id', ''), ('question_id', None),
                             ('haystack_session_ids', ['']),
                             ('haystack_session_ids', None),
                             ('answer_session_ids', []),
                             ('answer_session_ids', ['SECRET_absent']),
                             ('answer_session_ids', ['s1', 's1']),
                             ('answer_session_ids', [1])]:
            record = self.record()
            record[field] = value
            self.reject([record], [self.ranking()])
        self.reject([None], [self.ranking()])
        self.reject([self.record()], [None])

    def test_invalid_sequences_and_recording_identifiers_rejected(self):
        for records, rankings in [(None, []), ([], []), ({}, []),
                                   ([self.record()], None), ([self.record()], {})]:
            self.reject(records, rankings)
        for qid in ('', None, [], 3):
            self.reject([self.record()], [self.ranking(qid=qid)])

    def test_tuple_inputs_are_supported(self):
        result = score_recordings((self.record(),), (self.ranking(),))
        self.assertEqual(result['summary']['questions'], 1)


if __name__ == '__main__':
    unittest.main()
