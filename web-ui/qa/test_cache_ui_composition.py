"""Model-control upgrades preserve other features in the shared JavaScript wrapper."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


class SharedShellTests(unittest.TestCase):
    def modules(self):
        for index,path in enumerate((ROOT/'web-ui/llm_settings.py',ROOT/'dsh-preferences/model_settings/install.py')):
            spec=importlib.util.spec_from_file_location('composition_'+str(index),path)
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
            yield module

    def source(self):
        return ('/* Hindsight local script: 3h9dp9ds9c11w.js */\nchildren:[(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"'
                +'children:[(0,o.jsx)("div",{className:"flex-1"}),(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"').encode()

    def test_installed_navigation_and_other_outer_helpers_are_preserved(self):
        for module in self.modules():
            with self.subTest(module=module.__name__),patch.object(module.subprocess,'run'):
                first=module.render_client(self.source())
                helper=b'const unrelatedFeature=17;\n// Hindsight site navigation v1\nfunction HsWorkspaceNav(){}\n// End Hindsight site navigation v1\n'
                first=first.replace(b'(()=>{\n',b'(()=>{\n'+helper,1)
                updated=module.render_client(first)
                self.assertEqual(updated.count(helper),1)
                self.assertEqual(module.render_client(updated),updated)

    def test_missing_navigation_definition_is_restored_when_the_shell_uses_it(self):
        for module in self.modules():
            with self.subTest(module=module.__name__),patch.object(module.subprocess,'run'):
                first=module.render_client(self.source()+b'\nconst hsSitePath=1; HsWorkspaceNav;')
                self.assertEqual(first.count(b'function HsWorkspaceNav('),1)
                self.assertEqual(module.render_client(first),first)


if __name__=='__main__':unittest.main()
