"""Offline project selection using a disposable registry and synthetic Git markers."""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_memory import memory


class RoutingTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = temp / 'projects'
        self.root.mkdir()
        self.enterContext(patch.object(memory, 'HOME', temp))
        self.enterContext(patch.object(memory, 'STATE', temp / 'state'))
        self.enterContext(patch.object(memory.subprocess, 'CREATE_NO_WINDOW', 0, create=True))
        self.git = self.enterContext(patch.object(memory.subprocess, 'check_output', side_effect=OSError))
        self.register(self.root)  # Keep ancestor lookups inside the fixture.

    def register(self, *paths):
        with closing(sqlite3.connect(memory.HOME / 'state_1.sqlite')) as db:
            db.execute('CREATE TABLE IF NOT EXISTS project_roots(path TEXT)')
            db.executemany('INSERT INTO project_roots VALUES (?)', [(str(p),) for p in paths])
            db.commit()

    def test_same_name_in_separate_directories_has_separate_bank_and_state(self):
        left, right = (self.root / branch / 'Demo' for branch in ('one', 'two'))
        left.mkdir(parents=True)
        right.mkdir(parents=True)
        self.register(left, right)
        a, b = memory.bank_for(left), memory.bank_for(right)
        self.assertRegex(a, r'^codex-demo-[0-9a-f]{20}$')
        self.assertNotEqual(a, b)
        ids = {'session_id': 'session', 'turn_id': 'turn'}
        self.assertNotEqual(memory.turn_file(ids, a), memory.turn_file(ids, b))
        if os.name == 'nt':
            self.assertEqual(memory.bank_for(left.with_name('DEMO')), a)
            self.assertEqual(memory.bank_for('\\\\?\\' + str(left)), a)
        self.git.assert_not_called()

    def test_closest_project_or_repository_wins(self):
        repo = self.root / 'repository'
        sub = repo / 'registered'
        (repo / '.git').mkdir(parents=True)
        (sub / 'src').mkdir(parents=True)
        self.assertEqual(memory.bank_for(sub), memory.bank_for(repo))
        self.assertNotEqual(memory.bank_for(repo), memory.bank_for(self.root))
        self.register(sub)
        self.assertEqual(memory.bank_for(sub / 'src'), memory.bank_for(sub))
        self.assertNotEqual(memory.bank_for(sub), memory.bank_for(repo))
        self.git.assert_not_called()

    def test_linked_worktree_uses_common_root_only_when_verified(self):
        repo, work = self.root / 'main', self.root / 'linked'
        (repo / '.git' / 'worktrees').mkdir(parents=True)
        (work / 'src').mkdir(parents=True)
        (work / '.git').touch()
        main = memory.bank_for(repo)
        self.assertNotEqual(memory.bank_for(work / 'src'), main)  # Git unavailable
        self.git.side_effect = None
        self.git.return_value = str(repo / '.git') + '\n'
        self.assertEqual(memory.bank_for(work / 'src'), main)
        self.assertIn('--git-common-dir', self.git.call_args.args[0])

    def test_incomplete_identity_does_not_select_a_turn(self):
        for cwd in ('relative', self.root / 'missing'):
            with self.assertRaises(ValueError):
                memory.bank_for(cwd)
        bank = memory.bank_for(self.root)
        for ids in ({}, {'session_id': 'session'}, {'turn_id': 'turn'}):
            with self.assertRaises(ValueError):
                memory.turn_file(ids, bank)

    def test_registry_version_takes_precedence_over_modified_time(self):
        nested = self.root / 'nested'
        nested.mkdir()
        with closing(sqlite3.connect(memory.HOME / 'state_10.sqlite')) as db:
            db.execute('CREATE TABLE project_roots(path TEXT)')
            db.executemany('INSERT INTO project_roots VALUES (?)', [(str(self.root),), (str(nested),)])
            db.commit()
        old = memory.HOME / 'state_1.sqlite'
        recent = old.stat().st_mtime + 3600
        os.utime(old, (recent, recent))
        self.assertEqual(memory.project_root(nested), memory.canonical(nested))

    def test_unavailable_registry_does_not_select_a_stale_parent(self):
        nested = self.root / 'nested'
        nested.mkdir()
        (memory.HOME / 'state_2.sqlite').write_bytes(b'invalid test database')
        with self.assertRaises((ValueError, sqlite3.Error)):
            memory.project_root(nested)

    def test_invalid_turn_identifiers_are_rejected(self):
        for value in ('   ', 2, True, ['t']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                memory.turn_file(dict(turn_id=value, session_id='s'), 'fixture')

if __name__ == '__main__':
    unittest.main()
