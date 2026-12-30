"""The shared UI routes each reviewed task to its own isolated backend."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'dashboard'))
import review_tasks as fix


class ReviewControlTests(unittest.TestCase):
    def test_worker_uses_the_requested_owner_backend(self):
        namespace={}
        exec((ROOT/'dashboard/worker.py').read_bytes(),namespace)
        for owner in ('codex','dsh'):
            review=SimpleNamespace(retry=Mock())
            manual=SimpleNamespace(status=lambda:dict(state='extracting'))
            calls=[]
            def module(name):
                calls.append(name)
                return review if name.endswith('queue_review') else manual
            namespace['importlib']=SimpleNamespace(import_module=module)
            result=namespace['process'](owner,SimpleNamespace(__package__=owner+'_isolated'),
                        SimpleNamespace(snapshot=lambda:dict(active=3)),dict(action='review_retry',id='a'*64))
            review.retry.assert_called_once_with('a'*64)
            self.assertEqual(result['owner'],owner)
            self.assertEqual(result['items'],[])
            self.assertTrue(all(name.startswith(owner+'_isolated.') for name in calls))

    def test_api_requires_exact_retry_fields(self):
        source=(ROOT/'dashboard/local-api.cjs').read_text('utf8')
        start=source.index('function object(');end=source.index('function readBody(',start)
        script="const readActions=new Set(['summary','list']);\n"+source[start:end]+"""
const assert=require('node:assert/strict');
assert(validBody({action:'review_retry',id:'a'.repeat(64)}));
assert(!validBody({action:'review_retry',id:'a'.repeat(64),owner:'codex'}));
assert(!validBody({action:'review_retry',id:'bad'}));
"""
        subprocess.run(['node','-'],input=script.encode(),capture_output=True,check=True)

    def test_existing_codex_helper_is_upgraded_without_losing_modes(self):
        # Model an actual older installed control. The redesigned helper already
        # includes HsReviewTasks and must not be combined with a legacy second copy.
        helper="const hsExtractModes={full:'全量提取',incremental:'增量提取'};\nfunction HsManualExtract(){}\n"
        old='// Hindsight reviewed extraction tasks v1\nfunction HsReviewTasks(){}\n'
        data=(fix.base.MARKER+'\n'+helper+'\n'+old+'const hsEventNames = {};').encode()
        after=fix.render_client(data,fix.base.ASSETS[0])
        self.assertIn(b"['codex','dsh'].includes(owner)",after)
        self.assertIn(b'hsLocalRequest(owner',after)
        self.assertIn(b'hsExtractModes',after)
        self.assertEqual(fix.render_client(after,fix.base.ASSETS[0]),after)


if __name__=='__main__':unittest.main()
