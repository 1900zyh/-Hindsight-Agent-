"""Upstream model discovery with loopback HTTP and temporary configuration only."""
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('discovery', ROOT/'manager/llm_settings.py')
settings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(settings)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.records = []
        self.reply = {'data':[{'id':'z-model'},{'id':'A-model'},{'id':'z-model'},{'id':'模型一'}]}
        self.status = 200
        self.raw = None
        self.location = None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.records.append((self.command,self.path,self.headers.get('Authorization')))
                payload = owner.raw if owner.raw is not None else json.dumps(owner.reply).encode()
                self.send_response(owner.status)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(payload)))
                if owner.location:
                    self.send_header('Location',owner.location)
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except (ConnectionError, OSError):
                    pass

        self.server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = 'http://127.0.0.1:'+str(self.server.server_port)+'/compatible-mode/v1'

    def request(self, **changes):
        raw = dict(base_url=self.base,credential='new',api_key='synthetic-key')
        raw.update(changes)
        return settings.list_models(dict(target='global',connection=raw),self.root)

    def test_get_models_deduplicates_sorts_and_never_saves(self):
        with patch.object(settings,'store_credential') as store,patch.object(settings,'atomic') as write:
            data = self.request(base_url=self.base+'/')
        self.assertEqual(data['models'],['A-model','z-model','模型一'])
        self.assertFalse(data['has_more'])
        self.assertEqual(self.records,[('GET','/compatible-mode/v1/models','Bearer synthetic-key')])
        store.assert_not_called()
        write.assert_not_called()
        self.assertFalse(settings.state_path(self.root).exists())

    def test_loopback_without_key(self):
        self.request(credential='none',api_key='')
        self.assertIsNone(self.records[0][2])

    def test_empty_and_paginated_lists(self):
        self.reply = {'data':[]}
        self.assertEqual(self.request()['models'],[])
        self.reply = {'data':[{'id':'one'}],'has_more':True}
        self.assertTrue(self.request()['has_more'])

    def test_invalid_rows_and_sensitive_response_fields_are_removed(self):
        self.reply = {'data':[{'id':'valid','api_key':'synthetic-key'},None,{'id':''},{'id':4},
                              {'id':' leading'},{'id':'bad\nline'},{'id':'x'*161},{'id':'prefix-synthetic-key'}],
                      'error':'synthetic-key','api_key':'synthetic-key'}
        data = self.request()
        self.assertEqual(data['models'],['valid'])
        self.assertNotIn('synthetic-key',json.dumps(data))

    def test_unrecognized_or_malformed_payload_is_safe(self):
        for payload in [{'models':[]},{'data':{}},[],{'data':[None,{'id':''}]}]:
            self.reply = payload
            with self.subTest(payload=payload),self.assertRaisesRegex(settings.SettingsError,'^models_response$'):
                self.request()
        self.raw = b'not JSON synthetic-key'
        with self.assertRaisesRegex(settings.SettingsError,'^models_response$'):
            self.request()

    def test_response_size_limit(self):
        self.raw = b'x'*(2*1024*1024+1)
        with self.assertRaisesRegex(settings.SettingsError,'^models_response$'):
            self.request()

    def test_worker_output_is_bounded_for_large_unicode_catalog(self):
        self.reply = {'data':[{'id':('模'*145)+str(i)} for i in range(1000)]}
        data = self.request()
        self.assertLess(len(json.dumps(data,ensure_ascii=False).encode()),200*1024)
        self.assertTrue(data['has_more'])
        self.assertTrue(data['models'])

    def test_status_errors_do_not_expose_upstream_body(self):
        for code,error in [(401,'auth'),(403,'auth'),(429,'rate_limit'),(404,'models_unsupported'),
                           (405,'models_unsupported'),(501,'models_unsupported'),(500,'model_error')]:
            self.status = code
            self.reply = {'error':'synthetic-key'}
            with self.subTest(code=code),self.assertRaisesRegex(settings.SettingsError,'^'+error+'$'):
                self.request()

    def test_redirect_never_forwards_credentials(self):
        self.status = 302
        self.location = self.base+'/other'
        with self.assertRaisesRegex(settings.SettingsError,'^model_error$'):
            self.request()
        self.assertEqual(len(self.records),1)

    def test_timeout_and_network_failure_are_safe(self):
        for error,expected in [(TimeoutError(),'timeout'),(urllib.error.URLError(TimeoutError()),'timeout'),
                               (urllib.error.URLError('synthetic-key'),'model_error')]:
            opener = unittest.mock.Mock()
            opener.open.side_effect = error
            with patch.object(settings.urllib.request,'build_opener',return_value=opener):
                with self.assertRaisesRegex(settings.SettingsError,'^'+expected+'$'):
                    self.request()

    def test_preset_credentials_are_restricted_to_original_endpoint(self):
        for ref,base in [('zhipu',settings.ZHIPU),('silicon',settings.SILICON)]:
            with patch.object(settings,'credential',return_value='preset-test-key') as read:
                spec,key = settings.connection(dict(base_url=base+'/',credential=ref,api_key=''),self.root)
                self.assertEqual(key,'preset-test-key')
                self.assertEqual(spec['base_url'],base)
                read.assert_called_once()
            with self.assertRaisesRegex(settings.SettingsError,'^invalid$'):
                self.request(credential=ref,api_key='')

    def test_bad_connection_does_not_send_request(self):
        for changes in [dict(base_url='http://example.invalid/v1'),dict(base_url='https://user:pw@example.invalid/v1'),
                        dict(base_url='https://example.invalid/v1?key=x'),dict(base_url='file:///tmp/x'),
                        dict(credential='other'),dict(credential='none'),dict(api_key='two words'),dict(api_key='')]:
            with self.subTest(changes=changes),self.assertRaises(settings.SettingsError):
                self.request(**changes)
        self.assertEqual(self.records,[])

    def test_invalid_scope_or_extra_fields_rejected(self):
        raw = dict(base_url=self.base,credential='none',api_key='')
        for request in [dict(connection=raw),dict(target='global',bank='codex-demo',connection=raw),
                        dict(target='global',connection={**raw,'model':'unexpected'})]:
            with self.subTest(request=request),self.assertRaisesRegex(settings.SettingsError,'^invalid$'):
                settings.list_models(request,self.root)
        self.assertEqual(self.records,[])


if __name__ == '__main__':
    unittest.main(verbosity=2)
