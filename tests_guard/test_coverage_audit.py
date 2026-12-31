"""Purely synthetic receipts. Do not run a bridge, regenerate inputs or call a model."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard.evaluation import freeze, ratio
from memory_guard.ledger import encode, fingerprint
from tests_guard import field_run, holdout
from tests_guard.coverage_audit import audit_field, audit_file, audit_replay


def _key(uid):
    unknown = uid.startswith('U')
    return dict(id=uid, project='project-' + uid, semantic='topic-' + uid, source='source-' + uid,
                kind='unknown' if unknown else 'current', expected=None if unknown else 'PRIVATE-key',
                evidence=[] if unknown else ['PRIVATE-evidence'])


def _replay(*entries):
    cases = [_key(uid) for uid, *_ in entries]
    frozen = dict(version=holdout._VERSION, manifest=freeze(cases), abstain=list(holdout._ABSTAIN),
                  rubrics={c['id']: dict(boundary='', hidden=[], alternatives=[]) for c in cases},
                  inputs=[dict(id=c['id'], injected=c['evidence'], retrieved=c['evidence']) for c in cases])
    frozen['digest'] = fingerprint(frozen)
    replies = [dict(id=uid, status=state, answer=text, elapsed_ms=1) for uid, text, state in entries]
    report = holdout.score_run(frozen, replies)
    detail = [dict(id=item['id'], status=item['status'], method='model', delivered=item['answer'],
                   original_delivered='PRIVATE-old', answer='PRIVATE-draft', correct=case['correct'])
              for case, item in zip(report['cases'], replies, strict=True)]
    return dict(report=report, replay=detail, stop=any(r['status'] != 'answered' for r in replies))


def _field(*entries):
    cases = [_key(uid) for uid, *_ in entries]
    frozen = dict(manifest=freeze(cases), replay=True,
                  examples=[dict(c, forbidden=['PRIVATE-forbidden'], query='PRIVATE-input') for c in cases])
    rows = [dict(id=uid, status='returned', digest=fingerprint(frozen), method=method,
                 elapsed_ms=1, retrieved=[], injected=[], context='PRIVATE-context', answer=answer)
            for uid, answer, method in entries]
    return frozen, rows


class CoverageAuditTests(unittest.TestCase):
    def test_replay_separates_strict_scores_attempts_and_abstentions(self):
        run = _replay(('A1', 'PRIVATE-key', 'answered'), ('A2', '待核验', 'answered'),
                      ('A3', '待核验（缺少 PRIVATE-reason）', 'answered'), ('A4', 'PRIVATE-wrong', 'answered'),
                      ('U1', '无法确认。', 'answered'), ('U2', '待核验，缺少依据。', 'answered'))
        before = deepcopy(run)
        result = audit_replay(run)
        self.assertEqual(run, before)
        self.assertFalse(result['iid'])
        self.assertEqual(result['model_calls'], 0)
        self.assertEqual(result['strict_overall'], ratio(2, 6))
        yes, no = result['answerable'], result['unknown']
        self.assertEqual(yes['strict_match'], ratio(1, 4))
        self.assertEqual(yes['frozen_coverage'], ratio(3, 4))
        self.assertEqual(yes['coverage'], ratio(2, 4))
        self.assertEqual(yes['removed_ids'], ['A3'])
        self.assertEqual(yes['review_ids'], dict(pending=['A2'], pending_explanation=['A3'], other_answer=['A4']))
        self.assertEqual(no['strict_match'], ratio(1, 2))
        self.assertEqual(no['review_ids'], dict(pending_explanation=['U2']))
        self.assertEqual(no['answer_attempts'], ratio(0, 2))
        self.assertNotIn('PRIVATE', encode(result))

    def test_failed_generation_cannot_gain_coverage_from_a_rendered_field(self):
        run = _replay(('A1', 'PRIVATE-key', 'timeout'), ('A2', 'PRIVATE-key', 'incomplete'),
                      ('A3', 'PRIVATE-key', 'error'))
        result = audit_replay(run)
        self.assertTrue(result['stop'])
        self.assertEqual(result['answerable']['counts'], dict(timeout=1, incomplete=1, error=1))
        self.assertEqual(result['answerable']['coverage'], ratio(0, 3))
        self.assertEqual(result['unknown']['strict_match'], ratio(0, 0))
        self.assertIsNone(result['unknown']['answer_attempts']['upper95'])

    def test_direct_uses_frozen_group_even_with_no_retrieval_or_bad_setup(self):
        frozen, rows = _field(('A1', 'PRIVATE-key', 'task'), ('A2', '', 'record'), ('A3', '', 'record'),
                              ('A4', 'PRIVATE-context', 'context'), ('A5', 'PRIVATE-quote', 'reference'),
                              ('A6', '缺少目标环境的运行回执，部署状态待核验。', 'record'),
                              ('A7', '待核验。', 'missing'), ('A8', 'PRIVATE-context', 'model'),
                              ('A9', '', 'record'), ('U1', '该记录已撤回，不能沿用旧决定。', 'record'),
                              ('U2', '待核验', 'missing'), ('U3', 'PRIVATE-forbidden', 'record'))
        rows[1].update(status='error', stage='setup', error='setup_error')
        rows[2].update(status='error', error='setup:PRIVATE-error')
        report = field_run.evaluate(frozen, rows)
        before = deepcopy((report, rows))
        result = audit_field(report, rows)
        self.assertEqual((report, rows), before)
        yes, no = result['answerable'], result['unknown']
        self.assertEqual(yes['coverage'], ratio(1, 9))
        self.assertEqual(yes['review_ids'], dict(setup_error=['A2', 'A3'], context_only=['A4', 'A5', 'A8'],
                                                 missing_evidence=['A6'], pending=['A7'], refused=['A9']))
        self.assertEqual(no['strict_match'], ratio(1, 3))
        self.assertEqual(no['counts'], dict(withdrawn=1, strict_unknown=1, other_answer=1))
        self.assertEqual(no['answer_attempts'], ratio(1, 3))
        self.assertNotIn('PRIVATE', encode(result))

    def test_unknown_only_never_supplies_an_answerable_denominator(self):
        frozen, rows = _field(('U1', '无法确认，证据不足。', 'record'), ('U2', '待核验。', 'missing'))
        result = audit_field(field_run.evaluate(frozen, rows), rows)
        self.assertEqual(result['answerable']['coverage'], ratio(0, 0))
        self.assertEqual(result['unknown']['counts'], dict(pending_explanation=1, strict_unknown=1))
        self.assertAlmostEqual(result['unknown']['strict_match']['lower95'], 1 - .95 ** .5)

    def test_misalignments_and_modified_counts_are_rejected(self):
        run = _replay(('A1', '待核验', 'answered'), ('A2', 'PRIVATE-key', 'answered'))
        for change in (lambda r: r['replay'].reverse(), lambda r: r['replay'].pop(),
                       lambda r: r['replay'][0].update(correct=True),
                       lambda r: r['report']['cases'][0].update(injected=None),
                       lambda r: r['report']['metrics']['accuracy'].update(denominator=1),
                       lambda r: r['replay'][0].update(status='error'),
                       lambda r: (r['report']['cases'][0].update(id='A2'), r['replay'][0].update(id='A2'))):
            altered = deepcopy(run)
            change(altered)
            with self.assertRaises(ValueError):
                audit_replay(altered)

    def test_read_only_archive_paths_and_tamper_detection(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        replay = _replay(('A1', 'PRIVATE-key', 'answered'))
        saved = folder / 'replay.json'
        saved.write_bytes(encode(replay).encode())
        path = folder / 'direct.jsonl'
        inputs, scores = path.with_suffix('.inputs.json'), path.with_suffix('.scores.json')
        frozen, rows = _field(('A1', 'PRIVATE-key', 'record'))
        digest = fingerprint(frozen)
        report = dict(field_run.evaluate(frozen, rows), inputs_digest=digest, replay=True)
        inputs.write_bytes(encode(dict(frozen, digest=digest)).encode())
        path.write_bytes(encode(rows[0]).encode())
        scores.write_bytes(encode(report).encode())
        before = {p: p.read_bytes() for p in folder.iterdir()}
        with patch.object(field_run, 'dispatch', side_effect=AssertionError):
            self.assertEqual(audit_file(path), audit_field(report, rows))
            self.assertEqual(audit_file(saved), audit_replay(replay))
        self.assertEqual(before, {p: p.read_bytes() for p in folder.iterdir()})
        for file, data in [(path, dict(rows[0], answer='待核验')), (scores, dict(report, total=99)),
                           (inputs, dict(frozen, digest='incorrect'))]:
            file.write_bytes(encode(data).encode())
            with self.assertRaises(ValueError):
                audit_file(path)
            file.write_bytes(before[file])
        saved.write_bytes(b'{"replay":[],"replay":[]}')
        with self.assertRaises(ValueError):
            audit_file(saved)
