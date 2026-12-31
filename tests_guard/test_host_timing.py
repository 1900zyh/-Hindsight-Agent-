"""Only local timing fixtures. No installed clients, production prompts or models."""
from concurrent.futures import ThreadPoolExecutor
import json
import unittest

from memory_guard.host_timing import HostTimingCapture
from memory_guard.ledger import fingerprint
from memory_guard.readiness import _timing


FILES = {'memory_guard/reader.py': 'c' * 64}
FIRST = ('a1', 'codex', 'p0', 'ordinary')
SECOND = ('a2', 'dsh', 'p1', 'ordinary')


class HostTimingTests(unittest.TestCase):
    def test_freeze_inventory_and_export_in_start_order(self):
        files, plan = dict(FILES), [FIRST, SECOND]
        clock = iter([0, 1_000_000, 1_501_000_000, 1_501_000_001])
        run = HostTimingCapture(files, plan, run_id='R1', clock_ns=clock.__next__)
        files.clear()
        plan.reverse()
        self.assertEqual(run.attempts, (FIRST, SECOND))
        self.assertEqual(run.candidate, fingerprint(FILES))
        for key in ('attempts', 'candidate', 'run_id'):
            with self.assertRaises(AttributeError):
                setattr(run, key, None)
        with self.assertRaises(RuntimeError):
            run.export()
        a = run.start(*FIRST)
        with self.assertRaises(RuntimeError):
            run.export()
        b = run.start(*SECOND)
        run.finish(b, 'hit')
        with self.assertRaises(RuntimeError):
            run.export()
        run.finish(a, 'hit')
        receipt = run.export()
        self.assertEqual(receipt, dict(split='synthetic-host-recall', scope='prompt-through-injection',
            complete=True, run_id='R1', candidate=fingerprint(FILES), samples=[
                dict(id='a1', client='codex', project='p0', phase='ordinary', ms=1501.000001, outcome='hit'),
                dict(id='a2', client='dsh', project='p1', phase='ordinary', ms=1500, outcome='hit')]))
        receipt['samples'][0]['outcome'] = 'timeout'
        self.assertEqual(run.export()['samples'][0]['outcome'], 'hit')
        self.assertNotIn('reader.py', json.dumps(receipt))

    def test_all_terminal_outcomes_preserved_and_controls_separate(self):
        outcomes = ('empty', 'hit', 'timeout', 'failure', 'mismatch')
        plan = [(str(i), 'codex', 'p', 'ordinary') for i in range(len(outcomes))]
        plan.extend([('cold', 'codex', 'p', 'first'), ('blank', 'dsh', 'p', 'expected_empty')])
        run = HostTimingCapture(FILES, plan, clock_ns=lambda: 10)
        for item, outcome in zip(plan, outcomes + ('hit', 'empty'), strict=True):
            run.finish(run.start(*item), outcome)
        pilot, rollout = [], []
        verdict = _timing(run.export(), pilot, rollout, files=FILES)
        self.assertFalse(verdict['host_recall'])
        self.assertIn('host_recall_unmeasured', rollout)
        self.assertIn('timing_mismatch', pilot)
        stats = verdict['ordinary']['codex']
        self.assertEqual(stats['attempted'], 5)
        self.assertEqual([stats[k] for k in ('hits', 'empty', 'timeouts', 'failures', 'mismatches')], [1] * 5)
        self.assertEqual(verdict['ordinary']['dsh']['attempted'], 0)

    def test_production_schema_alone_never_attests_the_run(self):
        # Exercise only the schema. No production environment is claimed.
        plan = [(f'{c}-{i}', c, 'p', 'ordinary') for i in range(20) for c in ('codex', 'dsh')]
        run = HostTimingCapture(FILES, plan, synthetic=False)
        self.assertNotEqual(run.run_id, HostTimingCapture(FILES, plan).run_id)
        handles = [run.start(*attempt) for attempt in plan]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda h: run.finish(h, 'hit'), reversed(handles)))
        receipt = run.export()
        self.assertEqual(receipt['split'], 'host-recall')
        self.assertEqual([r['id'] for r in receipt['samples']], [p[0] for p in plan])
        self.assertTrue(all(r['ms'] >= 0 for r in receipt['samples']))
        reasons = []
        self.assertFalse(_timing(receipt, [], reasons, files=FILES)['host_recall'])
        self.assertIn('host_recall_unmeasured', reasons)

    def test_bad_plan_and_path_like_ids_rejected(self):
        for files in ({}, None, {'a': 'z' * 64}, {'a': '0' * 63}, {'': 'a' * 64}):
            with self.assertRaises(ValueError):
                HostTimingCapture(files, [FIRST])
        for args in (dict(run_id='tmp/file'), dict(run_id=''), dict(synthetic=0), dict(clock_ns=False),
                     dict(synthetic=False, clock_ns=lambda: 1)):
            with self.assertRaises(ValueError):
                HostTimingCapture(FILES, [FIRST], **args)
        for plan in (None, [], [FIRST, FIRST], [FIRST, ('a1', *SECOND[1:])], [FIRST[:-1]], [list(FIRST)],
                     [('a', 'other', 'p', 'ordinary')], [('a', 'codex', 'p', 'unplanned')]):
            with self.assertRaises(ValueError):
                HostTimingCapture(FILES, plan)
        for value in ('x' * 65, '', 'sensitive text', 'a/b', 'C:/private', 'a\\b', 'a@b', 'a\n', 1, True):
            for position in (0, 2):
                row = list(FIRST)
                row[position] = value
                with self.assertRaises(ValueError):
                    HostTimingCapture(FILES, [tuple(row)])

    def test_wrong_scope_or_order_cannot_be_silently_skipped(self):
        for start in (SECOND, ('other', *FIRST[1:]), ('a1', 'dsh', 'p0', 'ordinary'),
                      ('a1', 'codex', 'p1', 'ordinary'), ('a1', 'codex', 'p0', 'first')):
            run = HostTimingCapture(FILES, [FIRST, SECOND])
            with self.assertRaises(RuntimeError):
                run.start(*start)
            with self.assertRaises(RuntimeError):
                run.start(*FIRST)
        run = HostTimingCapture(FILES, [FIRST])
        run.finish(run.start(*FIRST), 'timeout')
        with self.assertRaises(RuntimeError):
            run.start(*FIRST)
        with self.assertRaises(RuntimeError):
            run.export()

    def test_forced_timeout_control_is_synthetic_only(self):
        item = ('probe', 'dsh', 'fixture', 'timeout_probe')
        with self.assertRaises(ValueError):
            HostTimingCapture(FILES, [item], synthetic=False)
        run = HostTimingCapture(FILES, [item])
        run.finish(run.start(*item), 'timeout')
        self.assertEqual(run.export()['samples'][0]['outcome'], 'timeout')
        stats = _timing(run.export(), [], [], files=FILES)['ordinary']['dsh']
        self.assertEqual(stats['attempted'], 0)

    def test_foreign_handle_duplicate_end_and_bad_outcomes_invalidate_run(self):
        other = HostTimingCapture(FILES, [FIRST])
        foreign = other.start(*FIRST)
        for handle, outcome in ((foreign, 'hit'), ([], 'hit'), (None, 'unknown'), (None, True)):
            run = HostTimingCapture(FILES, [FIRST])
            active = run.start(*FIRST)
            with self.assertRaises(RuntimeError):
                run.finish(active if handle is None else handle, outcome)
            with self.assertRaises(RuntimeError):
                run.finish(active, 'hit')
        other.finish(foreign, 'failure')
        with self.assertRaises(RuntimeError):
            other.finish(foreign, 'hit')
        with self.assertRaises(RuntimeError):
            other.export()

    def test_invalid_clock_or_cross_attempt_reversal_blocks_export(self):
        for stamp in (True, -1, None, 1.0, float('nan'), 2**63, 10):
            clock = iter([10, 12, stamp])
            run = HostTimingCapture(FILES, [FIRST, SECOND], clock_ns=clock.__next__)
            first = run.start(*FIRST)
            run.start(*SECOND)
            with self.assertRaises(RuntimeError):
                run.finish(first, 'hit')
            with self.assertRaises(RuntimeError):
                run.export()
        run = HostTimingCapture(FILES, [FIRST], clock_ns=iter([0]).__next__)
        with self.assertRaisesRegex(RuntimeError, 'clock unavailable'):
            run.finish(run.start(*FIRST), 'hit')
