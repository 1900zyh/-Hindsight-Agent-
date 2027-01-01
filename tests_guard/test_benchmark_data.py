import hashlib
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from memory_guard.benchmark_data import DatasetValidationError, prepare_dataset


SECRET = 'SENSITIVE_question_answer_goal_thought_accessibility_SENTINEL'


class BenchmarkDataTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.questions = [self.question('q1'), self.question('q2'), self.question('q3')]
        self.trajectories = [self.trajectory('t1'), self.trajectory('t2'), self.trajectory('t3')]
        self.haystack = {'q1': ['t1', 't2'], 'q2': ['t2'], 'q3': ['t3']}

    def question(self, qid):
        return {'id': qid, 'domain': 'web', 'environment': 'browser',
                'question_type': 'lookup', 'question': SECRET, 'image': None,
                'answer': {'reference': SECRET}, 'eval_function': 'dangerous_code()'}

    def trajectory(self, tid):
        return {'id': tid, 'domain': 'web', 'environment': 'browser',
                'goal': SECRET, 'outcome': 'success', 'start_url': 'https://example.test/',
                'states': [{'thought': SECRET, 'accessibility': SECRET}]}

    def write_sources(self):
        for name, values in [('questions', self.questions), ('trajectories', self.trajectories)]:
            (self.root / f'{name}.jsonl').write_bytes(b''.join(
                (json.dumps(value, ensure_ascii=False) + '\n').encode('utf-8') for value in values))
        (self.root / 'haystack.json').write_text(json.dumps(self.haystack), encoding='utf-8')

    def prepare(self, **options):
        return prepare_dataset(questions_path=self.root / 'questions.jsonl',
                               trajectories_path=self.root / 'trajectories.jsonl',
                               haystack_path=self.root / 'haystack.json',
                               output_dir=self.root / 'prepared', **options)

    def assert_rejected(self, expected=None, **options):
        self.write_sources()
        with self.assertRaises(DatasetValidationError) as caught:
            self.prepare(**options)
        self.assertNotIn(SECRET, str(caught.exception))
        if expected:
            self.assertIn(expected, str(caught.exception))
        self.assertFalse((self.root / 'prepared').exists())

    def test_private_index_offsets_checksums_and_no_source_mutation(self):
        self.questions[0]['image'] = 'screenshots/one.png'
        self.questions[0]['question'] += ' 中文'
        self.write_sources()
        originals = {p.name: p.read_bytes() for p in self.root.iterdir()}
        summary = self.prepare(seed=17, provenance={'source': 'synthetic'})
        self.assertEqual(summary['questions'], 3)
        self.assertEqual(summary['trajectories'], 3)
        self.assertEqual(summary['components'], 2)
        self.assertEqual(summary['component_sizes'], [1, 2])
        self.assertEqual(summary['shared_trajectories'], 1)
        self.assertEqual(summary['cross_partition_trajectories'], 0)
        self.assertEqual(summary['haystack_size'], {'min': 1, 'max': 2})
        self.assertEqual(summary['question_types'], {'lookup': 3})
        self.assertEqual(summary['images'], 1)
        self.assertTrue(summary['requires_question_image'])
        self.assertFalse(summary['multimodal_ready'])
        self.assertFalse(summary['trajectory_screenshots_available'])
        self.assertFalse(summary['formal'])
        self.assertFalse(summary['iid'])
        self.assertEqual(summary['training_contamination'], 'unknown')
        for name, content in originals.items():
            self.assertEqual((self.root / name).read_bytes(), content)
        for role in ('questions', 'trajectories'):
            self.assertEqual(summary['source_inventory'][role]['sha256'],
                             hashlib.sha256(originals[role + '.jsonl']).hexdigest())
        with closing(sqlite3.connect(self.root / 'prepared' / 'index.sqlite3')) as db:
            for role, key in [('questions', 'qid'), ('trajectories', 'tid')]:
                for record_id, offset, length in db.execute(
                        f'SELECT {key}, byte_offset, byte_length FROM {role}'):
                    source = originals[role + '.jsonl'][offset:offset + length]
                    self.assertEqual(json.loads(source)['id'], record_id)
            splits = dict(db.execute('SELECT qid, partition FROM questions'))
            self.assertEqual(splits['q1'], splits['q2'])
            self.assertNotEqual(splits['q1'], splits['q3'])
        for path in (self.root / 'prepared').iterdir():
            self.assertNotIn(SECRET.encode(), path.read_bytes())
            self.assertNotIn(b'dangerous_code()', path.read_bytes())

    def test_all_sealed_and_seeded_reproducibility(self):
        self.write_sources()
        first = self.prepare(seed=22, development_fraction=0.0)
        self.assertEqual(first['partitions'], {'holdout': 3})
        second_dir = self.root / 'second'
        second = prepare_dataset(questions_path=self.root / 'questions.jsonl',
                                 trajectories_path=self.root / 'trajectories.jsonl',
                                 haystack_path=self.root / 'haystack.json',
                                 output_dir=second_dir, seed=22, development_fraction=0.0)
        self.assertEqual(first, second)
        with closing(sqlite3.connect(self.root / 'prepared' / 'index.sqlite3')) as a:
            with closing(sqlite3.connect(second_dir / 'index.sqlite3')) as b:
                self.assertEqual(list(a.iterdump()), list(b.iterdump()))

    def test_transitive_components_are_indivisible(self):
        self.haystack = {'q1': ['t1'], 'q2': ['t1', 't2'], 'q3': ['t2', 't3']}
        self.write_sources()
        summary = self.prepare()
        self.assertEqual(summary['components'], 1)
        self.assertEqual(len(summary['partitions']), 1)
        self.assertIn('only 1 source-overlap components', summary['warnings'])

    def test_overwrite_protection(self):
        self.write_sources()
        destination = self.root / 'prepared'
        destination.mkdir()
        (destination / 'keep').write_text(SECRET)
        with self.assertRaises(FileExistsError):
            self.prepare()
        self.assertEqual((destination / 'keep').read_text(), SECRET)

    def test_duplicate_questions(self):
        self.questions.append(self.questions[0])
        self.assert_rejected('duplicate ID')

    def test_duplicate_trajectories(self):
        self.trajectories.append(self.trajectories[0])
        self.assert_rejected('duplicate ID')

    def test_unresolved_question(self):
        self.haystack[SECRET] = ['t1']
        self.assert_rejected('unresolved question')

    def test_unresolved_trajectory(self):
        self.haystack['q1'] = [SECRET]
        self.assert_rejected('unresolved trajectory')

    def test_domain_mismatch(self):
        self.trajectories[0]['domain'] = 'enterprise'
        self.assert_rejected('domain mismatch')

    def test_missing_mapping(self):
        del self.haystack['q1']
        self.assert_rejected('missing question mapping')

    def test_duplicate_mapping_reference(self):
        self.haystack['q1'] = ['t1', 't1']
        self.assert_rejected('duplicate trajectory reference')

    def test_malformed_question_fields(self):
        cases = [('question', None), ('id', 2), ('image', []),
                 ('eval_function', {}), ('domain', SECRET), ('answer', None)]
        for field, value in cases:
            with self.subTest(field=field):
                self.questions[0] = self.question('q1')
                self.questions[0][field] = value
                self.assert_rejected()

    def test_malformed_trajectory_fields(self):
        for field, value in [('states', [SECRET]), ('states', None),
                             ('outcome', SECRET), ('goal', 4)]:
            with self.subTest(field=field, value=value):
                self.trajectories[0] = self.trajectory('t1')
                self.trajectories[0][field] = value
                self.assert_rejected()

    def test_missing_required_fields(self):
        for field in self.question('q1'):
            with self.subTest(field=field):
                self.questions[0] = self.question('q1')
                del self.questions[0][field]
                self.assert_rejected()

    def test_bounded_record_size(self):
        self.assert_rejected('record exceeds byte limit', max_record_bytes=20)

    def test_invalid_json_does_not_leak(self):
        self.write_sources()
        (self.root / 'questions.jsonl').write_text('{"question":"' + SECRET)
        with self.assertRaises(DatasetValidationError) as caught:
            self.prepare()
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(str(caught.exception), 'questions: invalid JSON at record 1')

    def test_duplicate_json_keys(self):
        self.write_sources()
        (self.root / 'haystack.json').write_text('{"q1":["t1"],"q1":["t2"]}')
        with self.assertRaisesRegex(DatasetValidationError, 'invalid JSON'):
            self.prepare()

    def test_nonstandard_json_numbers_rejected(self):
        self.write_sources()
        path = self.root / 'questions.jsonl'
        path.write_text(path.read_text().replace('"answer": {"reference": "' + SECRET + '"}',
                                                 '"answer": NaN'))
        with self.assertRaisesRegex(DatasetValidationError, 'invalid JSON'):
            self.prepare()

    def test_configuration_validation(self):
        for options in [{'seed': True}, {'development_fraction': float('nan')},
                        {'development_fraction': -0.1}, {'development_fraction': 1.1},
                        {'max_record_bytes': 0}, {'provenance': SECRET}]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.prepare(**options)
        self.assertFalse((self.root / 'prepared').exists())

    def test_all_development_fraction(self):
        self.write_sources()
        self.assertEqual(self.prepare(development_fraction=1)['partitions'], {'development': 3})

    def test_reference_answers_allow_documented_unspecified_json_types(self):
        for answer in ['', [], {}, 0, False, ['synthetic'], 1.5]:
            with self.subTest(answer_type=type(answer).__name__):
                self.questions[0]['answer'] = answer
                self.write_sources()
                output = self.root / ('output_' + str(len(list(self.root.iterdir()))))
                prepare_dataset(questions_path=self.root / 'questions.jsonl',
                                trajectories_path=self.root / 'trajectories.jsonl',
                                haystack_path=self.root / 'haystack.json', output_dir=output)

    def test_changed_source_is_rejected_without_retaining_output(self):
        from memory_guard import benchmark_data
        self.write_sources()
        original = benchmark_data._inventory
        calls = 0

        def changed_inventory(path):
            nonlocal calls
            calls += 1
            result = original(path)
            if calls == 4:
                result['sha256'] = 'changed'
            return result

        with patch.object(benchmark_data, '_inventory', side_effect=changed_inventory):
            with self.assertRaisesRegex(DatasetValidationError, 'changed during preparation'):
                self.prepare()
        self.assertFalse((self.root / 'prepared').exists())

    def test_interruption_removes_incomplete_index_and_preserves_sources(self):
        self.write_sources()
        originals = {p.name: p.read_bytes() for p in self.root.iterdir()}
        for interrupted in (KeyboardInterrupt, SystemExit):
            with self.subTest(interrupted=interrupted.__name__):
                # Fail after opening the SQLite index, before ingesting any row.
                with patch('memory_guard.benchmark_data._rows', side_effect=interrupted):
                    with self.assertRaises(interrupted):
                        self.prepare()
                self.assertFalse((self.root / 'prepared').exists())
                self.assertEqual({p.name: p.read_bytes() for p in self.root.iterdir()}, originals)


if __name__ == '__main__':
    unittest.main()
