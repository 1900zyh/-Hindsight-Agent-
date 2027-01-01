"""Interleavings of local refresh workers. The destination is a disposable JSON file."""
from contextlib import closing
from dataclasses import asdict, replace
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from memory_guard import Claim, Ledger, Scope
from memory_guard.maintenance import Maintenance
from memory_guard.pages import Pages, Snapshot


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.target = self.root / 'destination.json'
        self.now = 0
        self.db = Ledger(self.root, Scope('dsh', 'fixture'), create=True, clock=lambda: self.now)
        self.pages = Pages(self.db)
        self.claim = Claim('release', 'version')
        self.pages.register('status', [self.claim])
        self.db.record(self.claim, event_id='base', source='src', kind='world', value='6')
        self.writes = []

    def worker(self, *, daily=100):
        ledger = Ledger(self.root, self.db.scope, clock=lambda: self.now)
        return Maintenance(ledger, daily_limit=daily, per_refresh=10, lease=2)

    def correct(self):
        self.db.record(self.claim, event_id='fix', source='errata', kind='user', action='correct',
                       value='7', expected=1)

    def readback(self):
        data = json.loads(self.target.read_text(encoding='utf8'))
        data['references'] = tuple(data['references'])
        return Snapshot(**data)

    def commit(self, candidate, key):
        written = replace(candidate, refreshed=str(self.now))
        self.writes.append((written.content, key))
        self.target.write_text(json.dumps(asdict(written)), encoding='utf8')
        return written, self.readback()

    def run_next(self, *, daily=100):
        return self.worker(daily=daily).step(prepare=lambda draft, cap, key: (draft, 3), commit=self.commit)

    def test_M084_expired_preparation_blocks_replacement_until_it_returns(self):
        def slow(draft, cap, key):
            self.now = 3
            self.correct()
            self.assertEqual(self.run_next(), 'busy')
            self.assertFalse(self.pages.progress('fix')['pages_verified'])
            self.assertFalse(self.writes)
            self.now = 4
            return draft, 4

        result = self.worker().step(prepare=slow, commit=self.commit)
        self.assertEqual(result, 'superseded')
        self.assertFalse(self.writes)
        self.assertEqual(self.worker().usage(), dict(charged=4, requests=1, uncertain=0))
        self.assertEqual(self.run_next(), 'verified')
        self.assertEqual([x[0] for x in self.writes], ['release / version = 7'])
        self.assertTrue(self.pages.current(self.readback())['verified'])
        self.assertTrue(self.pages.progress('fix')['pages_verified'])
        self.assertEqual(self.run_next(), 'idle')
        self.assertEqual(self.worker().usage(), dict(charged=7, requests=2, uncertain=0))

    def test_M084_correction_during_a_valid_lease_cancels_publication(self):
        def amend(draft, cap, key):
            self.correct()
            return draft, 2

        self.assertEqual(self.worker().step(prepare=amend, commit=self.commit), 'superseded')
        self.assertFalse(self.target.exists())
        self.assertFalse(self.pages.progress('fix')['pages_verified'])
        self.assertEqual([row['rev'] for row in self.pages.pending()], [2])
        self.assertEqual(self.run_next(), 'verified')

    def test_M084_recheck_evidence_even_if_revision_is_unchanged(self):
        def lose_source(draft, cap, key):
            self.pages.invalidate(draft, 'gone', sources=draft.references)
            return draft, 3

        self.assertEqual(self.worker().step(prepare=lose_source, commit=self.commit), 'evidence_changed')
        self.assertFalse(self.target.exists())
        self.assertEqual(self.run_next(), 'missing_evidence')
        self.assertEqual(self.worker().usage(), dict(charged=3, requests=1, uncertain=0))

    def test_M084_expired_preparation_cannot_write_or_clear_a_newer_lease(self):
        def expire(draft, cap, key):
            self.now = 2
            return draft, 3

        self.assertEqual(self.worker().step(prepare=expire, commit=self.commit), 'expired')
        self.assertFalse(self.target.exists())
        self.assertEqual(self.pages.pending()[0]['reason'], 'expired')
        self.assertEqual(self.run_next(), 'verified')

    def test_M084_legacy_late_write_reopens_latest_job_after_an_independent_refresh(self):
        def slow_legacy(draft, cap, key):
            self.now = 3
            self.correct()
            # A second Maintenance worker must not race this legacy writer.
            self.assertEqual(self.run_next(), 'busy')
            self.assertEqual(self.worker().step(slow_legacy), 'busy')
            # Reproduce the old ordering via an independent external publisher.
            latest = self.pages.draft('status', 'release')
            self.assertEqual(self.pages.verify(*self.commit(latest, 'outside')), 'verified')
            self.now = 4
            return *self.commit(draft, key), 4

        self.assertEqual(self.worker().step(slow_legacy), 'expired')
        self.assertEqual(self.readback().content, 'release / version = 6')
        self.assertFalse(self.pages.progress('fix')['pages_verified'])
        self.assertFalse(self.pages.current(self.readback())['verified'])
        self.assertEqual([row['rev'] for row in self.pages.pending()], [2])
        self.assertEqual(self.worker().usage(), dict(charged=4, requests=1, uncertain=0))
        self.assertEqual(self.run_next(), 'verified')
        self.assertEqual(self.readback().content, 'release / version = 7')
        self.assertTrue(self.pages.progress('fix')['pages_verified'])

    def test_M084_legacy_exception_cannot_leave_a_newer_job_verified(self):
        def uncertain(draft, cap, key):
            self.correct()
            latest = self.pages.draft('status', 'release')
            self.assertEqual(self.pages.verify(*self.commit(latest, 'outside')), 'verified')
            self.commit(draft, key)
            raise TimeoutError('private failure detail')

        with self.assertRaises(TimeoutError):
            self.worker().step(uncertain)
        self.assertFalse(self.pages.progress('fix')['pages_verified'])
        self.assertEqual(self.pages.pending()[0]['reason'], 'TimeoutError')
        self.assertEqual(self.worker().usage(), dict(charged=10, requests=1, uncertain=1))
        self.assertEqual(self.run_next(daily=10), 'deferred')
        self.assertEqual(self.run_next(), 'verified')

    def test_M083_budget_and_candidate_checks_precede_the_write(self):
        def wrong(draft, cap, key):
            return replace(draft, content='release / version = 8'), 4

        self.assertEqual(self.worker().step(prepare=wrong, commit=self.commit), 'unverified_text')
        self.assertEqual(self.run_next(daily=13), 'deferred')
        with self.assertRaisesRegex(ValueError, 'exceeded'):
            self.worker().step(prepare=lambda draft, cap, key: (draft, cap + 1), commit=self.commit)
        self.assertEqual(self.run_next(), 'paused')
        self.assertEqual(self.worker().usage(), dict(charged=15, requests=2, uncertain=0))
        self.assertFalse(self.target.exists())

    def test_M083_commit_holds_ledger_write_lock_and_readback_must_match(self):
        def mismatch(draft, key):
            with closing(sqlite3.connect(self.db.path, timeout=0)) as other:
                with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                    other.execute('BEGIN IMMEDIATE')
            written, checked = self.commit(draft, key)
            return written, replace(checked, refreshed='old')

        self.assertEqual(self.worker().step(prepare=lambda d, cap, key: (d, 4), commit=mismatch),
                         'readback_mismatch')
        self.assertFalse(self.pages.progress('base')['pages_verified'])
        self.assertEqual(self.run_next(), 'verified')
        self.assertEqual(self.writes[0][1], self.writes[1][1])

    def _crash_during_publication(self, protocol):
        child = '''
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from memory_guard import Ledger, Scope
from memory_guard.maintenance import Maintenance
ledger = Ledger(sys.argv[2], Scope('dsh', 'fixture'), clock=lambda: 0)
def crash(candidate, key):
    Path(sys.argv[3]).write_text(key, encoding='ascii')
    os._exit(73)
worker = Maintenance(ledger, daily_limit=100, per_refresh=10, lease=2)
if sys.argv[4] == 'legacy':
    worker.step(lambda draft, cap, key: crash(draft, key))
elif sys.argv[4] == 'prepare':
    worker.step(prepare=lambda draft, cap, key: crash(draft, key), commit=crash)
else:
    worker.step(prepare=lambda draft, cap, key: (draft, 4), commit=crash)
'''
        result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', child,
                                 str(Path(__file__).resolve().parents[1]), str(self.root), str(self.target), protocol],
                                timeout=10, capture_output=True)
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertFalse(self.pages.progress('base')['pages_verified'])
        self.assertEqual(self.run_next(), 'busy')
        self.now = 2
        return self.target.read_text(encoding='ascii')

    def test_M085_crash_during_commit_requires_readback_after_restart(self):
        key = self._crash_during_publication('commit')
        self.assertEqual(self.worker().usage(), dict(charged=4, requests=1, uncertain=0))
        self.assertEqual(self.run_next(), 'verified')
        self.assertEqual(self.writes[0][1], key)
        self.assertTrue(self.pages.current(self.readback())['verified'])
        self.assertTrue((self.db.directory / 'maintenance-writer.sqlite3').exists())

    def test_M085_preparation_process_death_releases_lock_but_retains_usage_reservation(self):
        key = self._crash_during_publication('prepare')
        self.assertEqual(self.worker().usage(), dict(charged=10, requests=1, uncertain=1))
        self.assertEqual(self.run_next(daily=19), 'deferred')
        self.assertEqual(self.run_next(daily=20), 'verified')
        self.assertEqual(self.writes[0][1], key)
        self.assertTrue(self.pages.current(self.readback())['verified'])
        self.assertEqual(self.worker().usage(), dict(charged=13, requests=2, uncertain=1))

    def test_M085_legacy_process_death_releases_writer_but_retains_usage_reservation(self):
        key = self._crash_during_publication('legacy')
        self.assertEqual(self.worker().usage(), dict(charged=10, requests=1, uncertain=1))
        self.assertEqual(self.run_next(daily=19), 'deferred')
        self.assertEqual(self.run_next(daily=20), 'verified')
        self.assertEqual(self.writes[0][1], key)
        self.assertTrue(self.pages.current(self.readback())['verified'])
        self.assertEqual(self.worker().usage(), dict(charged=13, requests=2, uncertain=1))

    def test_invalid_protocol_never_consumes_budget(self):
        callback = Mock()
        for options in (dict(prepare=callback), dict(commit=callback),
                        dict(publish=callback, prepare=callback, commit=callback)):
            with self.assertRaises(ValueError):
                self.worker().step(**options)
        callback.assert_not_called()
        self.assertEqual(self.worker().usage()['requests'], 0)
