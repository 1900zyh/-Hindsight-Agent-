"""The optional Codex source upgrade never opens an installed user database."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from codex_support import upgrade


class CodexUpgradeTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / 'isolated editor'
        self.root.mkdir()
        self.network = self.enterContext(patch('socket.socket', side_effect=AssertionError('network')))
        self.database = self.enterContext(patch('sqlite3.connect', side_effect=AssertionError('database')))
        self.addCleanup(self.network.assert_not_called)
        self.addCleanup(self.database.assert_not_called)
        self.original = {'prefs.py': b'# previous\n', 'test_prefs.py': b'# previous test\n',
                         'bank.py': b'# unmodified\n', 'unrelated.txt': b'preserve me'}
        for key, raw in self.original.items():
            (self.root / key).write_bytes(raw)

    def fixture(self):
        self.enterContext(patch.object(upgrade, 'UNCHANGED', {'bank.py': upgrade._digest(self.original['bank.py'])}))
        self.enterContext(patch.object(upgrade, 'CHANGES', {
            name: (upgrade._digest(self.original.get(name)), upgrade.CHANGES[name][1])
            for name in ('activity.py', 'prefs.py', 'test_prefs.py')}))

    def records(self):
        return {p.name:p.read_bytes() for p in self.root.iterdir() if p.is_file()}

    def test_payload_integrity_and_unknown_base_refusal(self):
        for name, (_, expected) in upgrade.CHANGES.items():
            data = upgrade._payload(name).read_bytes()
            self.assertEqual(upgrade._digest(data), expected)
            compile(data, name, 'exec')
        for mode in ('check', 'apply', 'restore'):
            with self.assertRaises(upgrade.UpgradeError):
                upgrade.run(mode, self.root)
            self.assertEqual(self.records(), self.original)

    def test_upgrade_restore_and_reapply_preserve_unrelated_files(self):
        self.fixture()
        upgrade.run('check', self.root)
        self.assertEqual(self.records(), self.original)
        for _ in range(2):
            upgrade.run('apply', self.root)
            after = self.records()
            self.assertEqual(after['unrelated.txt'], self.original['unrelated.txt'])
            for name in upgrade.CHANGES:
                self.assertEqual(after[name], upgrade._payload(name).read_bytes())
            upgrade.run('apply', self.root)
            self.assertEqual(self.records(), after)
            upgrade.run('restore', self.root)
            upgrade.run('restore', self.root)
            self.assertEqual(self.records(), self.original)

    def test_damaged_backup_or_local_edits_are_never_overwritten(self):
        self.fixture()
        upgrade.run('apply', self.root)
        for file in ('prefs.py', upgrade.BACKUP + '/prefs.py.bak', 'bank.py'):
            target = self.root / file
            before = target.read_bytes()
            target.write_bytes(b'# custom edits\n')
            expected = self.records()
            for mode in ('check', 'apply', 'restore'):
                with self.assertRaises(upgrade.UpgradeError):
                    upgrade.run(mode, self.root)
                self.assertEqual(self.records(), expected)
            target.write_bytes(before)

    def test_interrupted_update_rolls_back(self):
        self.fixture()
        replace = upgrade._replace

        def interrupt(path, old, new):
            if path.name == 'prefs.py':
                raise PermissionError('fixture interrupted')
            replace(path, old, new)

        with patch.object(upgrade, '_replace', side_effect=interrupt), self.assertRaises(PermissionError):
            upgrade.run('apply', self.root)
        self.assertEqual(self.records(), self.original)
        upgrade.run('apply', self.root)
        self.assertEqual(self.records()['prefs.py'], upgrade._payload('prefs.py').read_bytes())
