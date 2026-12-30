"""Persisted Next route caches must use the owner-aware preference controls."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest


DASHBOARD=Path(__file__).resolve().parents[1]/'dashboard'
sys.path.insert(0,str(DASHBOARD))
spec=importlib.util.spec_from_file_location('fixture_parity_patch',DASHBOARD/'parity.py')
parity=importlib.util.module_from_spec(spec)
spec.loader.exec_module(parity)


class RouteCacheTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.outputs={}
        self.targets={key:char*13+'.js' for key,char in zip(parity.ASSETS,'ab')}
        self.old=[]
        for key,anchor in zip(parity.ASSETS,('jsx(HsManualExtract,{React:t,jsx:s,owner:profile.owner})',
                                           'h(HsManualExtract,{React:s,owner})')):
            data=('function HsManualExtract(){}\n//'+anchor).encode()
            digest=parity.sha(data)
            rel=parity.CHUNKS/(digest[:13]+'.js')
            path=self.root/rel
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(data)
            self.outputs[rel.as_posix()]=digest
            self.old.append(rel.name)
        self.cache=parity.PACKAGE/'standalone/.next/server/route-cache/APP_PAGE/fixture/dashboard.rsc'
        path=self.root/self.cache
        path.parent.mkdir(parents=True)
        path.write_text(' '.join(self.old)+' unrelated.js',encoding='utf8')

    def test_both_owner_controls_replace_stale_cache_references(self):
        changes=parity.cached_references(self.root,self.outputs,self.targets)
        before,after=changes[self.cache]
        self.assertEqual(len(before),len(after))
        for old in self.old:self.assertNotIn(old.encode(),after)
        for target in self.targets.values():self.assertIn(target.encode(),after)
        self.assertIn(b'unrelated.js',after)

    def test_cache_reconciliation_is_idempotent(self):
        changes=parity.cached_references(self.root,self.outputs,self.targets)
        for rel,(_,after) in changes.items():(self.root/rel).write_bytes(after)
        self.assertEqual(parity.cached_references(self.root,self.outputs,self.targets),{})

    def test_changed_historical_asset_is_rejected(self):
        (self.root/next(iter(self.outputs))).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'historical'):
            parity.cached_references(self.root,self.outputs,self.targets)

    def test_unknown_cached_assets_are_preserved(self):
        (self.root/self.cache).write_text('unrecognized.js',encoding='utf8')
        self.assertEqual(parity.cached_references(self.root,self.outputs,self.targets),{})

    def test_new_unpublished_assets_are_read_from_install_plan(self):
        rel=parity.CHUNKS/self.targets[parity.ASSETS[0]]
        data=b'function HsManualExtract(){}'
        self.outputs[rel.as_posix()]=parity.sha(data)
        changes=parity.cached_references(self.root,self.outputs,self.targets,{rel:(None,data)})
        self.assertIn(self.cache,changes)

    def test_upgrade_removes_codex_only_ui_guard(self):
        source=(parity.MARKER+'\nfunction HsManualExtract(){if(owner!==\'codex\')return null;}\n'
                'const hsEventNames = {}; const hsErrors = {};').encode()
        result=parity.render_client(source,parity.ASSETS[0]).decode()
        self.assertNotIn("if(owner!=='codex')",result)
        self.assertIn("if(!['codex','dsh'].includes(owner))",result)
        self.assertIn('hsLocalRequest(owner,command,',result)


if __name__=='__main__':
    unittest.main()
