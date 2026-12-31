"""M099 uses only synthetic records under a new temporary root."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from memory_guard.erasure import LocalCopies
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import turn_key


LAYERS = ('original', 'facts', 'observations', 'pages', 'index', 'cache')
PROJECT = 'synthetic-erasure'
DROP = 'synthetic-private-099'
KEEP = 'synthetic-independent-099'


_CRASH = r'''
import os, sys
sys.path.insert(0, sys.argv[1])
from memory_guard.erasure import LocalCopies
from memory_guard.privacy import PrivacyStore

class Interrupted(LocalCopies):
    def _purge(self, layer, refs):
        done = super()._purge(layer, refs)
        if layer == 'observations' and done:
            os._exit(73)
        return done

with PrivacyStore('authority.sqlite3', 'codex') as privacy:
    Interrupted('copies', privacy, sys.argv[2]).erase('a-original', authorized=True)
'''


class ErasureTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='guard-erase-')))
        self.authority = self.root / 'authority.sqlite3'
        self.directory = self.root / 'copies'
        self.target = self.root / 'restored'
        self.now = 1_700_000_000
        self.privacy = self.enterContext(PrivacyStore(self.authority, 'codex'))
        self.copies = LocalCopies.create(self.directory, self.privacy, PROJECT,
                                         backup_days=14, clock=lambda: self.now)
        for prefix, marker in (('a-', DROP), ('b-', KEEP)):
            sources = ()
            for layer in LAYERS:
                turn = prefix + layer
                self.assertTrue(self.copies.put(layer, turn, marker + '/' + layer, sources=sources))
                sources = (turn,)
            self.privacy.manual(prefix + 'setting', marker, turn_id=turn_key(PROJECT, prefix + 'pages'))
        self.manifest = self.copies.backup()

    def reopen(self):
        self.privacy.close()
        self.privacy = self.enterContext(PrivacyStore(self.authority, 'codex'))
        self.copies = LocalCopies(self.directory, self.privacy, PROJECT, clock=lambda: self.now)

    def verify_clean(self, copies):
        # Read the actual files as well as the guarded path. Hiding a record
        # behind the privacy gate alone cannot satisfy this test.
        files = list(copies.online.iterdir())
        self.assertCountEqual([json.loads(p.read_bytes()) for p in files],
                              [KEEP + '/' + layer for layer in LAYERS])
        for layer in LAYERS:
            self.assertIsNone(copies.get(layer, 'a-' + layer))
            self.assertEqual(copies.get(layer, 'b-' + layer), KEEP + '/' + layer)
        self.assertEqual(self.privacy.preferences(), {'b-setting': KEEP})
        self.assertNotIn(DROP.encode(), self.authority.read_bytes())
        self.assertFalse(copies.put('original', 'a-original', DROP))
        self.assertFalse(copies.put('pages', 'late-page', DROP, sources=('a-observations',)))

    def test_M099_six_persisted_layers_and_backup_replay_before_publication(self):
        before = (self.directory / 'backup.json').read_bytes()
        self.assertEqual(before.count(DROP.encode()), 6)
        self.assertEqual(len(list(self.copies.online.iterdir())), 12)
        for flag in (False, 1, 'yes'):
            with self.assertRaises(PermissionError):
                self.copies.erase('a-original', authorized=flag)
        self.assertEqual(self.copies.get('pages', 'a-pages'), DROP + '/pages')
        self.assertIn('a-setting', self.privacy.preferences())
        self.now += 86400
        report = self.copies.erase('a-original', authorized=True)
        self.assertTrue(report['online_complete'])
        self.assertEqual(report['affected'], 6)
        self.assertEqual(report['layers'], dict.fromkeys(('preferences', *LAYERS), 'removed'))
        self.assertIn('backups', report['outside_control'])
        self.assertIn('external_hindsight', report['outside_control'])
        self.reopen()
        self.verify_clean(self.copies)
        manifest = self.copies.restore_manifest()
        self.assertEqual(manifest['backup_days'], report['backup_days'])
        self.assertEqual(report['backup_days'], 14)
        self.assertEqual(manifest['expires'] - manifest['created'], 14 * 86400)
        self.assertEqual(manifest['restore'], report['restore'])
        self.assertIn('tombstones', report['restore'])
        self.assertEqual(manifest['excluded'], dict.fromkeys(LAYERS, 1))
        self.assertNotIn(DROP, json.dumps([report, manifest]))
        self.assertNotIn('a-original', json.dumps([report, manifest]))
        rename = Path.rename

        def inspect(stage, target):
            self.assertFalse(self.target.exists())
            self.assertCountEqual([json.loads(p.read_bytes()) for p in (stage / 'online').iterdir()],
                                  [KEEP + '/' + layer for layer in LAYERS])
            return rename(stage, target)

        with patch.object(Path, 'rename', inspect):
            restored = self.copies.restore(self.target)
        self.verify_clean(restored)
        self.assertEqual((self.directory / 'backup.json').read_bytes(), before)

    def test_M099_process_death_denies_reads_and_recovery_then_allows_idempotent_retry(self):
        self.privacy.close()
        child = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', _CRASH,
                                str(Path(__file__).resolve().parents[1]), PROJECT],
                               cwd=self.root, timeout=15, capture_output=True,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(child.returncode, 73, child.stderr.decode(errors='replace'))
        self.reopen()
        pending = [json.loads(p.read_bytes()) for p in self.copies.online.iterdir()]
        self.assertCountEqual([v for v in pending if DROP in v],
                              [DROP + '/' + layer for layer in ('pages', 'index', 'cache')])
        self.assertIsNone(self.copies.get('pages', 'a-pages'))
        self.verify_clean(self.copies.restore(self.target))
        for _ in range(2):
            self.assertTrue(self.copies.erase('a-original', authorized=True)['online_complete'])
            self.reopen()
            self.verify_clean(self.copies)

    def test_M099_retention_uses_snapshot_time_and_expiry_is_enforced(self):
        self.now = self.manifest['expires'] - 1
        self.copies.erase('a-original', authorized=True)
        self.assertFalse(self.copies.expire())
        self.assertFalse(self.copies.restore_manifest()['expired'])
        self.now += 1
        self.reopen()
        self.assertTrue(self.copies.restore_manifest()['expired'])
        with self.assertRaises(ValueError):
            self.copies.restore(self.target)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.copies.expire())
        for name in ('backup.json', 'manifest.json'):
            self.assertFalse((self.directory / name).exists())
        self.verify_clean(self.copies)

    def test_M099_unconfirmed_purge_is_incomplete_and_retryable(self):
        purge = self.copies._purge

        def fault(layer, refs):
            if layer == 'pages':
                raise OSError(DROP)
            return purge(layer, refs)

        with patch.object(self.copies, '_purge', fault):
            report = self.copies.erase('a-original', authorized=True)
        self.assertFalse(report['online_complete'])
        self.assertEqual(report['layers']['pages'], 'failed')
        self.assertNotIn(DROP, json.dumps(report))
        self.reopen()
        self.assertTrue(self.copies.erase('a-original', authorized=True)['online_complete'])
        self.verify_clean(self.copies)

    def test_M099_missing_online_directory_is_not_evidence_of_removal(self):
        offline = self.root / 'detached'
        self.copies.online.rename(offline)
        report = self.copies.erase('a-original', authorized=True)
        self.assertFalse(report['online_complete'])
        self.assertTrue(all(report['layers'][layer] == 'failed' for layer in LAYERS))
        self.assertEqual(len(list(offline.iterdir())), 12)
        offline.rename(self.copies.online)
        self.assertTrue(self.copies.erase('a-original', authorized=True)['online_complete'])
        self.verify_clean(self.copies)

    def test_M099_same_identity_stale_privacy_copy_cannot_restore_tombstoned_content(self):
        old = self.root / 'before.sqlite3'
        self.privacy.close()
        old.write_bytes(self.authority.read_bytes())
        self.reopen()
        self.copies.erase('a-original', authorized=True)
        self.assertEqual({p.name for p in self.copies.required.iterdir()},
                         {self.privacy.turn_ref(turn_key(PROJECT, 'a-' + layer)) for layer in LAYERS})
        with PrivacyStore(old, 'codex') as stale:
            rolled_back = LocalCopies(self.directory, stale, PROJECT, clock=lambda: self.now)
            with self.assertRaises(ValueError):
                rolled_back.restore_manifest()
            with self.assertRaises(ValueError):
                rolled_back.restore(self.target)
        self.assertFalse(self.target.exists())
        self.verify_clean(self.copies.restore(self.target))

    def test_M099_old_authority_before_derivation_cannot_certify_erasure_or_publish_a_snapshot(self):
        folder = self.root / 'late'
        copies = LocalCopies.create(folder, self.privacy, PROJECT, backup_days=14)
        copies.put('original', 'late-root', DROP)
        copies.put('original', 'late-keep', KEEP)
        self.privacy.close()
        old = self.root / 'older.sqlite3'
        old.write_bytes(self.authority.read_bytes())
        self.reopen()
        copies = LocalCopies(folder, self.privacy, PROJECT)
        # The intermediate source need not itself have a file in this store.
        self.privacy.guard(turn_key(PROJECT, 'middle'), DROP, sources=[turn_key(PROJECT, 'late-root')])
        copies.put('facts', 'late-child', DROP, sources=['middle'])
        copies.put('pages', 'late-page', DROP, sources=['late-child'])
        copies.backup()
        self.assertNotIn(DROP, copies.lineage.read_text(encoding='utf-8'))
        self.assertNotIn('late-root', copies.lineage.read_text(encoding='utf-8'))

        def reject(privacy):
            stale = LocalCopies(folder, privacy, PROJECT)
            for operation in (lambda: stale.erase('late-root', authorized=True), stale.restore_manifest,
                              lambda: stale.restore(self.target), lambda: stale.get('pages', 'late-page')):
                with self.assertRaises(ValueError):
                    operation()
            self.assertEqual(list(stale.required.iterdir()), [])
            self.assertFalse(self.target.exists())
            self.assertTrue(privacy.allowed(turn_key(PROJECT, 'late-root')))

        with PrivacyStore(old, 'codex') as stale:
            reject(stale)
        self.privacy.close()
        current = self.authority.read_bytes()
        inode = self.authority.stat().st_ino
        self.authority.write_bytes(old.read_bytes())
        self.assertEqual(self.authority.stat().st_ino, inode)
        with PrivacyStore(self.authority, 'codex') as stale:
            reject(stale)
        self.authority.write_bytes(current)
        self.reopen()
        copies = LocalCopies(folder, self.privacy, PROJECT)
        for _ in range(2):
            report = copies.erase('late-root', authorized=True)
            self.assertTrue(report['online_complete'])
            self.assertEqual(report['affected'], 4)
        for store in (copies, copies.restore(self.target)):
            self.assertEqual([json.loads(p.read_bytes()) for p in store.online.iterdir()], [KEEP])
            self.assertIsNone(store.get('pages', 'late-page'))

    def test_M099_unmodified_duplicate_authority_cannot_issue_a_new_exclusion(self):
        self.privacy.close()
        duplicate = self.root / 'duplicate.sqlite3'
        duplicate.write_bytes(self.authority.read_bytes())
        with PrivacyStore(duplicate, 'codex') as other:
            stale = LocalCopies(self.directory, other, PROJECT)
            with self.assertRaisesRegex(ValueError, 'authority'):
                stale.erase('a-original', authorized=True)
            self.assertTrue(other.allowed(turn_key(PROJECT, 'a-original')))
        self.reopen()
        self.assertEqual(list(self.copies.required.iterdir()), [])
        self.assertTrue(self.copies.erase('a-original', authorized=True)['online_complete'])
        self.verify_clean(self.copies)

    def test_M099_reject_other_authorities_wrong_project_and_damaged_manifest(self):
        for client in ('codex', 'dsh'):
            with PrivacyStore(self.root / (client + '.sqlite3'), client) as other:
                with self.assertRaises(ValueError):
                    LocalCopies(self.directory, other, PROJECT)
        with self.assertRaises(ValueError):
            LocalCopies(self.directory, self.privacy, 'wrong-project')
        with self.assertRaises(FileExistsError):
            LocalCopies.create(self.directory, self.privacy, PROJECT, backup_days=1)
        self.copies.erase('a-original', authorized=True)
        path = self.directory / 'manifest.json'
        path.write_text(json.dumps(dict(self.manifest, expires=self.now)), encoding='utf-8')
        for action in (self.copies.restore_manifest, lambda: self.copies.restore(self.target), self.copies.expire):
            with self.assertRaises(ValueError):
                action()
        self.assertFalse(self.target.exists())
        self.assertTrue((self.directory / 'backup.json').is_file())


if __name__ == '__main__':
    unittest.main()
