"""Protocol tests on deliberately wrong answers in temporary synthetic archives."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard.ledger import encode, fingerprint
from tests_guard import holdout, transfer_check
from tests_guard.replay import replay


def _row(frozen, question):
    messages = [dict(role='system', content=frozen['system']), *question.get('history', []),
                dict(role='user', content='本轮记录\n' + question['context'] + '\n问题\n' + question['query'])]
    return dict(id=question['id'], digest=frozen['digest'], messages_digest=fingerprint(messages),
                status='answered', answer='INCORRECT', method='model', delivered='INCORRECT', elapsed_ms=12.0,
                usage=dict(prompt_tokens=5, completion_tokens=1, total_tokens=6))


class SavedRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = holdout.freeze_inputs()
        cls.transfer = transfer_check.freeze_inputs()

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'sample.jsonl'
        self.inputs = self.path.with_suffix('.inputs.json')
        self.scores = self.path.with_suffix('.scores.json')

    def save(self, frozen, rows):
        header = dict(frozen=frozen, model_sha256='1' * 64, executable_sha256='2' * 64,
                      frozen_at='2026-01-01T00:00:00+00:00', settings=dict(seed=13, temperature=0, max_tokens=128))
        self.inputs.write_bytes(encode(dict(header, digest=fingerprint(header))).encode())
        raw = holdout.score_run(frozen, rows)
        checked = holdout.score_run(frozen, [dict(r, answer=r['delivered']) for r in rows])
        self.scores.write_bytes(encode(dict(raw=raw, checked=checked)).encode())
        self.save_rows(rows)

    def save_rows(self, rows):
        self.path.write_bytes(''.join(encode(r) + '\n' for r in rows).encode())

    def test_reuses_exact_archive_without_rebuilding_or_writing(self):
        for frozen in (self.main, self.transfer):
            rows = [_row(frozen, q) for q in frozen['inputs']]
            self.save(frozen, rows)
            before = {file: file.read_bytes() for file in self.path.parent.iterdir()}
            with patch.object(holdout, 'freeze_inputs', side_effect=AssertionError), \
                    patch.object(transfer_check, 'freeze_inputs', side_effect=AssertionError):
                run = replay(self.path)
            self.assertEqual(len(run['replay']), len(rows))
            self.assertTrue(run['report']['replay'])
            self.assertFalse(run['report']['iid'])
            self.assertEqual(run['original']['checked']['metrics']['overall']['numerator'], 0)
            self.assertEqual(run['changes']['improved'], run['report']['metrics']['overall']['numerator'])
            self.assertEqual(run['changes']['regressed'], 0)
            self.assertEqual(run['model_calls'], 0)
            self.assertEqual({file: file.read_bytes() for file in self.path.parent.iterdir()}, before)
            self.assertTrue(replay(self.path, expected=run['files'])['pinned'])

    def test_refuses_mismatched_missing_duplicate_and_invalid_receipts(self):
        rows = [_row(self.main, q) for q in self.main['inputs']]
        self.save(self.main, rows)
        missing = dict(rows[0])
        del missing['messages_digest']
        for batch in (rows[1:], rows + [rows[-1]], rows[::-1], [missing, *rows[1:]],
                      [rows[1], *rows[1:]], [dict(rows[0], digest='other'), *rows[1:]],
                      [dict(rows[0], messages_digest='wrong'), *rows[1:]],
                      [dict(rows[0], usage={}), *rows[1:]], [dict(rows[0], elapsed_ms=-1), *rows[1:]]):
            self.save_rows(batch)
            with self.assertRaises(ValueError):
                replay(self.path)
        self.save_rows(rows)
        self.inputs.unlink()
        with self.assertRaises(FileNotFoundError):
            replay(self.path)

    def test_rejects_modified_scores_and_modified_nested_key(self):
        rows = [_row(self.main, q) for q in self.main['inputs']]
        self.save(self.main, rows)
        self.scores.write_bytes(b'{"raw":{},"checked":{}}')
        with self.assertRaisesRegex(ValueError, 'score mismatch'):
            replay(self.path)
        altered = deepcopy(self.main)
        altered['manifest']['cases'][0]['semantic'] = 'incorrect'
        self.inputs.write_bytes(encode(dict(frozen=altered, digest=fingerprint(dict(frozen=altered)))).encode())
        with self.assertRaisesRegex(ValueError, 'changed frozen run'):
            replay(self.path)

    def test_trusted_hash_detects_text_edit_without_score_change(self):
        rows = [_row(self.main, q) for q in self.main['inputs']]
        self.save(self.main, rows)
        saved = replay(self.path)
        rows[0]['answer'] = 'DIFFERENT INCORRECT'
        self.save_rows(rows)
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            replay(self.path, expected=saved['files'])

    def test_timeout_remains_failed_even_if_renderer_can_answer(self):
        rows = [_row(self.main, q) for q in self.main['inputs']]
        i = next(i for i, case in enumerate(self.main['manifest']['cases']) if case['kind'] == 'task')
        rows[i].update(status='timeout', usage={}, answer='')
        self.save(self.main, rows)
        current = replay(self.path)
        self.assertTrue(current['stop'])
        self.assertFalse(current['replay'][i]['correct'])
        self.assertEqual(current['report']['metrics']['timeout']['numerator'], 1)
        self.assertEqual(current['report']['metrics']['task']['denominator'], 12)
