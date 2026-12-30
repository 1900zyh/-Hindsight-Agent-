"""Model-control updates preserve independently installed navigation helpers."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"dashboard"))
import site_redesign as site
spec=importlib.util.spec_from_file_location("model_controls_install",ROOT/"model_settings/install.py")
models=importlib.util.module_from_spec(spec);spec.loader.exec_module(models)

RAW=b'''/* Hindsight local script: 3h9dp9ds9c11w.js */
function sidebar(){let y=()=>{};if((0,d.useEffect)(()=>{x.f.getVersion().then(e=>R(e.api_version)).catch(()=>R(null))},[]),false)return null;}
function lh({kind:e="memory",knowledgeBankId:t}){const hsDesktop=hsUseDesktop(d);let n,o;return {className:"flex items-center gap-2 sm:gap-4 text-sm",children:[(0,o.jsxs)("button",{type:"button"})]};}
function toolbars(){return [{children:[(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"})]},
{children:[(0,o.jsx)("div",{className:"flex-1"}),(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"})]}];}
'''


@unittest.skipUnless(shutil.which("node"),"Node is needed to execute the generated script")
class ModelControlsCompositionTests(unittest.TestCase):
    maxDiff=300
    def assert_navigation_runs(self,data):
        probe="globalThis.navType=typeof HsWorkspaceNav;"
        source=data.decode().removesuffix("\n})();\n")+"\n"+probe+"\n})();\n"
        result=subprocess.run(["node","-"],input=(source+"process.stdout.write(JSON.stringify(globalThis.navType));").encode(),
            capture_output=True,check=True,timeout=20)
        self.assertEqual(json.loads(result.stdout),"function")

    def test_model_update_preserves_navigation_in_the_same_lexical_scope(self):
        original=site.render_shell(models.render_client(RAW))
        updated=models.render_client(original)
        self.assertEqual(updated.count(b"function HsWorkspaceNav"),1)
        self.assertEqual(updated.count(b"jsx)(HsWorkspaceNav"),1)
        self.assert_navigation_runs(updated)

    def test_repeated_model_updates_preserve_other_helpers_and_are_idempotent(self):
        original=site.render_shell(models.render_client(RAW))
        original=original.replace(b"(()=>{\n",b"(()=>{\nconst unrelatedHelper=17;\n",1)
        once=models.render_client(original);twice=models.render_client(once)
        self.assertEqual(once,twice)
        self.assertIn(b"const unrelatedHelper=17;",twice)
        self.assert_navigation_runs(twice)

    def test_site_update_after_model_update_is_also_repeatable(self):
        original=site.render_shell(models.render_client(RAW))
        updated=site.render_shell(models.render_client(original))
        self.assertEqual(site.render_shell(updated),updated)
        self.assert_navigation_runs(updated)

    def test_previously_lost_navigation_is_recovered_once(self):
        original=site.render_shell(models.render_client(RAW)).decode()
        start=original.index(site.JS_START)
        end=original.index(site.JS_END,start)+len(site.JS_END)
        broken=(original[:start]+original[end:]).encode()
        fixed=models.render_client(broken)
        self.assertEqual(fixed.count(b"function HsWorkspaceNav"),1)
        self.assertEqual(models.render_client(fixed),fixed)
        self.assert_navigation_runs(fixed)

    def test_corrupt_model_wrapper_is_rejected(self):
        original=site.render_shell(models.render_client(RAW))
        for corrupted in (original.removesuffix(b"\n})();\n"),b"prefix"+original):
            with self.subTest(corrupted=corrupted[:15]),self.assertRaisesRegex(ValueError,"installed model"):
                models.render_client(corrupted)


if __name__=="__main__":unittest.main()
