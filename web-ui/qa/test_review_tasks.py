"""Review patch preserves installed modes and CSRF-protected per-task mutation."""
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import review_tasks as fix
import test_manual_extract as fixtures


class ReviewPatchTests(unittest.TestCase):
    def test_api_requires_exact_fields_and_rejects_dsh(self):
        data=fix.render_api(fixtures.API.encode())
        js=data+b"""
const id='a'.repeat(64);
if(!validBody({action:'review_retry',id}))throw Error('missing action');
if(validBody({action:'review_retry',id,mode:'full'}))throw Error('extra fields');
if(validBody({action:'review_retry',id:'bad'}))throw Error('invalid id');
if(handle({action:'review_retry',id},'codex').mutating!==true)throw Error('not mutating');
if(handle({action:'review_retry',id},'dsh').status!==400)throw Error('DSH allowed');
"""
        subprocess.run(['node','-'],input=js,capture_output=True,check=True)
        self.assertEqual(fix.render_api(data),data)

    def test_worker_retries_exact_task_without_starting_extraction(self):
        data=fix.render_worker(fixtures.WORKER.encode());ns={};exec(data,ns)
        review=SimpleNamespace(retry=Mock())
        manual=SimpleNamespace(request=Mock(side_effect=AssertionError('must not scan')),status=Mock(return_value=dict(state='extracting')))
        modules=lambda name:review if name.endswith('queue_review') else manual
        ns['importlib']=SimpleNamespace(import_module=modules)
        prefs=SimpleNamespace(__package__='synthetic');activity=SimpleNamespace(snapshot=lambda:dict(active=11))
        request=dict(action='review_retry',id='a'*64)
        result=ns['process']('codex',prefs,activity,request)
        review.retry.assert_called_once_with('a'*64)
        self.assertEqual(result['summary']['extraction']['state'],'extracting')
        self.assertEqual(result['items'],[])
        with self.assertRaises(ns['OperationError']):ns['process']('dsh',prefs,activity,request)
        self.assertEqual(fix.render_worker(data),data)

    def test_client_patch_preserves_modes_and_is_idempotent(self):
        helper=(fix.ROOT/'manual_extract.js').read_text('utf8')
        source=(fix.base.MARKER+'\n'+helper+'\nconst hsEventNames = {};').encode()
        for text in (source,source.replace(b'const hsExtractLabels =',b'const hsExtractLabels=')):
            output=fix.render_client(text,fix.base.ASSETS[0])
            self.assertIn(b'HsReviewTasks',output)
            self.assertEqual(fix.render_client(output,fix.base.ASSETS[0]),output)
        mode_source=source.replace(b'const hsExtractLabels =',b'const hsExtractLabels=').replace(b'const hsEventNames',b"const hsExtractModes={full:'full',incremental:'incremental'};\nconst hsEventNames")
        self.assertIn(b'hsExtractModes',fix.render_client(mode_source,fix.base.ASSETS[0]))


class ReviewInstallTests(unittest.TestCase):
    setUp=fixtures.ManualInstallTests.setUp
    put=fixtures.ManualInstallTests.put

    def test_install_verifies_hashes_and_is_idempotent(self):
        fix.install(self.root,fix.plan(self.root))
        self.assertEqual(fix.plan(self.root),{})
        state=json.loads((self.root/fix.base.STATE).read_bytes())
        for rel,digest in state['zh_ui']['outputs'].items():self.assertEqual(fix.base.sha((self.root/rel).read_bytes()),digest)
        inventory=json.loads((self.root/fix.base.PRIVATE/'install.json').read_bytes())
        for name,digest in inventory['files'].items():self.assertEqual(fix.base.sha((self.root/fix.base.PRIVATE/name).read_bytes()),digest)


if __name__=='__main__':unittest.main()
