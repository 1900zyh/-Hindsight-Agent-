"""Use only the existing diagnostic examples, with isolated fixture variations."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard.ledger import fingerprint
from tests_guard import field_run


def example(uid):
    return next(q for q in field_run.cases() if q['id'] == uid)


class FieldRunTests(unittest.TestCase):
    def collect(self, **options):
        path = Path(self.enterContext(TemporaryDirectory())) / 'trial.jsonl'
        output = StringIO()
        with redirect_stdout(output):
            field_run.run(path, **options)
        frozen = json.loads(path.with_suffix('.inputs.json').read_bytes())
        rows = [json.loads(row) for row in path.read_bytes().splitlines()]
        saved = json.loads(path.with_suffix('.scores.json').read_bytes())
        digest = frozen.pop('digest')
        self.assertEqual(fingerprint(frozen), digest)
        self.assertEqual(saved, dict(field_run.evaluate(frozen, rows), inputs_digest=digest,
                                     replay=frozen['replay']))
        self.assertEqual(len(rows), len(frozen['examples']))
        with self.assertRaises(FileExistsError):
            field_run.run(path, **options)
        return frozen, rows, saved, output.getvalue()

    def test_builtin_replay_keeps_receipt_format_and_all_questions(self):
        frozen, rows, saved, _ = self.collect(replay=True)
        self.assertEqual(frozen['examples'], field_run.cases())
        self.assertTrue(saved['replay'])
        self.assertFalse(saved['iid'])
        self.assertEqual(saved['model_calls'], 0)
        self.assertEqual(saved['overall']['denominator'], len(rows))
        self.assertTrue(all(r['status'] == 'returned' for r in rows))

    def test_checkpoint_first_and_empty_initialize_only_the_isolated_ledger(self):
        task, empty, fact = example('FT01'), example('FU08'), example('FC01')
        task['setup'] = task['setup'][1:]
        empty['setup'] = []
        with patch.object(field_run, 'dispatch', wraps=field_run.dispatch) as calls:
            frozen, rows, saved, _ = self.collect(examples=[task, empty, fact])
        self.assertFalse(frozen['replay'])
        self.assertEqual([row['answer'] for row in rows], [task['expected'], '待核验', fact['expected']])
        self.assertEqual(saved['overall']['numerator'], 3)
        self.assertEqual(rows[0]['injected'], task['evidence'])
        starts = [args for args, _ in calls.call_args_list if args[0] == 'init']
        self.assertEqual([args[2]['project'] for args in starts], [task['project'], empty['project']])
        self.assertEqual(len({args[1] for args in starts}), 2)
        self.assertTrue(all(not args[1].exists() for args in starts))

    def test_bad_checkpoint_base_stays_in_denominator_and_next_case_runs(self):
        task, valid = example('FT02'), example('FC01')
        task['setup'][-1].update(expected_revision=99, event_id='PRIVATE-EVENT')
        task['query'] = 'PRIVATE-QUERY'
        _, rows, saved, output = self.collect(examples=[task, valid])
        self.assertEqual(rows[0], dict(id=task['id'], digest=saved['inputs_digest'], status='error',
                                       stage='setup', error='setup_error', elapsed_ms=0.0,
                                       answer='', retrieved=[], injected=[]))
        self.assertNotIn('PRIVATE-', output + json.dumps([rows, saved]))
        self.assertEqual([q['correct'] for q in saved['cases']], [False, True])
        self.assertEqual(saved['overall']['denominator'], 2)
        self.assertEqual(saved['metrics']['error']['numerator'], 1)
        self.assertEqual(saved['metrics']['task']['denominator'], 1)
        self.assertEqual(saved['metrics']['answerable_coverage']['rate'], 0.5)

    def test_malformed_setup_and_scope_override_cannot_trigger_a_read(self):
        scope = dict(project='trial', client='codex')
        for writes in (None, 'invalid', [None], [{}], [{'mode': 'init'}],
                       [{'mode': 'ingest', 'project': 'other'}]):
            with self.subTest(writes=writes), patch.object(field_run, 'dispatch') as call:
                receipt = field_run._trial(scope, writes, 'unused')
                self.assertEqual(receipt['stage'], 'setup')
                call.assert_not_called()
        with patch.object(field_run, 'dispatch', side_effect=RuntimeError('PRIVATE-DETAIL')):
            receipt = field_run._trial(scope, [], 'unused')
            self.assertEqual(receipt['status'], 'error')
            self.assertNotIn('PRIVATE-', json.dumps(receipt))

    def test_custom_suite_is_a_detached_list_with_fixed_scoring(self):
        source = [example('FU02')]
        frozen = field_run.freeze_field(source)
        source[0]['setup'].clear()
        source[0]['forbidden'].clear()
        self.assertEqual(frozen['examples'], [example('FU02')])
        for invalid in ([], {}, [None], 'file.json', Path('file.json'), tuple(source)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                field_run.freeze_field(invalid)
        row = dict(id='FU02', digest=fingerprint(frozen), status='returned', retrieved=[],
                   injected=[], elapsed_ms=1, method='record')
        for answer, correct in [(' 待核验。', True), ('待核验，缺少依据', False), ('每两分钟', False)]:
            result = field_run.evaluate(frozen, [dict(row, answer=answer)])
            self.assertIs(result['cases'][0]['correct'], correct)
            self.assertIs(result['comparison'][0]['forbidden'], answer == '每两分钟')
        with self.assertRaises(ValueError):
            field_run.evaluate(dict(frozen, replay=True), [dict(row, answer='待核验')])

    def test_reject_individual_overlap_in_suite_and_previous_manifests(self):
        one, two = example('FC01'), example('FC02')
        prior = field_run.freeze_field([one])['manifest']
        field_run.freeze_field([two], exclude=[prior])
        for field in ('id', 'project', 'source', 'semantic'):
            alias = ' '.join(one[field].upper())
            candidate = dict(two, **{field: alias})
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, field):
                    field_run.freeze_field([one, candidate])
                with self.assertRaisesRegex(ValueError, field):
                    field_run.freeze_field([candidate], exclude=[prior])
