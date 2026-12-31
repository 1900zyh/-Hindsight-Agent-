"""Verify physical rows, replay barriers and mixed provenance on disposable stores."""
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.__main__ import dispatch
from memory_guard.erase_project import erase_project
from memory_guard.pages import Pages
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read
from memory_guard.recovery import recover_project
from memory_guard.tasks import TaskStore
from memory_guard.turns import turn_key


DROP = 'synthetic-archived-source-719'
KEEP = 'synthetic-independent-417'


class ProjectErasureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.home = self.root / 'current'
        self.scope = Scope('codex', 'synthetic')
        self.ledger = Ledger(self.home, self.scope, create=True)
        self.privacy = self.ledger.directory.parent / 'privacy.sqlite3'
        self.path = self.ledger.directory / 'tasks.sqlite3'
        self.tasks = TaskStore(self.path, **asdict(self.scope))
        self.claim = Claim('export', 'version')
        self.pages = Pages(self.ledger)
        self.pages.register('status', [self.claim])
        self.ledger.record(self.claim, source='early', event_id='early', kind='world', value='old-1')
        self.revision = dict(event_id='updated', source='source-2', kind='user', action='correct', expected=1,
                             value=DROP, reason=DROP, fragment=DROP, aliases=[DROP], via=DROP,
                             links=[Claim(DROP, 'note')])
        dispatch('ingest', self.home, dict(self.revision, **asdict(self.scope), claim=asdict(self.claim),
                                           turn_id='derived', sources=['parent'], links=[asdict(Claim(DROP, 'note'))]))
        self.ledger.record(Claim('other', 'version'), source='independent', event_id='third',
                           kind='world', value=KEEP)
        self.page = replace(self.pages.draft('status', 'Status'), refreshed='time')
        self.assertEqual(self.pages.verify(self.page, self.page), 'verified')
        self.assertIn(DROP.encode(), self.ledger.path.read_bytes())

    def exclude(self):
        with PrivacyStore(self.privacy, self.scope.client) as store:
            store.block(turn_key(self.scope.project, 'parent'))
            self.ref = store.turn_ref(turn_key(self.scope.project, 'derived'))

    def checkpoint(self, task, event, turn, rev, **fields):
        result = dispatch('checkpoint', self.home, dict(asdict(self.scope), task_id=task, event_id=event,
                          expected_revision=rev, turn_id=turn, changes=fields))
        self.assertEqual(result['status'], 'saved')

    def permit(self, answer):
        self.checkpoint('one', 'start', 'derived', 0, goal=DROP, allowed_actions=[DROP])
        self.checkpoint('one', 'progress', 'parent', 1, progress=DROP)
        version = self.tasks.propose('one', DROP, session='s', turn='q', expected_revision=2)['version']
        self.tasks.confirm('one', DROP, session='s', turn='q', version=version, reply='确认',
                           origin='live_user', source='confirm')
        result = self.tasks.execute_once('one', DROP, version=version, operation_id='op', run=lambda _: answer)
        self.assertEqual(result['status'], 'succeeded' if answer else 'unknown')
        return version

    def test_M099_payloads_removed_without_rolling_back_a_correction_or_reusing_a_grant(self):
        version = self.permit(DROP)
        self.checkpoint('two', 'other', 'independent', 0, goal=KEEP)
        self.assertIn(DROP.encode(), self.path.read_bytes())
        self.exclude()
        for _ in range(2):
            report = erase_project(self.ledger, 'parent', authorized=True)
            self.assertEqual((report['status'], report['events'], report['tasks']), ('cleared', 1, 1))
            self.assertNotIn(DROP, str(report))
            for path in (self.ledger.path, self.path):
                self.assertNotIn(DROP.encode(), path.read_bytes())
                self.assertIn(KEEP.encode(), path.read_bytes())
            self.assertEqual(self.ledger.revision, 3)
            self.assertEqual(self.ledger.record(self.claim, turn_ref=self.ref, **self.revision), 2)
            self.assertEqual(self.ledger.resolve(self.claim)['status'], 'unverified')
            self.assertEqual(read(self.ledger)['injected'], ['independent'])
            self.assertTrue(self.ledger.excluded_source('source-2'))
            self.assertFalse(self.pages.current(self.page)['verified'])
            self.assertEqual(self.tasks.resume()['task']['goal'], KEEP)
            self.assertEqual(self.tasks.history('one'), [])
            retry = self.tasks.execute_once('one', DROP, version=version, operation_id='op', run=self.fail)
            self.assertEqual(retry, {'status': 'blocked', 'executed': False})
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM task_receipts WHERE operation='op'").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT max(revision) FROM task_events WHERE task='one'").fetchone()[0], 2)

    def test_M099_retry_preserves_a_new_independently_verified_revision(self):
        self.exclude()
        erase_project(self.ledger, 'parent', authorized=True)
        self.assertEqual(self.pages.pending()[0]['reason'], 'evidence_changed')
        self.ledger.record(self.claim, source='late', event_id='new', value=KEEP, kind='user',
                           action='correct', expected=3)
        draft = replace(self.pages.draft('status', 'Status'), refreshed='new-time')
        self.assertEqual(self.pages.verify(draft, draft), 'verified')
        erase_project(self.ledger, 'parent', authorized=True)
        self.assertTrue(self.pages.current(draft)['verified'])
        self.assertEqual(self.pages.pending(), [])

    def test_M099_old_sensitive_backup_is_refused_before_publication(self):
        before, after = self.root / 'before.sqlite3', self.root / 'after.sqlite3'
        self.ledger.backup(before)
        self.exclude()
        self.assertEqual(erase_project(self.ledger, 'parent', authorized=True)['status'], 'cleared')
        self.assertFalse(self.path.exists())
        with self.assertRaisesRegex(ValueError, 'divergent backup'):
            recover_project(self.ledger, before, self.root / 'copy', expected=3)
        self.assertFalse((self.root / 'copy').exists())
        self.assertIn(DROP.encode(), before.read_bytes())
        self.ledger.backup(after)
        restored = recover_project(self.ledger, after, self.root / 'copy', expected=3)
        self.assertNotIn(DROP.encode(), restored.path.read_bytes())
        self.assertEqual(read(restored)['injected'], ['independent'])
        self.assertEqual(restored.resolve(self.claim)['status'], 'unverified')

    def test_M099_exclusion_and_authority_are_both_required(self):
        with self.assertRaises(PermissionError):
            erase_project(self.ledger, 'parent', authorized=True)
        self.exclude()
        for flag in (False, 'yes', 1):
            with self.assertRaises(PermissionError):
                erase_project(self.ledger, 'parent', authorized=flag)
        with self.assertRaises(PermissionError):
            erase_project(self.ledger, 'other', authorized=True)
        self.assertIn(DROP.encode(), self.ledger.path.read_bytes())

    def test_M099_mixed_tasks_and_unreconciled_operations_remain_hidden_for_review(self):
        self.permit(None)
        self.checkpoint('two', 'create', 'other', 0, goal=KEEP)
        self.checkpoint('two', 'advance', 'derived', 1, progress=DROP)
        self.exclude()
        report = erase_project(self.ledger, 'parent', authorized=True)
        self.assertEqual((report['status'], report['mixed_tasks'], report['pending_tasks']), ('partial', 1, 1))
        self.assertIn(KEEP.encode(), self.path.read_bytes())
        self.assertIn(DROP.encode(), self.path.read_bytes())
        self.assertEqual(self.tasks.resume()['status'], 'missing')

    def test_M099_missing_or_replaced_store_keeps_all_attributed_tasks_pending_until_retry(self):
        for status in ('active', 'completed', 'paused'):
            task = 'job-' + status
            self.checkpoint(task, task + '-start', 'derived', 0, goal=DROP)
            if status != 'active':
                self.checkpoint(task, task + '-end', 'parent', 1, status=status)
        offline = self.path.rename(self.path.with_suffix('.offline'))
        original = offline.read_bytes()
        self.assertIn(DROP.encode(), original)
        self.exclude()

        def pending():
            report = erase_project(self.ledger, 'parent', authorized=True)
            self.assertEqual((report['status'], report['tasks'], report['pending_tasks']), ('partial', 0, 3))
            self.assertNotIn(DROP, str(report))
            self.assertNotIn('job-', str(report))
            self.assertEqual(offline.read_bytes(), original)

        pending()
        self.assertFalse(self.path.exists())
        self.path.write_bytes(original)
        pending()  # Even a byte-for-byte replacement leaves the original intact.
        self.assertEqual(self.path.read_bytes(), original)
        self.path.rename(self.path.with_suffix('.duplicate'))
        self.checkpoint('job-active', 'different-start', 'independent', 0, goal=KEEP)
        substitute = self.path.read_bytes()
        pending()
        self.assertEqual(self.path.read_bytes(), substitute)
        self.path.rename(self.path.with_suffix('.substitute'))
        offline.rename(self.path)
        for _ in range(2):
            report = erase_project(self.ledger, 'parent', authorized=True)
            self.assertEqual((report['status'], report['tasks'], report['pending_tasks']), ('cleared', 3, 0))
            self.assertNotIn(DROP.encode(), self.path.read_bytes())

    def test_M099_same_file_missing_an_event_origin_cannot_count_its_sibling_as_proof(self):
        self.checkpoint('one', 'first', 'derived', 0, goal=DROP)
        self.checkpoint('one', 'second', 'derived', 1, progress=DROP)
        self.exclude()
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT * FROM task_origins WHERE event='first'").fetchone()
            db.execute("DELETE FROM task_origins WHERE event='first'")
        report = erase_project(self.ledger, 'parent', authorized=True)
        self.assertEqual((report['status'], report['pending_tasks']), ('partial', 1))
        self.assertIn(DROP.encode(), self.path.read_bytes())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT INTO task_origins VALUES (?,?,?,?)', row)
        self.assertEqual(erase_project(self.ledger, 'parent', authorized=True)['status'], 'cleared')
        self.assertNotIn(DROP.encode(), self.path.read_bytes())

    def test_M099_legacy_active_time_receipt_still_requires_the_missing_task(self):
        self.checkpoint('old', 'before', 'derived', 0, goal=DROP)
        with self.ledger.connect(write=True) as db:
            db.execute('DROP TABLE checkpoint_sources')
        offline = self.path.rename(self.path.with_suffix('.offline'))
        self.exclude()
        report = erase_project(self.ledger, 'parent', authorized=True)
        self.assertEqual((report['status'], report['pending_tasks']), ('partial', 1))
        offline.rename(self.path)
        self.assertEqual(erase_project(self.ledger, 'parent', authorized=True)['status'], 'cleared')
        self.assertNotIn(DROP.encode(), self.path.read_bytes())

    def test_M099_failure_does_not_publish_partial_mutations_or_expose_excluded_data(self):
        self.checkpoint('one', 'start', 'derived', 0, goal=DROP)
        self.exclude()
        with patch('memory_guard.erase_project._tasks', side_effect=sqlite3.DatabaseError):
            with self.assertRaises(sqlite3.DatabaseError):
                erase_project(self.ledger, 'parent', authorized=True)
        self.assertIn(DROP.encode(), self.ledger.path.read_bytes())
        self.assertEqual(self.ledger.resolve(self.claim)['status'], 'unverified')
        self.assertEqual(self.tasks.resume()['status'], 'missing')
        self.assertEqual(erase_project(self.ledger, 'parent', authorized=True)['status'], 'cleared')

    def test_M099_wal_is_rejected_before_either_database_is_modified(self):
        self.checkpoint('one', 'start', 'derived', 0, goal=DROP)
        self.exclude()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        with self.assertRaisesRegex(ValueError, 'journal'):
            erase_project(self.ledger, 'parent', authorized=True)
        self.assertIn(DROP.encode(), self.ledger.path.read_bytes())
        self.assertIn(DROP.encode(), self.path.read_bytes())
