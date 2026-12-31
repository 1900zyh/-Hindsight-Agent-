"""Reproducible local comparisons. This is not a model-quality benchmark."""
from dataclasses import replace
import json
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.maintenance import Maintenance
from memory_guard.pages import Pages
from memory_guard.reader import read, search


def simulate(path, delay):
    now = 0
    db = Ledger(path, Scope('dsh', 'release'), create=True, clock=lambda: now)
    claim = Claim('release', 'version')
    pages = Pages(db)
    pages.register('current', [claim])
    worker = Maintenance(db, daily_limit=500, per_refresh=100)
    calls = []

    def prepare(draft, maximum, key):
        calls.append(now)
        return draft, 0  # deterministic projection, no LLM billing

    def commit(draft, key):
        written = replace(draft, refreshed=str(now))
        return written, replace(written)

    first = None
    for now in range(10):
        if now in (0, 2, 4):
            db.record(claim, value='6' if now == 0 else '7', source=f'doc-{now}', event_id=f'e-{now}',
                      kind='world', action='correct' if now == 2 else 'fact', expected=db.revision, delay=delay)
        if now == 2:
            first = read(db, 'version')
        worker.step(prepare=prepare, commit=commit)
    return {'refresh_seconds': calls, 'first_context': first['context'], 'evidence': first['injected'],
            'pending': len(pages.pending()), 'last_sync_lag_seconds': calls[-1] - 4}


def compare():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        db = Ledger(root, Scope('dsh', 'alpha'), create=True)
        pages = Pages(db)
        missed = 0
        for index in range(43):
            claim = Claim(f'build-{index}', 'version')
            db.record(claim, event_id=f'event-{index}', source=f'fact-{index}', value=str(index), kind='world')
            if index < 6:
                page = f'page-{index}'
                pages.register(page, [claim])
                bad = replace(pages.draft(page, '发布'), refreshed='t0', references=('gone',))
                missed += pages.verify(bad, replace(bad)) == 'invalid_reference'
        times, traces = [], []
        for index in range(43):
            query = f'build-{index}'
            baseline = search(db, query, kinds={'observation'})
            start = perf_counter()
            result = read(db, query)
            elapsed = (perf_counter() - start) * 1000
            times.append(elapsed)
            traces.append({'case': query, 'baseline_ids': baseline['evidence'], 'expected_id': f'fact-{index}',
                           'top5_ids': result['retrieved'][:5], 'injected_ids': result['injected'],
                           'expected_value': str(index), 'projection': result['context'],
                           'read_ms': round(elapsed, 3)})
        runs = [simulate(root / f'trial-{n}', delay) for n, delay in enumerate((0, 5, 5, 0))]
        return dict(invalid_pages=missed, observations=0, reads=traces, first_ms=round(times[0], 3),
                    median_ms=round(statistics.median(times), 3), p95_ms=round(sorted(times)[40], 3),
                    trials=runs, model_calls=0, final_model_answers=None)


class PilotTests(unittest.TestCase):
    def test_M006_M081_baseline_and_refresh_policies(self):
        comparison = compare()
        self.assertEqual(comparison['invalid_pages'], 6)
        for trace in comparison['reads']:
            self.assertEqual(trace['baseline_ids'], [])
            self.assertIn(trace['expected_id'], trace['top5_ids'])
            self.assertEqual(trace['injected_ids'], [trace['expected_id']])
        for i, trial in enumerate(comparison['trials']):
            self.assertEqual(trial['refresh_seconds'], [0, 2, 4] if i in (0, 3) else [2, 9])
            self.assertEqual(trial['evidence'], ['doc-2'])
            self.assertIn('"值":"7"', trial['first_context'])
            self.assertEqual(trial['pending'], 0)

    def test_M085_interrupt_budget_and_restart(self):
        with TemporaryDirectory() as tmp:
            db = Ledger(tmp, Scope('codex', 'test'), create=True)
            claim = Claim('release', 'version')
            pages = Pages(db)
            pages.register('current', [claim])
            db.record(claim, event_id='e', source='f', value='7', kind='world')
            worker = Maintenance(db, daily_limit=100, per_refresh=100)
            keys = []

            def fail(draft, maximum, key):
                keys.append(key)
                self.assertEqual(worker.step(fail), 'busy')
                raise TimeoutError('sensitive material')

            with self.assertRaises(TimeoutError):
                worker.step(fail)
            self.assertEqual(worker.step(fail), 'deferred')
            self.assertEqual(worker.usage(), {'charged': 100, 'requests': 1, 'uncertain': 1})
            self.assertEqual(pages.pending()[0]['reason'], 'TimeoutError')
            self.assertEqual(read(db)['injected'], ['f'])
            worker = Maintenance(Ledger(tmp, db.scope), daily_limit=200, per_refresh=100)

            def recover(draft, maximum, key):
                self.assertEqual(keys, [key])
                written = replace(draft, refreshed='t1')
                return written, replace(written), 11

            self.assertEqual(worker.step(recover), 'verified')
            self.assertEqual(worker.usage()['charged'], 111)
            self.assertEqual(worker.step(recover), 'idle')


    def test_M083_per_revision_cost_and_overrun_stop(self):
        with TemporaryDirectory() as tmp:
            db = Ledger(tmp, Scope('codex', 'project'), create=True)
            claim = Claim('desktop', 'version')
            pages = Pages(db)
            pages.register('status', [claim])
            db.record(claim, event_id='old', source='s1', kind='world', value='6')
            for _ in range(3):
                db.record(claim, event_id='fix', source='s2', kind='user', value='7', action='correct', expected=1)
            self.assertEqual(len(pages.pending()), 1)
            worker = Maintenance(db, daily_limit=1000, per_refresh=128)
            calls = []

            def publish(draft, cap, key):
                calls.append(key)
                written = replace(draft, refreshed='complete')
                return written, replace(written), 23 if len(calls) == 1 else cap + 1

            self.assertEqual(worker.step(publish), 'verified')
            self.assertEqual(worker.step(publish), 'idle')
            self.assertEqual(worker.usage(), dict(charged=23, requests=1, uncertain=0))
            db.record(claim, event_id='next', source='s3', kind='user', value='8', action='change', expected=2)
            with self.assertRaisesRegex(ValueError, 'exceeded'):
                worker.step(publish)
            self.assertEqual(Maintenance(Ledger(tmp, db.scope), daily_limit=1000, per_refresh=128).step(publish), 'paused')
            self.assertEqual(worker.usage()['charged'], 152)
            self.assertEqual(len(calls), 2)
            self.assertEqual(read(db)['injected'], ['s3'])


if __name__ == '__main__':
    print(json.dumps(compare(), ensure_ascii=False, indent=2))
