"""Static publication, rollback and concurrency tests for the site-wide design."""
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

DASHBOARD=Path(__file__).resolve().parents[1]/'dashboard'
sys.path.insert(0,str(DASHBOARD))
spec=importlib.util.spec_from_file_location('fixture_site_design',DASHBOARD/'site_redesign.py')
site=importlib.util.module_from_spec(spec);spec.loader.exec_module(site)

SHELL=b'''(()=>{
function sidebar(){let y=()=>{};if((0,d.useEffect)(()=>{x.f.getVersion().then(e=>R(e.api_version)).catch(()=>R(null))},[]),false)return null;}
function lh({kind:e="memory",knowledgeBankId:t}){const hsDesktop=hsUseDesktop(d);let n,o;return {className:"flex items-center gap-2 sm:gap-4 text-sm",children:[(0,o.jsxs)("button",{type:"button"})]};}
})();
'''


@unittest.skipUnless(shutil.which('node'),'Node required to validate compiled client syntax')
class SiteRedesignTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.js=site.CHUNKS/'shellfixture.js';self.css=site.CHUNKS/'stylesfixture.css'
        self.original=site.CHUNKS/'sourcefixture.css';self.private=site.CHUNKS.parent.parent/'private-backend.py'
        self.write(self.js,SHELL);self.write(self.original,b'body{margin:0}\n');self.write(self.css,b'body{margin:0}\n/* old design */\n')
        self.write(self.private,b'backend stays protected')
        self.state=dict(version='1.4.1',css=self.css.name,source_css=self.original.name,sha256=site.sha((self.root/self.css).read_bytes()),
            scripts={site.SHELL:dict(file=self.js.name,sha256=site.sha(SHELL))},zh_ui=dict(outputs={self.js.as_posix():site.sha(SHELL)}))
        self.extra=[]
        for index,bundle in enumerate(site.site_chinese.RULES):
            rel=site.CHUNKS/('localefixture'+str(index)+'.js');data=b'(()=>({children:"low"}))();'
            self.write(rel,data);self.extra.append(rel)
            self.state['scripts'][bundle]=dict(file=rel.name,sha256=site.sha(data))
            self.state['zh_ui']['outputs'][rel.as_posix()]=site.sha(data)
        self.enterContext(patch.dict(site.site_chinese.RULES,{bundle:[('children:"low"','children:"低"',1)] for bundle in site.site_chinese.RULES},clear=True))
        self.write(site.STATE,(json.dumps(self.state)+'\n').encode())

    def write(self,rel,data):
        path=self.root/rel;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)

    def test_plan_changes_only_registered_static_assets_and_inventory(self):
        self.assertEqual(set(site.plan(self.root)),{self.js,self.css,site.STATE,*self.extra})

    def test_no_server_route_or_backend_is_written(self):
        site.install(self.root,site.plan(self.root))
        self.assertEqual((self.root/self.private).read_bytes(),b'backend stays protected')
        self.assertEqual((self.root/self.original).read_bytes(),b'body{margin:0}\n')

    def test_install_is_idempotent(self):
        site.install(self.root,site.plan(self.root));self.assertEqual(site.plan(self.root),{})

    def test_inventory_records_real_content_hashes(self):
        site.install(self.root,site.plan(self.root));state=json.loads((self.root/site.STATE).read_bytes())
        self.assertEqual(state['sha256'],site.sha((self.root/self.css).read_bytes()))
        self.assertEqual(state['scripts'][site.SHELL]['sha256'],site.sha((self.root/self.js).read_bytes()))
        self.assertEqual(state['zh_ui']['outputs'][self.js.as_posix()],site.sha((self.root/self.js).read_bytes()))
        for rel in self.extra:self.assertEqual(state['zh_ui']['outputs'][rel.as_posix()],site.sha((self.root/rel).read_bytes()))

    def test_known_running_server_alias_is_updated_and_recorded(self):
        bundle=next(iter(site.site_chinese.RULES));rel=site.CHUNKS/'aliasfixture1.js';data=(self.root/self.extra[0]).read_bytes()
        self.write(rel,data);self.state['preferences_ui']={'runtimeAliases':{bundle:rel.name}}
        self.state['zh_ui']['outputs'][rel.as_posix()]=site.sha(data)
        self.write(site.STATE,(json.dumps(self.state)+'\n').encode())
        changes=site.plan(self.root);self.assertIn(rel,changes)
        site.install(self.root,changes);self.assertIn('低',(self.root/rel).read_text('utf8'))
        self.assertEqual(site.plan(self.root),{})

    def test_unknown_running_server_alias_cannot_be_overwritten(self):
        bundle=next(iter(site.site_chinese.RULES));self.state['preferences_ui']={'runtimeAliases':{bundle:'aliasfixture1.js'}}
        self.write(site.STATE,(json.dumps(self.state)+'\n').encode())
        with self.assertRaisesRegex(ValueError,'Unregistered runtime alias'):site.plan(self.root)

    def test_navigation_is_mounted_in_existing_header(self):
        after=site.plan(self.root)[self.js][1].decode()
        self.assertEqual(after.count('function HsWorkspaceNav'),1)
        self.assertEqual(after.count('jsx)(HsWorkspaceNav'),1)
        self.assertIn('usePathname',after);self.assertIn('()=>y(false)',after)

    def test_unknown_shell_change_is_rejected(self):
        self.write(self.js,b'concurrent frontend')
        with self.assertRaisesRegex(ValueError,'concurrently'):site.plan(self.root)

    def test_unknown_stylesheet_change_is_rejected(self):
        self.write(self.css,b'concurrent stylesheet')
        with self.assertRaisesRegex(ValueError,'concurrently'):site.plan(self.root)

    def test_install_checks_all_files_before_first_write(self):
        changes=site.plan(self.root);self.write(self.css,b'other work')
        with self.assertRaisesRegex(ValueError,'Concurrent'):site.install(self.root,changes)
        self.assertEqual((self.root/self.js).read_bytes(),SHELL)

    def test_backend_concurrent_work_is_preserved(self):
        changes=site.plan(self.root);self.write(self.private,b'other conversation backend')
        site.install(self.root,changes)
        self.assertEqual((self.root/self.private).read_bytes(),b'other conversation backend')

    def test_non_static_change_cannot_be_injected(self):
        changes=site.plan(self.root);changes[self.private]=(b'backend stays protected',b'bad')
        with self.assertRaisesRegex(ValueError,'Only site design'):site.install(self.root,changes)

    def test_partial_write_failure_rolls_back(self):
        changes=site.plan(self.root);original=site.save;count=0
        def broken(path,data):
            nonlocal count
            count+=1
            if count==2:raise OSError('synthetic disk failure')
            return original(path,data)
        with patch.object(site,'save',broken):
            with self.assertRaises(OSError):site.install(self.root,changes)
        for rel,(before,_) in changes.items():self.assertEqual((self.root/rel).read_bytes(),before)

    def test_wrong_version_and_unknown_anchors_are_rejected(self):
        self.state['version']='unknown';self.write(site.STATE,json.dumps(self.state).encode())
        with self.assertRaisesRegex(ValueError,'1.4.1'):site.plan(self.root)
        with self.assertRaisesRegex(ValueError,'anchor'):site.render_shell(b'(()=>{\nconst unknown=1;})();')

    def test_css_updates_replace_the_previous_design_once(self):
        once=site.render_css(b'body{}\n');twice=site.render_css(once)
        self.assertEqual(once,twice);self.assertEqual(once.count(site.CSS_MARKER.encode()),1)


if __name__=='__main__':unittest.main()
