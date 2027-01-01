import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

from memory_guard.benchmark_retrieval import (PARAMETERS, RetrievalValidationError,
    freeze_benchmark, project_retrieval, rank_sessions, run_benchmark,
    score_ranking, tokenize)


class GoldGuard(dict):
    def get(self, key, *default):
        if key not in {'question', 'haystack_session_ids', 'haystack_sessions'}:
            raise AssertionError('gold accessed during projection')
        return super().get(key, *default)


class BenchmarkRetrievalTests(unittest.TestCase):
    def record(self):
        return {'question_id': 'synthetic_q', 'question': 'violet',
                'question_type': 'single-session-user', 'answer': 'DO_NOT_INDEX',
                'answer_session_ids': ['s2'], 'haystack_session_ids': ['s1', 's2'],
                'haystack_sessions': [[{'role': 'user', 'content': 'green'}],
                                      [{'role': 'user', 'content': 'violet'}]]}

    def test_tokenizer_unicode_casefold(self):
        self.assertEqual(tokenize('Straße APPLE_42 中文!'), ['strasse', 'apple', '42', '中文'])

    def test_projection_excludes_all_gold(self):
        value = self.record()
        value['haystack_sessions'][0][0].update(has_answer='violet', answer='violet')
        value['haystack_dates'] = ['violet']
        projection = project_retrieval(GoldGuard(value))
        self.assertEqual(projection[2], ('user\ngreen', 'user\nviolet'))
        self.assertEqual(rank_sessions(*projection)[0]['session_id'], 's2')

    def test_gold_changes_do_not_change_ranking(self):
        value = self.record()
        first = rank_sessions(*project_retrieval(value))
        value.update(answer='green', answer_session_ids=['s1'])
        value['haystack_sessions'][0][0]['has_answer'] = True
        self.assertEqual(rank_sessions(*project_retrieval(value)), first)

    def test_identical_duplicate_sessions_merge_first_occurrence(self):
        value = self.record()
        value['haystack_session_ids'].append('s1')
        value['haystack_sessions'].append([{'role': 'user', 'content': 'green',
                                            'has_answer': 'ignored annotation'}])
        projection = project_retrieval(value)
        self.assertEqual(projection[1], ('s1', 's2'))
        self.assertEqual(projection[2], ('user\ngreen', 'user\nviolet'))

    def test_duplicate_session_turn_boundaries_must_match(self):
        value = self.record()
        value['haystack_session_ids'] = ['s1', 's1']
        value['haystack_sessions'] = [[{'role': 'a', 'content': 'b\nc\nd'}],
                                     [{'role': 'a', 'content': 'b'},
                                      {'role': 'c', 'content': 'd'}]]
        with self.assertRaises(RetrievalValidationError):
            project_retrieval(value)

    def test_bm25_numeric_formula(self):
        ranking = rank_sessions('apple', ['a', 'b'], ['apple apple', 'pear'])
        expected = math.log(2) * 2 * 2.2 / (2 + 1.2 * (.25 + .75 * 2 / 1.5))
        self.assertAlmostEqual(ranking[0]['score'], expected)
        self.assertEqual(ranking[0]['session_id'], 'a')

    def test_length_normalization_and_query_deduplication(self):
        args = (['a', 'b'], ['apple pear pear pear', 'apple'])
        self.assertEqual(rank_sessions('apple', *args)[0]['session_id'], 'b')
        self.assertEqual(rank_sessions('apple apple', *args), rank_sessions('apple', *args))

    def test_deterministic_ties_and_top_five(self):
        ids = [f's{i}' for i in range(8)]
        result = rank_sessions('missing', ids, ['same'] * 8)
        self.assertEqual([item['session_id'] for item in result], ids[:5])
        self.assertTrue(all(item['score'] == 0 for item in result))

    def test_empty_documents_query_and_sessions(self):
        self.assertEqual(rank_sessions('x', [], []), [])
        self.assertEqual(rank_sessions('', ['a'], [''])[0]['score'], 0)
        self.assertEqual(rank_sessions('x', ['a'], [''], top_k=0), [])

    def test_invalid_projection_is_sanitized(self):
        value = self.record()
        value['haystack_sessions'][0][0]['content'] = {'SECRET': 'PRIVATE'}
        with self.assertRaises(RetrievalValidationError) as caught:
            project_retrieval(value)
        self.assertNotIn('SECRET', str(caught.exception))
        value = self.record()
        value['haystack_session_ids'] = ['same', 'same']
        with self.assertRaises(RetrievalValidationError):
            project_retrieval(value)

    def test_parameter_validation(self):
        for options in ({'top_k': -1}, {'k1': 0}, {'b': 2}, {'b': float('nan')}):
            with self.assertRaises(RetrievalValidationError):
                rank_sessions('q', ['a'], ['q'], **options)

    def test_public_rank_rejects_invalid_identifiers(self):
        for ids, documents in [(['a', 'a'], ['q', 'q']), ([''], ['q']),
                               ([3], ['q']), ('a', ['q'])]:
            with self.assertRaises(RetrievalValidationError):
                rank_sessions('q', ids, documents)

    def test_any_all_and_evidence_scoring(self):
        value = self.record()
        value['answer_session_ids'] = ['s1', 's2', 's3']
        value['haystack_session_ids'].append('s3')
        result = score_ranking([{'session_id': 's1'}, {'session_id': 's2'}], value)
        self.assertTrue(result['any_gold_hit'])
        self.assertFalse(result['all_gold_hit'])
        self.assertEqual((result['evidence_hits'], result['evidence_total']), (2, 3))
        value['answer_session_ids'] = ['s1']
        self.assertTrue(score_ranking([{'session_id': 's1'}], value)['all_gold_hit'])

    def test_abstention_excluded_even_with_gold(self):
        value = self.record()
        value['question_id'] += '_abs'
        result = score_ranking([{'session_id': 's2'}], value)
        self.assertTrue(result['abstention'])
        self.assertIsNone(result['evidence_hits'])
        self.assertIsNone(result['all_gold_hit'])

    def test_empty_gold_rejected_for_answerable(self):
        value = self.record()
        value['answer_session_ids'] = []
        with self.assertRaises(RetrievalValidationError):
            score_ranking([], value)

    def test_missing_gold_evidence_rejected(self):
        value = self.record()
        value['answer_session_ids'] = ['missing']
        with self.assertRaises(RetrievalValidationError):
            score_ranking([], value)

    def fixture(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        data = [self.record(), dict(self.record(), question_id='synthetic_abs')]
        source = root / 'input.json'
        source.write_text(json.dumps(data), encoding='utf-8')
        test = root / 'synthetic_tests.py'
        test.write_text('synthetic tests', encoding='utf-8')
        receipt = root / 'tests.json'
        receipt.write_text(json.dumps({'successful': True, 'tests_run': 3}), encoding='utf-8')
        options = dict(input_path=source, output_dir=root / 'frozen', test_path=test,
                       tests_receipt_path=receipt)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        return root, options, digest

    def test_freeze_run_metrics_privacy_and_no_overwrite(self):
        root, options, digest = self.fixture()
        original = options['input_path'].read_bytes()
        manifest = freeze_benchmark(**options, expected_sha256=digest)
        self.assertEqual(manifest['parameters'], PARAMETERS)
        result = run_benchmark(**options)
        self.assertEqual(result['questions'], 2)
        self.assertEqual(result['any_gold_hit_at_5'], {'numerator': 1, 'denominator': 1, 'rate': 1.0})
        self.assertEqual(result['evidence_recall_at_5']['denominator'], 1)
        self.assertEqual(result['abstention']['questions'], 1)
        self.assertFalse(result['abstention']['refusal_success_claimed'])
        trace = (root / 'frozen/run/private_rankings.jsonl').read_text(encoding='utf-8')
        self.assertNotIn('DO_NOT_INDEX', trace)
        self.assertNotIn('violet', trace)
        self.assertEqual(options['input_path'].read_bytes(), original)
        with self.assertRaises(FileExistsError):
            run_benchmark(**options)
        with self.assertRaises(FileExistsError):
            freeze_benchmark(**options, expected_sha256=digest)

    def test_changed_frozen_artifact_rejected_before_run(self):
        root, options, digest = self.fixture()
        freeze_benchmark(**options, expected_sha256=digest)
        options['test_path'].write_text('changed', encoding='utf-8')
        with self.assertRaises(RetrievalValidationError):
            run_benchmark(**options)
        self.assertFalse((root / 'frozen/run').exists())

    def test_wrong_input_checksum_rejected(self):
        root, options, _ = self.fixture()
        with self.assertRaises(RetrievalValidationError):
            freeze_benchmark(**options, expected_sha256='0' * 64)
        self.assertFalse((root / 'frozen').exists())


if __name__ == '__main__':
    unittest.main()
