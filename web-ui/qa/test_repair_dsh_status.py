"""Offline checks with disposable v3-like sources and configuration."""

from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import repair_dsh_status as fix


# Use small fixtures so the updater can be tested without the desktop app.
PARSER = b'''import re
from pathlib import Path
from yaml.nodes import ScalarNode
class RegistrationError(Exception): pass

def get_entry(node):
    fields = {'insert': None}
    for entry in [{'name': node, 'id': 'fixture'}]:
        if entry:
            name = entry['name']
            if (set(fields) != {"insert"} or set(entry) != {"id", "name"}
                    or not isinstance(name, ScalarNode) or name.tag != "tag:yaml.org,2002:str"
                    or name.start_mark.line != name.end_mark.line or not Path(name.value).is_absolute()):
                raise RegistrationError('fixture')
    return Path(name.value)
'''
WORKER = b'''class OperationError(Exception): pass

def resolve(registration, profile):
    plugin = registration.get_entry(profile)
    return plugin
'''


class DshStatusTests(unittest.TestCase):
    def setUp(self):
        self.web = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / 'test ui'
        self.root = self.web / fix.STANDALONE
        self.folder = self.root / 'local-preferences'
        self.folder.mkdir(parents=True)
        host = self.root / fix.SERVER
        host.parent.mkdir(parents=True)
        host.write_bytes(b'test host')
        self.enterContext(patch.object(fix, 'HOST_SHA', fix.sha(host.read_bytes())))
        self.enterContext(patch.object(fix, 'API_SHA', fix.sha(b'test api')))
        self.config = self.folder / 'private-config.json'
        self.manifest = self.folder / 'install.json'
        self.reg = self.folder / 'registration.py'
        self.worker = self.folder / 'worker.py'
        self.config.write_bytes(b'{"dsh": {}, "codex": {}}')
        (self.folder / 'local-api.cjs').write_bytes(b'test api')
        self.reg.write_bytes(PARSER)
        self.worker.write_bytes(WORKER)
        versions = {}
        for path in (self.reg, self.worker):
            src = path.read_bytes()
            old, new = fix.EDITS[path.name]
            self.assertEqual(src.count(old), 1)
            versions[path.name] = fix.sha(src), fix.sha(src.replace(old, new))
        self.enterContext(patch.object(fix, 'VERSIONS', versions))
        self.manifest.write_bytes(fix.inventory(self.hashes()))

    def hashes(self):
        return {p.name: fix.sha(p.read_bytes()) for p in self.folder.iterdir() if p != self.manifest}

    def snapshot(self):
        return {p: p.read_bytes() for p in self.web.rglob('*') if p.is_file()}

    def update(self, action='apply'):
        return fix.run(action, web_root=self.web)

    def test_cli_missing_installation_does_not_create_or_print_local_paths(self):
        missing = self.web / 'absent'
        args = ['repair_dsh_status.py', 'apply', '--web-root', str(missing)]
        with patch.object(sys, 'argv', args), redirect_stderr(StringIO()) as errors:
            with self.assertRaises(SystemExit) as stop:
                fix.main()
        self.assertEqual(stop.exception.code, 1)
        self.assertIn('v3', errors.getvalue())
        self.assertNotIn(str(missing), errors.getvalue())
        self.assertFalse(missing.exists())

    def test_web_check_apply_repeat_and_exact_restore(self):
        before = self.snapshot()
        self.assertEqual(self.update('check'), 3)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.update(), 3)
        self.assertEqual(json.loads(self.manifest.read_bytes())['files'], self.hashes())
        self.assertEqual(self.config.read_bytes(), before[self.config])
        updated = self.snapshot()
        self.assertEqual(self.update('check'), 0)
        self.assertEqual(self.update(), 0)
        self.assertEqual(updated, self.snapshot())
        self.assertEqual(self.update('restore'), 3)
        self.assertEqual(self.update('restore'), 0)
        self.assertEqual(before, self.snapshot())

    def test_source_update_without_installed_dashboard(self):
        src = self.web / 'extension'
        (src / 'dashboard').mkdir(parents=True)
        (src / 'registration.py').write_bytes(PARSER)
        (src / 'dashboard/worker.py').write_bytes(WORKER)
        before = self.snapshot()
        for action, expected in [('check', 2), ('apply', 2), ('apply', 0), ('restore', 2)]:
            self.assertEqual(fix.run(action, source_root=src), expected)
        self.assertEqual(before, self.snapshot())

    def test_wrapped_yaml_and_safe_error(self):
        import yaml
        from types import ModuleType
        self.update()
        reg, worker = ModuleType('registration'), ModuleType('worker')
        exec(self.reg.read_bytes(), vars(reg))
        exec(self.worker.read_bytes(), vars(worker))
        path = self.web / 'plugin.mjs'
        quoted = json.dumps(path.as_posix())
        for newline in ('\n', '\r\n'):
            value = quoted.replace('plugin', 'pl\\' + newline + '    ugin')
            node = yaml.compose(value, Loader=yaml.SafeLoader)
            self.assertEqual(worker.resolve(reg, node), path)
        for value in ['"relative/path"', quoted.replace('plugin', r'pl\nugin'),
                      quoted.replace('plugin', r'pl\0ugin'), '|\n  ' + path.as_posix()]:
            node = yaml.compose(value, Loader=yaml.SafeLoader)
            with self.assertRaisesRegex(worker.OperationError, '^unavailable$'):
                worker.resolve(reg, node)

    def test_unrecognized_inputs_and_active_connector_lock_do_not_write(self):
        for path in (self.worker, self.reg, self.manifest, self.config, self.root / fix.SERVER,
                     self.folder / 'local-api.cjs', self.root / fix.LOCK):
            with self.subTest(file=path.name):
                original = path.read_bytes() if path.exists() else None
                path.write_bytes(b'unknown')
                before = self.snapshot()
                with self.assertRaises(fix.RepairError):
                    self.update()
                self.assertEqual(before, self.snapshot())
                if original is None:
                    path.unlink()
                else:
                    path.write_bytes(original)

    def test_wrong_output_hash_aborts_before_publication(self):
        before = self.snapshot()
        broken = (fix.VERSIONS['worker.py'][0], '0' * 64)
        with patch.dict(fix.VERSIONS, {'worker.py': broken}), self.assertRaises(fix.RepairError):
            self.update()
        self.assertEqual(before, self.snapshot())

    def test_manifest_write_failure_rolls_back_scripts_and_releases_lock(self):
        before = self.snapshot()
        replace = fix.replace

        def fail_manifest(path, old, new):
            if path == self.manifest:
                raise OSError('write failed')
            replace(path, old, new)

        with patch.object(fix, 'replace', fail_manifest), self.assertRaises(OSError):
            self.update()
        self.assertEqual(before, self.snapshot())


if __name__ == '__main__':
    unittest.main()
