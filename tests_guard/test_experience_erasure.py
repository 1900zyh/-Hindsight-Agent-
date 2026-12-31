"""Test experience exclusion and erasure on isolated project and task stores."""
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard import Ledger, Scope
from memory_guard.erase_project import erase_project
from memory_guard.privacy import PrivacyStore
from memory_guard.tasks import TaskStore
from memory_guard.turns import turn_key


TARGET = 'synthetic-retest-remove-099'
KEEP = 'synthetic-independent-099'


class ExperienceErasureTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix='experience-clear-')))
        self.ledger = Ledger(root, Scope('dsh', 'fixture'), create=True)
        self.path = self.ledger.directory / 'tasks.sqlite3'
        self.policy = self.path.parent.parent / 'privacy.sqlite3'
        self.store = TaskStore(self.path, 'dsh', 'fixture')
        self.parent = turn_key('fixture', 'original')
        self.child = turn_key('fixture', 'retest')
        with PrivacyStore(self.policy, 'dsh') as privacy:
            privacy.guard(self.parent, TARGET)
            privacy.guard(self.child, TARGET, sources=[self.parent])
            self.ref, self.derived = map(privacy.turn_ref, (self.parent, self.child))
            self.other = privacy.turn_ref(turn_key('fixture', 'other'))

    def save(self, ref, text=TARGET, **extra):
        fields = dict(issue=text, component='preview', version='1', direction=text, attempt=text,
                      result='success', verification=text, evidence=text, origin='test', invalid_when=text)
        return self.store.record_experience(**(fields | extra), turn_ref=ref)

    def read(self, issue=TARGET):
        return TaskStore(self.path, 'dsh', 'fixture').experiences(issue, component='preview', version='1')

    def revoke(self):
        with PrivacyStore(self.policy, 'dsh') as privacy:
            privacy.block(self.parent)

    def erase(self):
        return erase_project(self.ledger, 'original', authorized=True)

    def test_M099_revoke_and_erase_all_attributed_fields_only(self):
        normal = self.save(self.other, KEEP)
        first = self.save(self.ref)
        second = self.save(self.derived, environment={'build': TARGET}, origin='assistant')
        self.assertEqual({item['id'] for item in self.read()}, {first, second})
        self.assertTrue(self.read()[0]['applicable'])
        self.assertIn(TARGET.encode(), self.path.read_bytes())
        with self.assertRaises(PermissionError):
            self.erase()
        self.revoke()
        self.assertEqual(self.read(), [])
        self.assertIsNone(self.save(self.derived))
        self.assertIsNone(self.save(self.ref))
        with self.assertRaises(PermissionError):
            erase_project(self.ledger, 'original', authorized=1)
        self.assertIn(TARGET.encode(), self.path.read_bytes())
        for _ in range(2):
            receipt = self.erase()
            self.assertEqual((receipt['status'], receipt['experiences'], receipt['pending_experiences']),
                             ('cleared', 2, 0))
            self.assertNotIn(TARGET, str(receipt))
            self.assertNotIn(TARGET.encode(), self.path.read_bytes())
            self.assertNotIn(TARGET.encode(), self.ledger.path.read_bytes())
            self.assertEqual(self.read(), [])
            self.assertEqual(self.read(KEEP)[0]['id'], normal)
            self.assertTrue(self.read(KEEP)[0]['applicable'])
        self.assertGreater(self.save(self.other, 'new-fix'), second)

    def test_M099_unattributed_legacy_data_is_preserved_and_disclosed(self):
        old = self.save(None, KEEP)
        self.assertEqual(self.read(KEEP)[0]['id'], old)
        self.revoke()
        report = self.erase()
        self.assertEqual((report['status'], report['unattributed_experiences']), ('unverified', 1))
        self.assertIn('unattributed_task_experiences', report['outside_control'])
        self.save(self.other, 'unrelated')
        self.assertEqual(self.read(KEEP)[0]['id'], old)
        self.assertEqual(self.erase()['unattributed_experiences'], 1)
        self.assertIn(KEEP.encode(), self.path.read_bytes())

    def test_M029_M099_removed_retest_cannot_reactivate_earlier_method(self):
        self.save(None, KEEP)
        self.save(self.derived, issue=KEEP, attempt=KEEP, result='failure')
        self.assertFalse(any(x['applicable'] for x in self.read(KEEP)))
        self.revoke()
        for _ in range(2):
            older, = self.read(KEEP)
            self.assertNotIn('attempt', older)
            self.assertNotIn('verification', older)
            self.assertFalse(older['applicable'])
            self.assertEqual(self.erase()['experiences'], 1)
        self.assertNotIn(TARGET.encode(), self.path.read_bytes())
        fresh = self.save(self.other, KEEP)
        self.assertEqual(self.read(KEEP)[0]['id'], fresh)
        self.assertTrue(self.read(KEEP)[0]['applicable'])

    def test_M099_missing_and_duplicate_stores_cannot_clear_the_original(self):
        self.save(self.ref)
        saved = self.path.rename(self.path.with_suffix('.archive'))
        self.revoke()
        for _ in range(2):
            report = self.erase()
            self.assertEqual((report['status'], report['pending_experiences']), ('partial', 1))
            self.assertIn(TARGET.encode(), saved.read_bytes())
            if not self.path.exists():
                self.path.write_bytes(saved.read_bytes())
        self.assertIn(TARGET.encode(), self.path.read_bytes())
        self.path.rename(self.path.with_suffix('.copy'))
        saved.rename(self.path)
        self.assertEqual(self.erase()['status'], 'cleared')
        self.assertNotIn(TARGET.encode(), self.path.read_bytes())

    def test_M099_missing_or_replaced_privacy_authority_cannot_reveal_an_old_copy(self):
        self.save(self.ref)
        self.revoke()
        original = self.policy.rename(self.policy.with_suffix('.offline'))
        self.assertEqual(self.read(), [])
        self.assertIsNone(self.save(self.ref))
        with PrivacyStore(self.policy, 'dsh'):
            self.assertEqual(self.read(), [])
            self.assertIsNone(self.save(self.ref))
        self.policy.rename(self.policy.with_suffix('.replacement'))
        original.rename(self.policy)
        self.assertEqual(self.erase()['status'], 'cleared')

    def test_M099_replaying_old_task_and_privacy_files_does_not_revive_an_erased_retest(self):
        self.save(self.derived)
        self.save(self.other, KEEP)
        tasks, policy = self.path.read_bytes(), self.policy.read_bytes()
        self.revoke()
        self.assertEqual(self.erase()['status'], 'cleared')
        self.path.write_bytes(tasks)
        self.policy.write_bytes(policy)
        self.assertEqual(self.read(), [])
        self.assertIsNone(self.save(self.derived))
        self.assertTrue(self.read(KEEP)[0]['applicable'])
        self.revoke()
        self.assertEqual(self.erase()['status'], 'cleared')
        self.assertNotIn(TARGET.encode(), self.path.read_bytes())

    def test_M099_disagreement_or_failed_update_does_not_clear_experience(self):
        key = self.save(self.derived)
        self.revoke()
        with patch('memory_guard.erase_project._tasks', side_effect=sqlite3.DatabaseError):
            with self.assertRaises(sqlite3.DatabaseError):
                self.erase()
        self.assertIn(TARGET.encode(), self.path.read_bytes())
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE task_experiences SET turn_ref=? WHERE id=?', (self.other, key))
        self.assertEqual(self.read(), [])
        self.assertEqual(self.erase()['pending_experiences'], 1)
        self.assertIn(TARGET.encode(), self.path.read_bytes())

    def test_M099_invalid_origin_and_wrong_project_do_not_write_any_payload(self):
        for ref in (True, '', 'source-text', 'A' * 64):
            with self.assertRaises(ValueError):
                self.save(ref)
        self.assertFalse(self.path.exists())
        self.store = TaskStore(self.path, 'dsh', 'different')
        with self.assertRaises(ValueError):
            self.save(self.ref)
        self.assertNotIn(TARGET.encode(), self.path.read_bytes())

    def test_M099_new_attribution_requires_crash_atomic_journals(self):
        self.save(None, KEEP)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        with self.assertRaisesRegex(ValueError, 'journals'):
            self.save(self.ref)
        self.assertEqual(self.read(), [])
        self.assertTrue(self.read(KEEP)[0]['applicable'])
        with self.ledger.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='experience_sources'").fetchone())

    def test_M099_erasing_one_link_never_erases_an_unattributed_copy_by_text(self):
        independent = self.save(None)
        self.save(self.ref)
        self.revoke()
        report = self.erase()
        self.assertEqual((report['experiences'], report['unattributed_experiences']), (1, 1))
        item, = self.read()
        self.assertEqual(item['id'], independent)
        self.assertFalse(item['applicable'])
        self.assertIn(TARGET.encode(), self.path.read_bytes())
        self.assertIn('unattributed_task_experiences', report['outside_control'])
