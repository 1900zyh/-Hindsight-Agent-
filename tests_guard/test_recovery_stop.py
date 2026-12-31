"""Exercise the publication boundary of an offline synthetic restore."""
import asyncio
from pathlib import Path
import subprocess
import sys
from threading import Event
import unittest
from unittest.mock import patch

from memory_guard import recovery
from tests_guard import test_trial


class StopDuringRecovery(unittest.IsolatedAsyncioTestCase):
    setUp = test_trial.TrialTests.setUp
    controller = test_trial.TrialTests.controller
    _export = test_trial.TrialTests._export
    plan = test_trial.TrialTests.plan
    begin = test_trial.TrialTests.begin

    async def asyncSetUp(self):
        await self.begin(through='read')
        self.trial.stop()
        self.target = self.root / 'staged'

    def assert_unpublished(self):
        self.assertFalse(self.target.exists())
        self.assertFalse(list(self.root.glob('.recovery-*')))
        self.assertTrue((self.archive / 'ledger.sqlite3').is_file())
        self.assertEqual(self.trial.status['phase'], 'stopped')

    async def test_M087_stop_after_archive_check_prevents_replay(self):
        peer = self.controller()
        verify = self.trial._verify_backup

        def interrupted():
            path = verify()
            peer.stop('revived')
            return path

        with patch.object(self.trial, '_verify_backup', interrupted), patch.object(self.db, 'restore') as restore:
            with self.assertRaisesRegex(PermissionError, 'safety stop'):
                self.trial.recover(self.target)
            restore.assert_not_called()
        self.assert_unpublished()

    async def test_M087_other_process_stops_after_final_copy_check(self):
        check_copy = recovery._check_copy
        code = '''
import sys
from memory_guard import Ledger, Scope
from memory_guard.trial import SingleBankTrial
db = Ledger(sys.argv[1], Scope('codex', 'synthetic'))
trial = SingleBankTrial(db, bank_id='copy', config=sys.argv[2], baseline=None, authorization=None)
trial.stop('leak')
'''

        def interrupted(*args):
            check_copy(*args)
            subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code, str(self.root / 'active'),
                            str(self.config)], cwd=Path(__file__).resolve().parents[1], check=True, timeout=15)

        with patch.object(recovery, '_check_copy', interrupted), self.assertRaisesRegex(PermissionError, 'safety stop'):
            await asyncio.to_thread(self.trial.recover, self.target)
        self.assert_unpublished()
        self.assertEqual(self.controller().status['reason'], 'leak')
        with self.assertRaisesRegex(PermissionError, 'safety stop'):
            recovery.recover_project(self.db, self.archive / 'ledger.sqlite3', self.target,
                                     expected=self.db.revision)
        self.assert_unpublished()

    async def test_M087_same_controller_allows_stop_during_copy(self):
        waiting, released = Event(), Event()
        restore = self.db.restore

        def pause(*args, **kwargs):
            result = restore(*args, **kwargs)
            waiting.set()
            self.assertTrue(released.wait(10))
            return result

        with patch.object(self.db, 'restore', pause):
            replay = asyncio.create_task(asyncio.to_thread(self.trial.recover, self.target))
            try:
                self.assertTrue(await asyncio.to_thread(waiting.wait, 5))
                await asyncio.wait_for(asyncio.to_thread(self.trial.stop, 'cross_bank'), 3)
            finally:
                released.set()
            with self.assertRaisesRegex(PermissionError, 'safety stop'):
                await replay
        self.assert_unpublished()

    async def test_M087_revocation_during_restore_prevents_rename(self):
        restore = self.db.restore

        def revoke(*args, **kwargs):
            copy = restore(*args, **kwargs)
            self.grant = None
            return copy

        with patch.object(self.db, 'restore', revoke), self.assertRaisesRegex(PermissionError, 'authorization'):
            self.trial.recover(self.target)
        self.assert_unpublished()

    async def test_M087_direct_restore_checks_the_marker_at_publication(self):
        check_copy = recovery._check_copy

        def interrupted(*args):
            check_copy(*args)
            (self.db.directory / 'trial-safety-stop').touch()

        with patch.object(recovery, '_check_copy', interrupted), self.assertRaisesRegex(PermissionError, 'safety stop'):
            recovery.recover_project(self.db, self.archive / 'ledger.sqlite3', self.target, expected=self.db.revision)
        self.assert_unpublished()
