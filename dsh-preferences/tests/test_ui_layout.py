"""UI publication must never change preference backends or shared services."""
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

DASHBOARD=Path(__file__).resolve().parents[1]/'dashboard'
sys.path.insert(0,str(DASHBOARD))
spec=importlib.util.spec_from_file_location('fixture_ui_layout',DASHBOARD/'ui_layout.py')
ui=importlib.util.module_from_spec(spec);spec.loader.exec_module(ui)


class UILayoutTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        outputs={};scripts={}
        for key in ui.ASSETS:
            common=ui.MARKER+'\nfunction HsManualExtract(){}\nconst hsEventNames = {};\n'
            body=('// The folder card uses counts\nfunction hsOverview(){}\nfunction hsFolderIcon(){}\n' if key==ui.ASSETS[0] else
                  '// Only the two explicit desktop profile routes mount\nfunction HsPreferences(){}\nlet ln="hindsight.memories.subTab";\n')
            data=(common+body).encode();name=ui.sha(data)[:13]+'.js';rel=ui.CHUNKS/name
            self.write(rel,data);outputs[rel.as_posix()]=ui.sha(data)
            scripts[key]=dict(file=name,sha256=ui.sha(data))
        server=ui.PACKAGE/'standalone/.next/server/app/ui.js'
        data=('const fixtures='+json.dumps([v['file'] for v in scripts.values()])).encode()
        self.write(server,data);outputs[server.as_posix()]=ui.sha(data)
        self.state=dict(version='1.4.1',scripts=scripts,zh_ui=dict(outputs=outputs))
        self.write(ui.STATE,(json.dumps(self.state)+'\n').encode())
        self.private=ui.PACKAGE/'standalone/local-preferences/worker.py'
        self.write(self.private,b'protected backend')

    def write(self,rel,data):
        p=self.root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)

    def test_plan_contains_only_static_assets_and_build_inventory(self):
        changes=ui.plan(self.root)
        self.assertNotIn(self.private,changes)
        for rel in changes:
            self.assertTrue(rel==ui.STATE or rel.is_relative_to(ui.CHUNKS) or rel.is_relative_to(ui.PACKAGE/'standalone/.next/server'))

    def test_install_is_idempotent_and_backend_is_preserved(self):
        ui.install(self.root,ui.plan(self.root))
        self.assertEqual(ui.plan(self.root),{})
        self.assertEqual((self.root/self.private).read_bytes(),b'protected backend')

    def test_both_clients_receive_layout_and_review_component(self):
        for rel,(_,after) in ui.plan(self.root).items():
            if rel.parent==ui.CHUNKS:
                self.assertIn(b'const hsExtractionCSS=',after)
                self.assertIn(b'function HsReviewTasks',after)
                self.assertIn(b'data-hx-progress',after)

    def test_pinned_v3_bootstrap_upgrades_to_current_privacy_notice(self):
        import patch as bootstrap
        import parity
        # Source components shipped in the original v3 bootstrap (929c33e).
        for key, name, checksum, suffix in (
            (bootstrap.DASHBOARD, 'panel.js', '5ae72246485b22bd0589f1b832580088d566ff62d02746d62a52fa1954f9e09c',
             'function hsFolderIcon(){}'),
            (bootstrap.DETAIL, 'detail.js', 'b6904f397f5155888d55f026121929ff6773477e30dfcfcb212650cbcffc022f',
             'let ln="hindsight.memories.subTab";'),
        ):
            with self.subTest(name=name):
                legacy=bootstrap._helper(name)
                self.assertEqual(ui.sha(legacy.encode()),checksum)
                self.assertNotIn('HsManualExtract',legacy)
                client=(bootstrap._helper('client.js')+legacy+suffix).encode()
                current=ui.render(parity.render_client(client,key),key)
                self.assertEqual(current,ui.render(current,key))
                self.assertEqual(current.count(b'function HsManualExtract('),1)
                if key==bootstrap.DETAIL:
                    self.assertIn('模型服务商可能看到偏好内容'.encode(),current)
                    self.assertIn('旧副本会排队撤下'.encode(),current)

    def test_unknown_client_changes_are_not_overwritten(self):
        current=self.root/ui.CHUNKS/self.state['scripts'][ui.ASSETS[0]]['file']
        current.write_bytes(b'concurrent work')
        with self.assertRaisesRegex(ValueError,'Changed active'):ui.plan(self.root)

    def test_cache_uses_new_names_without_modifying_rsc_length(self):
        cache=ui.PACKAGE/'standalone/.next/server/route-cache/APP_PAGE/test/dashboard.rsc'
        before=(' '.join(v['file'] for v in self.state['scripts'].values())).encode()
        self.write(cache,before)
        changes=ui.plan(self.root);self.assertIn(cache,changes)
        self.assertEqual(len(changes[cache][0]),len(changes[cache][1]))

    def test_backend_concurrent_changes_are_outside_install_scope(self):
        changes=ui.plan(self.root);(self.root/self.private).write_bytes(b'another conversation')
        ui.install(self.root,changes)
        self.assertEqual((self.root/self.private).read_bytes(),b'another conversation')

    def test_known_runtime_paths_can_be_updated_without_a_service_restart(self):
        aliases={key:self.state['scripts'][key]['file'] for key in ui.ASSETS}
        changes=ui.plan(self.root,aliases)
        for name in aliases.values():self.assertIn(ui.CHUNKS/name,changes)
        ui.install(self.root,changes)
        self.assertEqual(ui.plan(self.root),{})
        for name in aliases.values():self.assertIn(b'hx-status-row',(self.root/ui.CHUNKS/name).read_bytes())

    def test_unknown_runtime_path_cannot_be_overwritten(self):
        with self.assertRaises((ValueError,FileNotFoundError)):
            ui.plan(self.root,{ui.ASSETS[0]:'unknown000000.js'})


if __name__=='__main__':unittest.main()
