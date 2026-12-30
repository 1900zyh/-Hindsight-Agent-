"""Model sharing checks using tiny, pinned fixture files in an isolated home."""

from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import setup_dsh as cli


PAIR = {'tokenizer.json': b'{}', 'model_quantized.onnx': b'synthetic weights'}


class SharedModelTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo = root / 'checkout'
        self.home = root / '临时目录 #1'
        self.releases = self.home / 'releases'
        self.pool = self.home / 'models' / 'bge-small-zh-v1.5'
        self.external = root / 'model source'
        self.options = cli.Options(root / 'desktop', 18321, self.external, False)
        for path in (self.repo, self.external):
            path.mkdir()
        for filename, data in PAIR.items():
            (self.external / filename).write_bytes(data)
        for filename in ('plugin.mjs', 'dsh_prefs/hook.py'):
            path = self.repo / filename
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b'')
        self.enterContext(patch.object(cli, 'ROOT', self.repo))
        self.enterContext(patch.object(cli, 'RELEASES', self.releases))
        self.enterContext(patch.object(cli, 'FILES', ('plugin.mjs', 'dsh_prefs/hook.py')))
        self.enterContext(patch.object(cli.settings, 'RUNTIME', root / 'unused.json'))
        self.enterContext(patch.object(cli.semantic, '_MODEL', self.external))
        self.enterContext(patch.object(cli.semantic, '_FILES',
                                      {k: (len(v), cli.sha(v)) for k, v in PAIR.items()}))
        self.rank = self.enterContext(patch.object(cli.semantic, '_rank'))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))

    def release(self, **changes):
        options = replace(self.options, **changes)
        return cli.publish(options, cli.source_files(options))

    def verify_links(self, plugin):
        self.assertEqual(cli.select_release(plugin), Path(sys.executable).absolute())
        config = json.loads((plugin.parent / 'runtime.json').read_bytes())
        self.assertIs(config['semanticEnabled'], True)
        for name, data in PAIR.items():
            local = plugin.parent / 'dsh_prefs' / 'model' / name
            self.assertTrue(local.samefile(self.pool / name))
            self.assertFalse(local.is_symlink())
            self.assertEqual(local.read_bytes(), data)

    def test_import_once_and_share_across_distinct_and_repeated_releases(self):
        first = self.release()
        self.verify_links(first)
        self.assertEqual(self.release(), first)
        second = self.release(port=18412)
        self.assertNotEqual(first, second)
        self.verify_links(second)
        self.verify_links(first)
        for name in PAIR:
            self.assertFalse((self.pool / name).samefile(self.external / name))
            self.assertEqual((self.pool / name).stat().st_nlink, 3)
        (self.external / 'tokenizer.json').write_bytes(b'changed after install')
        self.verify_links(first)
        self.verify_links(second)

    def test_existing_standard_directory_is_reused_without_overwriting(self):
        self.pool.mkdir(parents=True)
        for name, data in PAIR.items():
            (self.pool / name).write_bytes(data)
        before = {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in self.pool.iterdir()}
        plugin = self.release(model=self.pool)
        self.verify_links(plugin)
        self.assertEqual(self.release(), plugin)
        self.assertEqual(before, {p.name: (p.stat().st_ino, p.stat().st_mtime_ns) for p in self.pool.iterdir()})

    def test_source_preflight_is_read_only_and_rejects_same_size_corruption(self):
        cli.source_files(self.options)
        self.assertFalse(self.home.exists())
        self.rank.assert_called_once()
        (self.external / 'tokenizer.json').write_bytes(b'[]')
        with self.assertRaises(cli.SetupError):
            cli.source_files(self.options)
        self.assertFalse(self.home.exists())
        self.rank.assert_called_once()

    def test_mismatched_or_damaged_inputs_do_not_publish_partial_files(self):
        data = cli.source_files(self.options)
        with self.assertRaises(cli.SetupError):
            cli.publish(replace(self.options, model=None), data)
        data['dsh_prefs/model/model_quantized.onnx'] = b'wrong bytes'
        with self.assertRaises(cli.SetupError):
            cli.publish(self.options, data)
        self.assertFalse(self.releases.exists())
        self.assertFalse(self.pool.exists())

    def test_invalid_existing_shared_model_is_preserved_even_with_a_valid_source(self):
        self.pool.mkdir(parents=True)
        broken = self.pool / 'tokenizer.json'
        broken.write_bytes(b'[]')
        with self.assertRaisesRegex(cli.SetupError, '共享模型'):
            self.release()
        self.assertEqual(list(self.pool.iterdir()), [broken])
        self.assertEqual(broken.read_bytes(), b'[]')
        self.assertFalse(self.releases.exists())
        self.rank.assert_not_called()

    def test_rules_only_never_imports_models_and_cannot_reuse_legacy_config(self):
        data = cli.source_files(replace(self.options, model=None))
        old_spec = dict(files={k: cli.sha(v) for k, v in data.items()}, apiPort=self.options.port,
                        python=str(Path(sys.executable).absolute()))
        old_name = cli.sha(json.dumps(old_spec, sort_keys=True).encode())[:20]
        plugin = self.release(model=None)
        self.assertNotEqual(plugin.parent.name, old_name)
        runtime = plugin.parent / 'runtime.json'
        config = json.loads(runtime.read_bytes())
        self.assertIs(config['semanticEnabled'], False)
        self.assertFalse(self.pool.parent.exists())
        self.rank.assert_not_called()
        self.assertEqual(cli.select_release(plugin), Path(sys.executable).absolute())
        for flag in (True, 0, None, 'false'):
            runtime.write_text(json.dumps(dict(config, semanticEnabled=flag)), encoding='utf8')
            with self.assertRaises(cli.SetupError):
                cli.select_release(plugin)

    def test_unsupported_hardlinks_leave_no_partial_release(self):
        prior = self.release(model=None)
        with patch.object(Path, 'hardlink_to', side_effect=OSError('unavailable')):
            with self.assertRaisesRegex(cli.SetupError, '硬链接'):
                self.release()
        self.assertEqual(list(self.releases.iterdir()), [prior.parent])
        self.assertEqual(cli.select_release(prior), Path(sys.executable).absolute())
        self.verify_links(self.release())

    def test_detached_identical_copy_is_detected_during_check_and_reinstall(self):
        plugin = self.release()
        local = plugin.parent / 'dsh_prefs/model/tokenizer.json'
        local.unlink()
        local.write_bytes(PAIR[local.name])
        with self.assertRaises(cli.SetupError):
            cli.select_release(plugin)
        with self.assertRaises(cli.SetupError):
            self.release()
        self.assertFalse(local.samefile(self.pool / local.name))

    def test_invalid_hardlinked_data_stops_before_using_the_model(self):
        plugin = self.release()
        (self.pool / 'tokenizer.json').write_bytes(b'[]')
        with self.assertRaisesRegex(cli.SetupError, '模型'):
            cli.select_release(plugin)
        self.rank.assert_called_once()
