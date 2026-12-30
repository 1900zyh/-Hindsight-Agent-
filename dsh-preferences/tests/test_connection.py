"""Exercise only an isolated, synthetic Next.js listener. No server or API starts."""

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from dashboard import connect


ORIGINAL = b'async function listener(req,res,require,requestHandler){\n' + connect.ANCHOR + b'\n}\n'
UPDATED = ORIGINAL.replace(connect.ANCHOR, connect.MOUNT + connect.ANCHOR)


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.web = self.root / 'fixture UI'
        self.standalone = self.web / connect.STANDALONE
        self.private = self.standalone / connect.PRIVATE
        self.backup = self.standalone / connect.BACKUP
        self.host = self.standalone / connect.SERVER
        self.host.parent.mkdir(parents=True)
        self.host.write_bytes(ORIGINAL)
        self.codex, self.profile = self.root / '模块 & codex', self.root / 'sample profile'
        self.codex.mkdir()
        self.profile.mkdir()
        self.python = Path(sys.executable).resolve()
        self.both = ['--codex-dir', str(self.codex), '--codex-python', str(self.python),
                     '--dsh-profile', str(self.profile), '--dsh-python', str(self.python)]
        for name in ('public', '.next/static'):
            path = self.standalone / name / 'unchanged.txt'
            path.parent.mkdir(parents=True)
            path.write_bytes(b'other asset')
        self.enterContext(patch.object(connect, 'ORIGINAL_HASH', connect.digest(ORIGINAL)))
        self.enterContext(patch.object(connect, 'PATCHED_HASH', connect.digest(UPDATED)))

    def cli(self, action, extra=None, *, ok=True, root=None):
        args = ['connect.py', action, '--web-root', str(root or self.web)]
        args += ([] if action == 'restore' else self.both) if extra is None else extra
        with patch.object(sys, 'argv', args), redirect_stdout(StringIO()) as out:
            if ok:
                connect.main()
                msg = out.getvalue()
            else:
                with self.assertRaises(SystemExit) as exc:
                    connect.main()
                msg = str(exc.exception)
            self.assertNotIn(str(self.root), msg)
            self.assertNotIn('private fixture', msg)
            return msg

    def snapshot(self):
        return {p: None if p.is_dir() else p.read_bytes() for p in self.root.rglob('*')}

    def assert_unchanged(self, actions=('check', 'apply', 'restore')):
        before = self.snapshot()
        for action in actions:
            self.cli(action, ok=False)
            self.assertEqual(self.snapshot(), before)

    def test_cli_install_check_repeat_restore_preserve_original(self):
        baseline = self.snapshot()
        self.assertIn('7 个文件', self.cli('check'))
        self.cli('restore')
        self.assertEqual(baseline, self.snapshot())
        self.cli('apply')
        self.assertEqual(self.host.read_bytes(), UPDATED)
        self.assertEqual(self.backup.read_bytes(), ORIGINAL)
        self.assertEqual(self.host.stat().st_nlink, 1)
        self.assertEqual(self.private.parent, self.standalone)
        config = json.loads((self.private / 'private-config.json').read_bytes())
        self.assertEqual(config, {key: {'python': str(self.python), 'script': str(self.private / 'worker.py'),
                                       'moduleDir': str(folder)}
                                  for key, folder in [('codex', self.codex), ('dsh', self.profile)]})
        for name, path in connect.SOURCES.items():
            self.assertEqual((self.private / name).read_bytes(), path.read_bytes())
        self.assertEqual(self.host.read_bytes().count(connect.ANCHOR), 1)
        self.assertNotIn(str(self.root).encode(), self.host.read_bytes())
        self.assertEqual((self.host.parent / '../../../../../local-preferences/local-api.cjs').resolve(),
                         self.private / 'local-api.cjs')
        installed = self.snapshot()
        self.assertIn('0 个文件', self.cli('check'))
        self.assertIn('0 个文件', self.cli('apply'))
        self.assertEqual(self.snapshot(), installed)
        self.cli('restore')
        self.cli('restore')
        self.assertEqual(self.snapshot(), {**baseline, self.backup: ORIGINAL})
        self.cli('apply')
        self.assertEqual(self.snapshot(), installed)

    def test_reconfiguration_is_explicit_and_isolated(self):
        for args, owners in [(self.both[:4], {'codex'}), (self.both, {'codex','dsh'}),
                             (self.both[4:], {'dsh'})]:
            self.cli('apply', args)
            self.assertEqual(set(json.loads((self.private / 'private-config.json').read_bytes())), owners)
            self.assertEqual(self.host.read_bytes(), UPDATED)
            self.assertEqual(self.backup.read_bytes(), ORIGINAL)
        other = self.root / 'second UI'
        (other / connect.STANDALONE / connect.SERVER).parent.mkdir(parents=True)
        (other / connect.STANDALONE / connect.SERVER).write_bytes(ORIGINAL)
        self.cli('apply', root=other)
        self.cli('restore', root=other)
        self.assertIn('0 个文件', self.cli('check', self.both[4:]))

    def test_invalid_paths_or_incomplete_profile_fail_before_writes(self):
        baseline = self.snapshot()
        for args in [[], self.both[:2], self.both[-2:], ['--codex-dir',str(self.profile),*self.both[2:]],
                     ['--codex-dir',str(self.host),*self.both[2:4]],
                     [*self.both[:3], str(self.host)], [*self.both[:3], str(self.root/'missing')]]:
            self.cli('apply', args, ok=False)
            self.assertEqual(baseline, self.snapshot())
        for name in ('public', '.next/static'):
            root = self.root / name
            path = root / connect.STANDALONE / connect.SERVER
            path.parent.mkdir(parents=True)
            path.write_bytes(ORIGINAL)
            before = self.snapshot()
            self.cli('apply', ok=False, root=root)
            self.assertEqual(before, self.snapshot())

    def test_unknown_build_missing_marker_and_altered_output_rejected(self):
        for data in (b'unsupported private fixture', ORIGINAL + connect.ANCHOR, ORIGINAL.replace(connect.ANCHOR, b'')):
            self.host.write_bytes(data)
            self.assert_unchanged()
            with patch.object(connect, 'ORIGINAL_HASH', connect.digest(data)):
                self.assert_unchanged()
        self.host.write_bytes(ORIGINAL)
        with patch.object(connect, 'PATCHED_HASH', '0' * 64):
            self.assert_unchanged()

    def test_foreign_directory_local_changes_and_missing_backup_preserved(self):
        self.private.mkdir()
        unowned = self.private / 'another-owner'
        unowned.write_bytes(b'private fixture')
        self.assert_unchanged()
        unowned.unlink()
        self.private.rmdir()
        self.cli('apply')
        for path in (self.backup, self.host, *self.private.iterdir()):
            data = path.read_bytes()
            path.write_bytes(b'private fixture')
            self.assert_unchanged()
            path.write_bytes(data)
        self.backup.unlink()
        self.assert_unchanged()

    def test_hardlinks_on_host_and_managed_files_are_rejected(self):
        alias = self.root / 'linked'
        try:
            os.link(self.host, alias)
        except OSError:
            self.skipTest('Hard links are unavailable on this filesystem')
        self.assert_unchanged()
        alias.unlink()
        self.cli('apply')
        os.link(self.private / 'private-config.json', alias)
        self.assert_unchanged()

    def test_lock_and_failed_publication_revert_before_reporting(self):
        lock = self.standalone / connect.LOCK
        lock.write_bytes(b'active')
        self.assert_unchanged(('apply','restore'))
        lock.unlink()
        real = connect._change
        for action, failing in [('apply', self.host), ('restore', self.private / 'worker.py')]:
            def fail(path, old, new):
                if path == failing:
                    raise OSError('private fixture')
                return real(path, old, new)
            before = self.snapshot()
            with patch.object(connect, '_change', side_effect=fail):
                self.cli(action, ok=False)
            self.assertEqual(before, self.snapshot())
            self.cli(action)

    @unittest.skipUnless(shutil.which('node'), 'Node.js required for listener test')
    def test_exact_routes_and_safe_response_without_starting_server(self):
        self.cli('apply')
        checks = b"""
const assert = require('node:assert/strict');
(async () => {
  let called = 0, forwarded = 0;
  const next = () => forwarded++;
  const load = (name) => {
    called++;
    assert.equal(name, '../../../../../local-preferences/local-api.cjs');
    return {handle: async (req,res) => {res.end('handled'); return true;}};
  };
  for (const url of ['/', '/api/banks', '/api/local-preferences/dsh-other', '/api/local-preferences/']) {
    await listener({url}, {}, load, next);
  }
  assert.equal(called, 0);
  assert.equal(forwarded, 4);
  for (const owner of ['codex','dsh']) {
    const req = {url: '/api/local-preferences/' + owner};
    const res = {writeHead(code,headers) {this.code = code; this.headers = headers;},
                 end(data) {this.body = data;}};
    await listener(req,res,load,next);
    assert.equal(res.body, 'handled');
    await listener(req,res,() => {throw new Error('private fixture')},next);
    assert.equal(res.code, 503);
    assert.equal(res.headers['Cache-Control'], 'no-store');
    assert.deepEqual(JSON.parse(res.body), {ok:false,error:'unavailable'});
  }
  assert.equal(forwarded, 4);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        out = subprocess.run([shutil.which('node'), '-'], input=self.host.read_bytes() + checks,
                             capture_output=True, timeout=10)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == '__main__':
    unittest.main()
