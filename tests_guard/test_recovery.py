"""Synthetic interruption, restart, offline replay and fail-closed publication."""
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard.__main__ import dispatch
from memory_guard.maintenance import Maintenance
from memory_guard.ledger import Claim, Ledger, Scope, encode
from memory_guard.pages import Pages
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read, search
from memory_guard.recovery import recover_project
from memory_guard.tasks import TaskStore


# os._exit bypasses Python teardown. This child dies after COMMIT and before
# the first page publication. Both subsequent runs use fresh interpreters.
_CHILD = r'''
import os, sys
from dataclasses import replace
sys.path.insert(0, sys.argv[1])
from memory_guard import Ledger, Scope, Claim
from memory_guard.ledger import encode
from memory_guard.maintenance import Maintenance
from memory_guard.pages import Pages
from memory_guard.reader import read

home, mode = sys.argv[2:]
ledger = Ledger(home, Scope('codex', 'synthetic'))
if mode == 'crash':
    ledger.record(Claim('build', 'version'), event_id='fix', source='current', kind='user',
                  value='CURRENT', action='correct', expected=1)
    os._exit(73)

def publish(draft, maximum, key):
    if draft.content != 'build / version = CURRENT' or draft.references != ('current',):
        raise AssertionError('unexpected stale content')
    written = replace(draft, refreshed='receipt')
    readback = replace(written, refreshed='wrong') if mode == 'fail' else replace(written)
    return written, readback, 1

worker = Maintenance(ledger, daily_limit=20, per_refresh=5)
result = worker.step(publish)
print(encode([result, Pages(ledger).progress('fix')['pages_verified'], read(ledger)['injected']]))
'''


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.home, self.target = self.root / 'authority', self.root / 'recovered'
        self.backup = self.root / 'backup.sqlite3'
        self.scope = Scope('codex', 'synthetic')
        self.claim = Claim('build', 'version')
        self.authority = Ledger(self.home, self.scope, create=True)
        self.pages = Pages(self.authority)
        self.privacy = self.authority.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(self.privacy, self.scope.client):
            pass
        self.pages.register('status', [self.claim])
        self.authority.record(self.claim, event_id='initial', source='old', value='OLD-BUILD', kind='world')
        self.old = self.publish('status')

    def publish(self, page):
        draft = replace(self.pages.draft(page, 'Status'), refreshed='before')
        self.assertEqual(self.pages.verify(draft, replace(draft)), 'verified')
        return draft

    def recover(self):
        return recover_project(self.authority, self.backup, self.target, expected=self.authority.revision)

    def child(self, mode, status=0):
        process = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', _CHILD,
                                  str(Path(__file__).resolve().parents[1]), str(self.home), mode],
                                 cwd=self.root, capture_output=True, timeout=20,
                                 creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(process.returncode, status, process.stderr.decode(errors='replace'))
        if status == 0:
            return json.loads(process.stdout)

    def test_M087_recovery_keeps_the_stop_but_discards_the_old_worker_lease(self):
        self.authority.backup(self.backup)
        with self.authority.connect(write=True) as db:
            db.execute("INSERT INTO worker VALUES(0,'over_budget',0)")
            db.execute("INSERT INTO worker VALUES(1,'previous',9999999999)")
        recovered = self.recover()
        worker = Maintenance(recovered, daily_limit=100, per_refresh=10)
        self.assertTrue(worker.paused())
        self.assertEqual(worker.step(self.fail), 'paused')
        with recovered.connect() as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT slot,ticket FROM worker')],
                             [(0, 'over_budget')])

    def test_M085_committed_correction_survives_abrupt_exit_and_restarts(self):
        self.child('crash', status=73)
        restarted = Ledger(self.home, self.scope)
        pages = Pages(restarted)
        self.assertEqual(restarted.revision, 2)
        self.assertEqual(read(restarted)['injected'], ['current'])
        self.assertFalse(pages.current(self.old)['verified'])
        self.assertNotIn('OLD-BUILD', pages.current(self.old)['context'])
        self.assertEqual(pages.verify(self.old, self.old), 'superseded')
        stage = pages.progress('fix')
        self.assertTrue(stage['saved'] and stage['old_disabled'])
        self.assertFalse(stage['pages_verified'])
        self.assertEqual([(job['rev'], job['state']) for job in pages.pending()], [(2, 'pending')])
        self.assertEqual(self.child('fail'), ['readback_mismatch', False, ['current']])
        self.assertEqual(pages.pending()[0]['reason'], 'readback_mismatch')
        self.assertEqual(self.child('retry'), ['verified', True, ['current']])
        self.assertEqual(pages.pending(), [])
        self.assertEqual(self.child('retry'), ['idle', True, ['current']])

    def test_M087_replay_before_open_and_no_old_derived_content_or_permission(self):
        withdrawn = Claim('delivery', 'rule')
        hidden = Claim('component', 'diagnostic')
        self.pages.register('policy', [withdrawn])
        self.authority.record(withdrawn, event_id='rule', source='policy', value='OLD-RULE', kind='world')
        policy_page = self.publish('policy')
        with PrivacyStore(self.privacy, self.scope.client) as privacy:
            privacy.manual('format', 'OLD-RULE', context=self.scope.project)
            privacy.manual('style', 'OTHER-PROJECT-BODY', context='other')
            privacy.manual('display', 'PRIVATE-GLOBAL-BODY', local_only=True)
            privacy.guard(encode([self.scope.project, 'derived']), 'allowed',
                          sources=[encode([self.scope.project, 'source-turn'])])
            turn = privacy.turn_ref(encode([self.scope.project, 'derived']))
        self.authority.record(hidden, event_id='diagnosis', source='report', kind='world',
                              value='OLD-DIAGNOSIS', turn_ref=turn)
        tasks = TaskStore(self.authority.directory / 'tasks.sqlite3', self.scope.client, self.scope.project)
        tasks.checkpoint('t', dict(goal='OLD-RULE', allowed_actions=['release']), expected_revision=0,
                         event_id='task', turn_ref=turn)
        version = tasks.propose('t', 'release', session='s', turn='q', expected_revision=1)['version']
        tasks.confirm('t', 'release', session='s', turn='q', version=version,
                      reply='确认', source='previous', origin='live_user')
        self.assertEqual(tasks.authorization('t', 'release')['status'], 'approved')
        self.authority.backup(self.backup)
        self.authority.record(self.claim, event_id='fix', source='new', kind='user', value='CURRENT',
                              action='correct', expected=self.authority.revision)
        self.authority.record(withdrawn, event_id='revoke', source='change', kind='user', action='withdraw',
                              expected=self.authority.revision)
        with PrivacyStore(self.privacy, self.scope.client) as privacy:
            privacy.withdraw('format', context=self.scope.project)
            privacy.block(encode([self.scope.project, 'source-turn']))
            expected = privacy.tombstones()
        # Only the temporary public target is probed. A reader cannot enter it
        # while the independent ledger is still being replayed and checked.
        original = self.authority.restore

        def observe(*args, **kwargs):
            restored = original(*args, **kwargs)
            self.assertFalse(self.target.exists())
            self.assertEqual(restored.resolve(hidden)['status'], 'unverified')
            return restored

        with patch.object(self.authority, 'restore', observe):
            recovered = self.recover()
        self.assertEqual(recovered.revision, self.authority.revision)
        self.assertEqual(recovered.resolve(self.claim)['value'], 'CURRENT')
        self.assertEqual(recovered.resolve(withdrawn)['status'], 'withdrawn')
        self.assertEqual(recovered.resolve(hidden)['status'], 'unverified')
        self.assertEqual(search(recovered)['evidence'], ['new'])
        public = read(recovered)
        self.assertIn('CURRENT', public['context'])
        pages = Pages(recovered)
        self.assertFalse(pages.current(self.old)['verified'])
        self.assertEqual(pages.current(policy_page)['context'], '')
        self.assertIsNone(pages.draft('policy', 'Policy'))
        self.assertEqual(pages.draft('status', 'Status').references, ('new',))
        self.assertCountEqual([row['page'] for row in pages.pending()], ['status', 'policy'])
        for old in ('OLD-RULE', 'OLD-BUILD', 'OLD-DIAGNOSIS', 'OTHER-PROJECT-BODY', 'PRIVATE-GLOBAL-BODY'):
            self.assertNotIn(old, public['context'])
        prefs = recovered.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(prefs, self.scope.client) as restored:
            self.assertEqual(restored.tombstones(), expected)
            self.assertEqual(restored.preferences(context='other'), {})
            self.assertFalse(restored.settings()['learning'])
            self.assertEqual(restored.preferences(context=self.scope.project), {})
            restored.configure(learning=True)
            self.assertEqual(restored.observe('format', 'OLD-RULE', context=self.scope.project,
                             turn_id='retry', project_id=self.scope.project), 'withdrawn')
        self.assertNotIn(b'OTHER-PROJECT-BODY', prefs.read_bytes())
        self.assertNotIn(b'PRIVATE-GLOBAL-BODY', prefs.read_bytes())
        task_path = recovered.directory / 'tasks.sqlite3'
        self.assertFalse(task_path.exists())
        isolated = TaskStore(task_path, self.scope.client, self.scope.project)
        self.assertEqual(isolated.resume()['status'], 'missing')
        self.assertEqual(isolated.authorization('t', 'release')['status'], 'blocked')
        reply = dispatch('checkpoint', self.target, dict(client='codex', project='synthetic', turn_id='replay',
                         sources=['derived'], task_id='t', event_id='replay', expected_revision=0,
                         changes={'progress': 'OLD-DIAGNOSIS'}))
        self.assertEqual(reply, {'status': 'excluded'})
        self.assertFalse(task_path.exists())

    def test_M087_unverified_sources_and_unsettled_usage_survive(self):
        self.authority.backup(self.backup)
        self.pages.invalidate(self.old, 'source_unavailable', sources=['old'])
        with self.authority.connect(write=True) as db:
            db.execute("INSERT INTO usage VALUES(1,'reserved',7,0)")
        recovered = self.recover()
        self.assertEqual(read(recovered)['injected'], [])
        self.assertEqual(Pages(recovered).current(self.old)['context'], '')
        with recovered.connect() as db:
            self.assertEqual(tuple(db.execute('SELECT tokens,settled FROM usage').fetchone()), (7, 0))

    def test_M087_old_or_foreign_revision_cannot_publish(self):
        self.authority.backup(self.backup)
        for expected in (0, 2, True):
            with self.assertRaises(ValueError):
                recover_project(self.authority, self.backup, self.target, expected=expected)
            self.assertFalse(self.target.exists())
        other = Ledger(self.home, Scope('dsh', 'synthetic'), create=True)
        wrong = self.root / 'other.sqlite3'
        other.backup(wrong)
        with self.assertRaisesRegex(ValueError, 'scope mismatch'):
            recover_project(self.authority, wrong, self.target, expected=1)
        with sqlite3.connect(self.backup) as copy:
            copy.execute("UPDATE events SET id='altered' WHERE rev=1")
        copy.close()
        with self.assertRaisesRegex(ValueError, 'divergent backup'):
            self.recover()
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.root.glob('.recovery-*')), [])

    def test_M087_privacy_or_quarantine_change_during_replay_blocks_publication(self):
        self.authority.backup(self.backup)
        original = self.authority.restore

        def late_privacy(*args, **kwargs):
            result = original(*args, **kwargs)
            with PrivacyStore(self.privacy, self.scope.client) as privacy:
                privacy.block('late')
            return result

        def late_hold(*args, **kwargs):
            result = original(*args, **kwargs)
            self.pages.invalidate(self.old, 'late', sources=['old'])
            return result

        for change in (late_privacy, late_hold):
            with patch.object(self.authority, 'restore', change), self.assertRaisesRegex(ValueError, 'changed'):
                self.recover()
            self.assertFalse(self.target.exists())
        self.assertEqual(read(self.recover())['injected'], [])

    def test_M087_reject_missing_privacy_or_existing_paths(self):
        self.authority.backup(self.backup)
        for bad in (self.home, self.home / 'inside'):
            with self.assertRaises((ValueError, FileExistsError)):
                recover_project(self.authority, self.backup, bad, expected=1)
        self.privacy.rename(self.root / 'missing.sqlite3')
        with self.assertRaisesRegex(ValueError, 'privacy'):
            self.recover()
        self.assertFalse(self.target.exists())

    def test_M087_offline_command_uses_one_new_root_and_no_overwrite(self):
        self.authority.backup(self.backup)
        command = [sys.executable, '-B', '-X', 'utf8', '-m', 'memory_guard.recovery', '--home', str(self.home),
                   '--client', self.scope.client, '--project', self.scope.project, '--backup', str(self.backup),
                   '--destination', str(self.target), '--expected', '1']
        for code in (0, 1):
            process = subprocess.run(command, cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                     timeout=20, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.assertEqual(process.returncode, code, process.stderr)
            if not code:
                result = json.loads(process.stdout)
                self.assertEqual((result['status'], result['revision']), ('restored', 1))
                self.assertFalse(result['grants_restored'])
            else:
                self.assertNotIn(self.scope.project.encode(), process.stderr)
                self.assertEqual(process.stdout, b'')
        self.assertEqual(Ledger(self.target, self.scope).revision, 1)


if __name__ == '__main__':
    unittest.main()
