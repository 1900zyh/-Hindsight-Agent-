"""Installer transactions use synthetic assets in disposable directories."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import refresh_all as fix


class RefreshAllInstallTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.original=b'fixture model view'
        self.enterContext(patch.dict(fix.BASES,{fix.ASSET:fix.digest(self.original)}))
        self.renderer=self.enterContext(patch.object(fix,'render',return_value=b'new fixture model view'))
        self.asset=fix.CHUNKS/fix.ASSET
        self.put(self.asset,self.original)
        self.refs=(fix.ASSET+' '+fix.ASSET).encode()
        self.put(fix.MANIFEST,self.refs)
        self.put(fix.PACKAGE/'package.json',b'{"version":"1.4.1"}')
        self.state={'version':'1.4.1','scripts':{fix.ASSET:{'file':fix.ASSET,'sha256':fix.digest(self.original),'files':{'.js':1}},'unrelated':{'file':'keep.js'}},'memory_dates':{'base':'dates.js'}}
        self.state['zh_ui']={'outputs':{self.asset.as_posix():fix.digest(self.original),fix.MANIFEST.as_posix():fix.digest(self.refs)}}
        self.save_state()

    def put(self,rel,data):
        dest=self.root/rel;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(data)

    def save_state(self):
        self.put(fix.STATE,json.dumps(self.state).encode())

    def test_preview_apply_idempotence_and_preserved_date_patch(self):
        edits=fix.plan(self.root)
        self.assertEqual(len(edits),3)
        self.assertEqual((self.root/fix.MANIFEST).read_bytes(),self.refs)
        fix.apply(self.root,edits)
        self.assertEqual(fix.plan(self.root),{})
        s=json.loads((self.root/fix.STATE).read_bytes())
        self.assertEqual(s['memory_dates'],self.state['memory_dates'])
        self.assertEqual(s['scripts']['unrelated'],self.state['scripts']['unrelated'])
        self.assertEqual((self.root/self.asset).read_bytes(),self.original)
        data=(self.root/fix.MANIFEST).read_bytes()
        self.assertEqual(len(data),len(self.refs))
        self.assertEqual(data.count(s['scripts'][fix.ASSET]['file'].encode()),2)
        for path,h in s['zh_ui']['outputs'].items():self.assertEqual(fix.digest((self.root/path).read_bytes()),h)

    def test_unrecognized_assets_manifests_and_versions_fail_before_writes(self):
        for path,bad in [(self.asset,b'changed'),(fix.MANIFEST,b'changed'),(fix.PACKAGE/'package.json',b'{"version":"2"}')]:
            old=(self.root/path).read_bytes();self.put(path,bad)
            with self.assertRaises(ValueError):fix.plan(self.root)
            self.put(path,old)
        self.assertEqual((self.root/fix.MANIFEST).read_bytes(),self.refs)

    def test_base_theme_build_without_a_registered_model_asset(self):
        self.state.pop('zh_ui');self.state['scripts'].pop(fix.ASSET);self.save_state()
        fix.apply(self.root,fix.plan(self.root))
        self.assertEqual(fix.plan(self.root),{})

    def test_interrupted_publication_rolls_back_only_owned_content(self):
        edits=fix.plan(self.root);state=(self.root/fix.STATE).read_bytes()
        self.put(fix.STATE,b'concurrent edit')
        with self.assertRaisesRegex(ValueError,'Concurrent change'):fix.apply(self.root,edits)
        self.assertEqual((self.root/fix.MANIFEST).read_bytes(),self.refs)
        self.assertEqual((self.root/fix.STATE).read_bytes(),b'concurrent edit')
        self.assertNotEqual(state,b'concurrent edit')

    def test_render_rejects_missing_mount(self):
        # The original function is checked independently from this fixture's renderer.
        import importlib.util
        spec=importlib.util.spec_from_file_location('real_refresh_installer',Path(fix.__file__))
        real=importlib.util.module_from_spec(spec);spec.loader.exec_module(real)
        with self.assertRaises(ValueError):real.render(b'fixture has no model toolbar')


if __name__=='__main__':unittest.main()
