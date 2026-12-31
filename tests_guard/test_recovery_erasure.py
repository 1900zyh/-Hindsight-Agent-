"""Pre-deletion ledger backups and independent exclusions, on synthetic files only."""
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.erase_project import erase_project
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read
from memory_guard.recovery import recover_project
from memory_guard.tasks import TaskStore
from memory_guard.turns import turn_key


DROP = 'ERASE-ON-RECOVERY-099'
KEEP = 'KEEP-INDEPENDENT-099'


class RecoveryErasureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix='sealed-replay-')))
        self.scope = Scope('dsh', 'fixture')
        self.authority = Ledger(self.root / 'active', self.scope, create=True)
        self.backup = self.root / 'before.sqlite3'
        self.target = self.root / 'restored'
        self.policy = self.authority.directory.parent / 'privacy.sqlite3'
        self.claim = Claim('base', 'version')
        self.other = Claim('independent', 'version')
        self.parent, self.middle, self.child = [turn_key('fixture', v) for v in ('parent', 'middle', 'child')]
        with PrivacyStore(self.policy, 'dsh') as auth:
            auth.guard(self.middle, DROP, sources=[self.parent])
            auth.guard(self.child, DROP, sources=[self.middle])
            self.ref = auth.turn_ref(self.child)
            auth.guard(turn_key('unrelated', 'child'), KEEP, sources=[turn_key('unrelated', 'parent')])
        self.authority.record(self.claim, event_id='initial', source='old', value='6', kind='world')
        self.authority.record(self.claim, event_id='fixed', source='fix', value=DROP, aliases=[DROP],
                              reason=DROP, fragment=DROP, via=DROP, links=[Claim(DROP, 'note')], turn_ref=self.ref,
                              kind='user', action='correct', expected=1)
        self.authority.record(self.other, event_id='other', source='unrelated', value=KEEP, kind='world')
        self.authority.backup(self.backup)
        self.digest = sha256(self.backup.read_bytes()).hexdigest()

    def block(self):
        with PrivacyStore(self.policy, 'dsh') as auth:
            auth.block(self.parent)

    def recover(self, digest=None):
        return recover_project(self.authority, self.backup, self.target, expected=self.authority.revision,
                               erased_backup_sha256=digest)

    def assert_filtered(self, copy):
        self.assertEqual(copy.resolve(self.claim)['status'], 'unverified')
        self.assertEqual(copy.resolve(self.other)['value'], KEEP)
        self.assertNotIn(DROP, read(copy)['context'])
        self.assertIn(KEEP.encode(), copy.path.read_bytes())
        self.assertFalse((copy.directory / 'tasks.sqlite3').exists())
        for path in copy.directory.parent.rglob('*'):
            if path.is_file():
                self.assertNotIn(DROP.encode(), path.read_bytes())
        with PrivacyStore(copy.directory.parent / 'privacy.sqlite3', 'dsh', readonly=True) as auth:
            self.assertFalse(auth.allowed(self.child))
            self.assertFalse(auth.settings()['learning'])
        self.assertIn(DROP.encode(), self.backup.read_bytes())
        self.assertEqual(sha256(self.backup.read_bytes()).hexdigest(), self.digest)

    def test_M020_M087_M099_quarantine_excludes_bodies_before_staging_and_after_snapshot(self):
        self.authority.record(Claim('later', 'version'), event_id='late', source='late', value=DROP,
                              turn_ref=self.ref, kind='world')
        self.block()
        restore = self.authority.restore

        def inspect(*args, **kwargs):
            staged = restore(*args, **kwargs)
            self.assertFalse(self.target.exists())
            self.assert_filtered(staged)
            return staged

        with patch.object(self.authority, 'restore', inspect):
            copy = self.recover()
        self.assertEqual(copy.revision, 4)
        self.assert_filtered(copy)
        # Suppression must not silently turn into deletion of the authority.
        self.assertIn(DROP.encode(), self.authority.path.read_bytes())

    def test_M099_sealed_backup_replays_only_exact_approved_redactions(self):
        self.block()
        self.assertEqual(erase_project(self.authority, 'parent', authorized=True)['status'], 'cleared')
        self.assertNotIn(DROP.encode(), self.authority.path.read_bytes())
        for digest in (None, 'a' * 64, True):
            with self.assertRaises(ValueError):
                self.recover(digest)
            self.assertFalse(self.target.exists())
        self.assert_filtered(self.recover(self.digest))

    def test_M099_old_digest_and_exclusions_cannot_waive_other_prefix_checks(self):
        self.block()
        erase_project(self.authority, 'parent', authorized=True)
        initial = self.backup.read_bytes()
        for edit in ("UPDATE events SET request='different' WHERE rev=2",
                     "UPDATE events SET payload=json_set(payload,'$.source','different') WHERE rev=2",
                     "UPDATE events SET payload=json_set(payload,'$.turn_ref','other') WHERE rev=2",
                     "UPDATE events SET payload=json_set(payload,'$.value','different') WHERE rev=3",
                     "DELETE FROM events WHERE rev=1"):
            self.backup.write_bytes(initial)
            with closing(sqlite3.connect(self.backup)) as archive, archive:
                archive.execute(edit)
            with self.assertRaisesRegex(ValueError, 'digest'):
                self.recover(self.digest)
            with self.assertRaisesRegex(ValueError, 'divergent'):
                self.recover(sha256(self.backup.read_bytes()).hexdigest())
            self.assertFalse(self.target.exists())

    def test_M087_M099_restored_project_propagates_new_restrictions_without_importing_grants(self):
        tasks = TaskStore(self.authority.directory / 'tasks.sqlite3', 'dsh', 'fixture')
        with PrivacyStore(self.policy, 'dsh') as auth:
            task_turn, experience_turn = (turn_key('fixture', name) for name in ('task', 'repair'))
            for key in (task_turn, experience_turn):
                auth.guard(key, DROP, sources=[self.child])
            task_ref, experience_ref = map(auth.turn_ref, (task_turn, experience_turn))
        tasks.checkpoint('task', dict(goal=DROP, allowed_actions=['publish']), expected_revision=0,
                         event_id='checkpoint', turn_ref=task_ref)
        plan = tasks.propose('task', 'publish', session='s', turn='q', expected_revision=1)
        grant = tasks.confirm('task', 'publish', version=plan['version'], session='s', turn='q',
                              reply='确认', origin='live_user', source='receipt')
        self.assertEqual(grant['status'], 'approved')
        self.assertIsInstance(tasks.record_experience('fault', component='index', version='1', direction=DROP,
                              attempt=DROP, result='success', verification=DROP, evidence=DROP, origin='test',
                              turn_ref=experience_ref), int)
        source = self.recover()
        self.assertEqual(source.resolve(self.claim)['value'], DROP)
        second = self.root / 'second.sqlite3'
        source.backup(second)
        copy = recover_project(source, second, self.root / 'again', expected=3)
        self.assertFalse((copy.directory / 'tasks.sqlite3').exists())
        with PrivacyStore(copy.directory.parent / 'privacy.sqlite3', 'dsh') as auth:
            self.assertEqual(auth._db.execute('SELECT count(*) FROM lineage').fetchone()[0], 4)
            auth.block(self.parent)
            for key in (self.child, task_turn, experience_turn):
                self.assertFalse(auth.allowed(key))
        self.assertEqual(copy.resolve(self.claim)['status'], 'unverified')
        self.assertEqual(copy.resolve(self.other)['value'], KEEP)
        self.assertEqual(erase_project(copy, 'parent', authorized=True)['status'], 'cleared')
        self.assert_filtered(copy)

    def test_M099_late_parent_binding_aborts_publication(self):
        original = self.authority.restore

        def late(*args, **kwargs):
            restored = original(*args, **kwargs)
            with PrivacyStore(self.policy, 'dsh') as auth:
                auth.guard(self.child, DROP, sources=[turn_key('fixture', 'additional')])
            return restored

        with patch.object(self.authority, 'restore', late), self.assertRaisesRegex(ValueError, 'ancestry'):
            self.recover()
        self.assertFalse(self.target.exists())
