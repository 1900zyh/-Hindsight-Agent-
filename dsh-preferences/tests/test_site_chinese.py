"""Remaining Chinese UI labels never change protocol values or user text."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'dashboard'))
import site_chinese as zh


class SiteChineseTests(unittest.TestCase):
    def fixture(self,bundle):
        return '\n'.join(old+'\n' for old,_,count in zh.RULES[bundle] for _ in range(count)).encode('utf8')

    def test_all_remaining_display_rules_apply_and_are_idempotent(self):
        for bundle in zh.RULES:
            with self.subTest(bundle=bundle):
                after=zh.render(bundle,self.fixture(bundle))
                self.assertEqual(zh.render(bundle,after),after)
                for old,new,count in zh.RULES[bundle]:
                    self.assertNotIn(old,after.decode());self.assertEqual(after.decode().count(new),count)

    def test_missing_or_duplicated_anchor_is_rejected(self):
        for bundle in zh.RULES:
            with self.subTest(bundle=bundle):
                data=self.fixture(bundle)
                with self.assertRaisesRegex(ValueError,'Chinese UI anchor'):zh.render(bundle,b'')
                with self.assertRaisesRegex(ValueError,'Chinese UI anchor'):zh.render(bundle,data+data)

    def test_user_content_and_raw_json_values_remain_unchanged(self):
        user=json.dumps({'name':'Component map','content':'none low mid high Footnotes Items',
            'type':'string','budget':'low','model':'Example-Flash','properties':{'summary':{'type':'string'}}})
        for bundle in zh.RULES:
            with self.subTest(bundle=bundle):
                after=zh.render(bundle,self.fixture(bundle)+user.encode()).decode()
                self.assertTrue(after.endswith(user))
        for value in ('low','mid','high'):
            self.assertIn('value:"'+value+'"',zh.render(zh.DETAILS,self.fixture(zh.DETAILS)).decode())

    def test_unrelated_bundle_is_preserved_byte_for_byte(self):
        data=b'const original="none low high";'
        self.assertEqual(zh.render('unrelated.js',data),data)

    @unittest.skipUnless(shutil.which('node'),'Node is needed for the display expression check')
    def test_display_mapping_preserves_unknown_values_and_has_no_prototype_lookup(self):
        values=['string','object','unknown','constructor','__proto__','toString',None,1]
        expression=zh.display('value',{'string':'文本','object':'对象'})
        code='const values='+json.dumps(values)+';process.stdout.write(JSON.stringify(values.map(value=>'+expression+')));'
        result=subprocess.run(['node','-e',code],capture_output=True,check=True,timeout=20)
        self.assertEqual(json.loads(result.stdout),['文本','对象',*values[2:]])


if __name__=='__main__':unittest.main()
