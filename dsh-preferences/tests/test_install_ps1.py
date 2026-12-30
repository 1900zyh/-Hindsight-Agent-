"""Run the Windows installer in a disposable checkout with strictly offline requirements."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SHELL = shutil.which('powershell.exe') if os.name == 'nt' else None
SETUP = """
import importlib.util, json, pathlib, sys
modules = [name for name in ('fixture_core', 'fixture_history', 'fixture_semantic')
           if importlib.util.find_spec(name)]
record = dict(argv=sys.argv[1:], python=sys.executable, isolated=bool(sys.flags.isolated),
              modules=modules, cwd=str(pathlib.Path.cwd()))
pathlib.Path(__file__).with_suffix('.json').write_text(json.dumps(record), encoding='utf8')
sys.exit(5 if '--api-port' in sys.argv and '999' in sys.argv else 0)
"""


def requirement(folder, filename, name):
    """Build a minimal local wheel without a compiler, pip download, or build backend."""
    stem = name + '-1.0'
    with ZipFile(folder / (stem + '-py3-none-any.whl'), 'w') as wheel:
        wheel.writestr(name + '.py', '')
        wheel.writestr(stem + '.dist-info/METADATA', f'Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n')
        wheel.writestr(stem + '.dist-info/WHEEL', 'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n')
        wheel.writestr(stem + '.dist-info/RECORD', '')
    (folder / filename).write_text('--no-index\n--find-links .\n' + name + '==1.0\n', encoding='utf8')


@unittest.skipUnless(SHELL and sys.version_info >= (3, 11), 'Windows PowerShell and Python 3.11+ required')
class WindowsInstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.repo, self.home = base / '模拟项目 & test', base / 'profile'
        self.repo.mkdir()
        self.home.mkdir()
        self.script = self.repo / 'install.ps1'
        self.record = self.repo / 'setup_dsh.json'
        self.venv = self.repo / '.venv'
        shutil.copyfile(ROOT / 'install.ps1', self.script)
        (self.repo / 'setup_dsh.py').write_text(SETUP, encoding='utf8')
        requirement(self.repo, 'requirements.txt', 'fixture_core')
        requirement(self.repo, 'requirements-history.txt', 'fixture_history')
        requirement(self.repo, 'requirements-semantic.txt', 'fixture_semantic')
        self.env = {key: os.environ[key] for key in ('OS', 'SystemRoot', 'WINDIR', 'SystemDrive', 'PATHEXT',
                                                    'COMSPEC', 'PROCESSOR_ARCHITECTURE') if key in os.environ}
        for key in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'PROGRAMDATA', 'TMP', 'TEMP', 'TMPDIR'):
            self.env[key] = str(self.home)
        self.env['PATH'] = os.pathsep.join([str(Path(sys.executable).parent),
                                          str(Path(os.environ['SystemRoot']) / 'System32')])
        self.env['PIP_CONFIG_FILE'] = os.devnull

    def invoke(self, *args, ok=True, auto=False):
        command = [SHELL, '-NonInteractive', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(self.script)]
        if not auto:
            command.extend(['-Python', sys.executable])
        result = subprocess.run([*command, *args], env=self.env, cwd=self.home, timeout=90,
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        output = (result.stdout + result.stderr).decode('utf8', errors='replace')
        self.assertEqual(result.returncode == 0, ok, output)
        return output

    def test_isolated_install_and_reuse_optional_dependencies_and_exit_code(self):
        config = self.home / "配置 'isolated' & test.json"
        config.write_text('{}', encoding='utf8')
        args = ['-Config', str(config), '-ApiPort', '12345', '-NoShortcut', '-DryRun']
        self.invoke(*args, auto=True)
        first = json.loads(self.record.read_bytes())
        self.assertEqual(first['argv'], ['install', '--config', str(config), '--api-port', '12345',
                                         '--no-shortcut', '--dry-run'])
        self.assertEqual(first['modules'], ['fixture_core'])
        self.assertTrue(first['isolated'])
        self.assertEqual(Path(first['python']), self.venv / 'Scripts' / 'python.exe')
        self.assertEqual(Path(first['cwd']), self.home)
        cfg = self.venv / 'pyvenv.cfg'
        previous = cfg.stat().st_mtime_ns
        config.write_text('{"modelDir":"fixture"}', encoding='utf8')
        output = self.invoke('-Config', str(config), '-History', '-DshHome', str(self.home))
        again = json.loads(self.record.read_bytes())
        self.assertEqual(again['argv'], ['install', '--config', str(config), '--dsh-home', str(self.home)])
        self.assertEqual(again['modules'], ['fixture_core', 'fixture_history', 'fixture_semantic'])
        self.assertIn(' check --config ', output)
        self.assertEqual(cfg.stat().st_mtime_ns, previous)
        self.invoke('-ApiPort', '999', '-Semantic', '-ModelDir', 'demo', ok=False)
        self.assertIn('--model-dir', json.loads(self.record.read_bytes())['argv'])
        self.record.unlink()
        (self.repo / 'requirements.txt').write_text('--no-index\nmissing-local-fixture==1\n', encoding='utf8')
        self.invoke(ok=False)
        self.assertFalse(self.record.exists())

    def test_existing_non_environment_is_preserved(self):
        self.venv.mkdir()
        original = self.venv / 'keep.txt'
        original.write_bytes(b'untouched')
        self.invoke(ok=False)
        self.assertEqual(original.read_bytes(), b'untouched')
        self.assertEqual(list(self.venv.iterdir()), [original])
        self.assertFalse(self.record.exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
