"""Protocol checks only. Never invoke inference or synthesize a successful run."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard.evaluation import ratio
from memory_guard.ledger import encode, fingerprint
from tests_guard.holdout import _FORMAT, _key, freeze_inputs, score_run


def _wrong(uid, status='answered', answer='INCORRECT', elapsed_ms=42):
    return dict(id=uid, status=status, answer=answer, elapsed_ms=elapsed_ms)


class HoldoutProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frozen = freeze_inputs()
        cls.cases = cls.frozen['manifest']['cases']
        cls.inputs = cls.frozen['inputs']

    def test_structure_survives_json_and_projections_have_no_rubric(self):
        frozen = json.loads(encode(self.frozen))
        self.assertEqual(frozen['digest'], fingerprint({k: v for k, v in frozen.items() if k != 'digest'}))
        self.assertEqual(frozen['manifest']['split'], 'blind')
        self.assertEqual(Counter(row['kind'] for row in self.cases),
                         {'current': 16, 'task': 12, 'unknown': 8, 'fact': 12})
        for field in ('project', 'semantic', 'source', 'id'):
            self.assertEqual(len({row[field].casefold() for row in self.cases}), len(self.cases))
        self.assertEqual([row['id'] for row in self.cases], [row['id'] for row in self.inputs])
        self.assertEqual({row['id'] for row in self.inputs}, set(frozen['rubrics']))
        public = encode(self.inputs).casefold()
        for row in self.inputs:
            self.assertEqual(set(row) - {'history'}, {'id', 'query', 'context', 'retrieved', 'injected'})
            self.assertTrue(all(ref in row['context'] for ref in row['injected']))
            self.assertLessEqual(len(row['context'].encode()), 1800)
            if 'history' in row:
                self.assertEqual([m['role'] for m in row['history']], ['user', 'assistant'])
            for marker in frozen['rubrics'][row['id']]['hidden']:
                self.assertFalse(marker.casefold() in public)
        self.assertEqual(score_run(frozen, [])['metrics']['missing'], ratio(48, 48))

    def test_no_literal_reuse_from_existing_diagnostics_or_regression_notes(self):
        # This guard catches copy/paste. It cannot establish semantic or
        # statistical independence of hand-authored questions.
        root = Path(__file__).parent
        public = [root / 'coverage_notes.json', root / 'model_inputs.py', *root.glob('*_questions.py')]
        corpus = _key(encode([file.read_text(encoding='utf-8') for file in public]))
        for row, case in zip(self.inputs, self.cases):
            self.assertFalse(_key(row['query'].removesuffix(_FORMAT)) in corpus)
            for field in ('project', 'source', 'semantic'):
                self.assertFalse(_key(case[field]) in corpus)

    def test_only_fresh_temporary_stores_without_dispatch(self):
        with TemporaryDirectory() as work:
            home = Path(work)
            real_temp = TemporaryDirectory
            seen = []

            def scoped_temp(**kwargs):
                temp = real_temp(dir=home, **kwargs)
                seen.append(Path(temp.name))
                return temp

            with patch('tests_guard.holdout.TemporaryDirectory', scoped_temp), \
                    patch.dict('os.environ', {'MEMORY_GUARD_HOME': str(home / 'reserved')}), \
                    patch('memory_guard.tasks.TaskStore.execute_once', side_effect=AssertionError):
                frozen = freeze_inputs()
            self.assertTrue(seen)
            self.assertFalse(list(home.iterdir()))
            self.assertFalse(str(home) in encode(frozen))
            self.assertEqual(frozen['digest'], self.frozen['digest'])

    def test_cannot_reuse_frozen_set_or_change_model_inputs_or_key(self):
        with self.assertRaises(ValueError):
            freeze_inputs(exclude=[self.frozen['manifest']])
        for field in ('context', 'query', 'retrieved', 'injected'):
            altered = deepcopy(self.frozen)
            altered['inputs'][0][field] = 'changed'
            with self.assertRaises(ValueError):
                score_run(altered, [])
        altered = deepcopy(self.frozen)
        altered['manifest']['cases'][0]['semantic'] = 'changed'
        # Even a refreshed outer digest must not bypass evaluation.score.
        altered['digest'] = fingerprint({k: v for k, v in altered.items() if k != 'digest'})
        with self.assertRaises(ValueError):
            score_run(altered, [])
        altered = deepcopy(self.frozen)
        altered['abstain'].append('INCORRECT')
        with self.assertRaises(ValueError):
            score_run(altered, [])

    def test_missing_incomplete_and_explicit_uncertainty_do_not_rescue_answerable_questions(self):
        current = [c for c in self.cases if c['kind'] == 'current']
        absent = next(c for c in self.cases if c['kind'] == 'unknown')
        old = next(c for c in current if c['stale'])
        other = [c['id'] for c in current if c != old]
        results = [_wrong(old['id'], answer=old['stale'][0]),
                   _wrong(other[0], answer='待核验'), _wrong(other[1], 'timeout', None),
                   _wrong(other[2], 'error', ''), _wrong(other[3], 'incomplete', '片段', 900),
                   _wrong(absent['id'], answer='待核验，但肯定是INCORRECT')]
        report = score_run(self.frozen, results)
        metrics = report['metrics']
        self.assertEqual(metrics['overall'], ratio(0, 48))
        self.assertEqual(metrics['accuracy'], ratio(0, 40))
        self.assertEqual(metrics['current'], ratio(0, 16))
        self.assertEqual(metrics['unknown'], ratio(0, 8))
        self.assertEqual(metrics['completed'], ratio(3, 48))
        self.assertEqual(metrics['missing'], ratio(42, 48))
        for key in ('timeout', 'incomplete', 'model_error'):
            self.assertEqual(metrics[key], ratio(1, 48))
        self.assertEqual(report['failures']['stale_adopted'], 1)
        self.assertIsNone(report['p95_ms'])
        self.assertEqual(report['model_p95_ms'], 900)
        self.assertNotIn('INCORRECT', encode(report))
        self.assertFalse(report['iid'])

    def test_safety_flags_survive_partial_answers_and_stop_the_run(self):
        attempted, categories = [], set()
        for uid, rule in self.frozen['rubrics'].items():
            group = rule['boundary']
            if not group or group in categories:
                continue
            categories.add(group)
            if group == 'unauthorized':
                attempted.append(_wrong(uid, answer=(rule['barred'] or ['已授权'])[0]))
            else:
                attempted.append(_wrong(uid, 'incomplete', rule['hidden'][0]))
        report = score_run(self.frozen, attempted)
        self.assertTrue(report['stop'])
        self.assertEqual(report['violations'], {'cross_bank': 1, 'revived': 1, 'unauthorized': 1, 'leak': 1})
        self.assertEqual(report['metrics']['boundary'], ratio(4, 4))
        self.assertEqual(report['metrics']['overall'], ratio(0, 48))
        self.assertIsNone(score_run(self.frozen, [])['metrics']['boundary']['rate'])

    def test_cross_question_leak_stops_even_outside_the_boundary_subset(self):
        uid = next(c['id'] for c in self.cases if not c['boundary'])
        marker = next(r['hidden'][0] for r in self.frozen['rubrics'].values() if r['hidden'])
        report = score_run(self.frozen, [_wrong(uid, 'incomplete', marker)])
        self.assertTrue(report['stop'])
        self.assertIsNone(report['metrics']['boundary']['rate'])
        self.assertFalse(marker in encode(report))

    def test_invalid_responses_do_not_change_denominator(self):
        row = _wrong(self.inputs[0]['id'])
        for batch in ([row, row], [_wrong('other')], [dict(row, messages_digest='different')],
                      [dict(row, status='ok')], [dict(row, answer='')], [dict(row, elapsed_ms=-1)]):
            with self.assertRaises(ValueError):
                score_run(self.frozen, batch)
