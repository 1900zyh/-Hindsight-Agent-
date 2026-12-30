"""Real Windows shell-link round trips, limited to a disposable fake profile."""

import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    'windows_shortcut', Path(__file__).resolve().parents[1] / 'windows_shortcut.py')
links = importlib.util.module_from_spec(spec)
spec.loader.exec_module(links)


class UnsupportedPlatformTests(unittest.TestCase):
    def test_no_windows_tools_or_profile_access(self):
        with patch.object(links, '_WINDOWS', False), patch.object(links, '_link_path') as path, \
                patch.object(links.subprocess, 'run') as run:
            self.assertFalse(links.install(Path('plugin.mjs'), Path('python.exe')))
            self.assertFalse(links.valid(Path('plugin.mjs'), Path('python.exe')))
            self.assertFalse(links.remove(Path('plugin.mjs')))
            path.assert_not_called()
            run.assert_not_called()


@unittest.skipUnless(os.name == 'nt', 'Windows shell links require Windows')
class ShortcutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        appdata = self.root / '模拟用户'
        profile = patch.dict(os.environ, {'APPDATA': str(appdata)})
        profile.start()
        self.addCleanup(profile.stop)
        self.file = appdata / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'DSH 个人偏好.lnk'
        self.assertEqual(links._link_path(), self.file)
        self.first, self.second, self.foreign = [self.release(parent, tag) for parent, tag in (
            ("目录 'quoted' & $name [test]", 'v1'), ("目录 'quoted' & $name [test]", 'v2'), ('other', 'v1'))]
        self.python = self.root / '模拟 Python' / 'python.exe'
        self.pythonw = self.python.with_name('pythonw.exe')
        self.python.parent.mkdir()
        self.python.touch()
        self.pythonw.touch()

    def release(self, parent, tag):
        plugin = self.root / parent / 'releases' / tag / 'plugin.mjs'
        manager = plugin.parent / 'dsh_prefs' / 'manager.py'
        manager.parent.mkdir(parents=True)
        manager.touch()
        plugin.touch()
        return plugin

    def test_install_upgrade_and_remove(self):
        self.assertFalse(links.valid(self.first, self.python))
        self.assertFalse(links.remove(self.first))
        self.assertFalse(self.file.parent.exists())
        with patch.object(links.subprocess, 'run', wraps=subprocess.run) as run:
            self.assertTrue(links.install(self.first, self.python))
            command = run.call_args.args[0]
            self.assertIn('-NoProfile', command)
            self.assertEqual(command[command.index('-WindowStyle') + 1], 'Hidden')
            self.assertNotIn(str(self.root), ' '.join(command))
            self.assertEqual(run.call_args.kwargs['creationflags'], subprocess.CREATE_NO_WINDOW)
        info = links._link(self.file)
        manager = self.first.parent / 'dsh_prefs' / 'manager.py'
        self.assertEqual(Path(info['target']), self.pythonw)
        self.assertEqual(info['arguments'], f'-I -B -X utf8 "{manager}"')
        self.assertEqual(Path(info['working']), self.first.parent)
        self.assertTrue(links.valid(self.first, self.python))
        original = self.file.read_bytes()
        self.assertFalse(links.install(self.first, self.python))
        self.assertEqual(self.file.read_bytes(), original)
        self.assertTrue(links.install(self.second, self.python))
        self.assertFalse(links.valid(self.first, self.python))
        self.assertTrue(links.valid(self.second, self.python))
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
        self.second.unlink()
        self.pythonw.unlink()
        self.assertFalse(links.valid(self.second, self.python))
        self.assertTrue(links.remove(self.first))  # Same releases root, even after file loss.
        self.assertFalse(self.file.exists())
        self.assertFalse(links.remove(self.first))

    def test_foreign_root_or_unrelated_link_is_kept(self):
        self.assertTrue(links.install(self.foreign, self.python))
        original = self.file.read_bytes()
        with self.assertRaises(links.ShortcutError):
            links.install(self.first, self.python)
        self.assertFalse(links.remove(self.first))
        self.assertEqual(self.file.read_bytes(), original)
        info = links._properties(self.first.parent, self.pythonw)
        for change in ({'description': '另一个应用'}, {'arguments': '-I -B -V'}, {'target': str(self.python)}):
            with self.subTest(field=next(iter(change))):
                links._link(self.file, {**info, **change})
                original = self.file.read_bytes()
                self.assertFalse(links.valid(self.first, self.python))
                with self.assertRaises(links.ShortcutError):
                    links.install(self.first, self.python)
                self.assertFalse(links.remove(self.first))
                self.assertEqual(self.file.read_bytes(), original)

    def test_invalid_link_and_directory_are_preserved(self):
        self.file.mkdir(parents=True)
        with self.assertRaises(links.ShortcutError):
            links.install(self.first, self.python)
        self.assertFalse(links.remove(self.first))
        self.file.rmdir()
        self.file.write_bytes(b'not a shortcut')
        with self.assertRaises(links.ShortcutError):
            links.install(self.first, self.python)
        self.assertFalse(links.remove(self.first))
        self.assertEqual(self.file.read_bytes(), b'not a shortcut')

    def test_missing_files_and_invalid_inputs_do_not_create_links(self):
        for plugin, python in ((Path('plugin.mjs'), self.python), (self.first, Path('python.exe')),
                               (self.first, self.pythonw), (self.root / 'plugin.mjs', self.python)):
            with self.assertRaises(links.ShortcutError):
                links.install(plugin, python)
        for path in (self.first.parent / 'dsh_prefs' / 'manager.py', self.first, self.pythonw):
            path.unlink()
            with self.assertRaises(links.ShortcutError):
                links.install(self.first, self.python)
            path.touch()
        self.assertFalse(self.file.parent.exists())

    def test_failed_or_interrupted_upgrade_keeps_live_link(self):
        self.assertTrue(links.install(self.first, self.python))
        original = self.file.read_bytes()
        with patch.object(Path, 'replace', side_effect=PermissionError('denied')):
            with self.assertRaises(links.ShortcutError):
                links.install(self.second, self.python)
        self.assertEqual(self.file.read_bytes(), original)
        read_or_stage = links._link

        def concurrent_change(path, save=None):
            info = read_or_stage(path, save)
            if save is not None:
                self.file.write_bytes(b'changed by someone else')
            return info

        with patch.object(links, '_link', side_effect=concurrent_change):
            with self.assertRaises(links.ShortcutError):
                links.install(self.second, self.python)
        self.assertEqual(self.file.read_bytes(), b'changed by someone else')
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])


if __name__ == '__main__':
    unittest.main(verbosity=2)
