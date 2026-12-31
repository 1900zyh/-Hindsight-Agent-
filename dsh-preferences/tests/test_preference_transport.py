"""Provider calls are synthetic and never read local credentials."""
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
import urllib.error
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('transport_settings',ROOT/'model_settings/llm_settings.py')
settings=importlib.util.module_from_spec(spec);spec.loader.exec_module(settings)
from dsh_prefs import llm, settings as runtime_settings


class PreferenceTransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(settings,'credential',return_value='synthetic-key'))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.spec=dict(model='qwen3.8-flash',base_url='https://example.invalid/v1',thinking=False)
        self.reply=Mock();self.reply.__enter__=Mock(return_value=self.reply);self.reply.__exit__=Mock(return_value=False)
        self.reply.read.return_value=b'{}'
        self.opener=Mock();self.opener.open.return_value=self.reply
        self.enterContext(patch.object(settings.urllib.request,'build_opener',return_value=self.opener))

    def test_qwen_preference_explicitly_disables_thinking_only_for_that_call(self):
        payload=dict(thinking={'type':'disabled'},messages=[],max_tokens=4096)
        settings.post(self.spec,payload,timeout=60,disable_thinking=True)
        data=json.loads(self.opener.open.call_args.args[0].data)
        self.assertIs(data['enable_thinking'],False)
        self.assertNotIn('thinking',data)
        self.assertEqual(self.opener.open.call_args.kwargs['timeout'],60)
        self.assertNotIn('enable_thinking',payload)
        settings.post(self.spec,payload)
        data=json.loads(self.opener.open.call_args.args[0].data)
        self.assertNotIn('enable_thinking',data)
        self.assertEqual(self.opener.open.call_args.kwargs['timeout'],40)

    def test_timeout_distinguishes_headers_and_body_without_raw_exception(self):
        for phase in ('response_headers','response_body'):
            with self.subTest(phase=phase):
                self.opener.open.side_effect=TimeoutError('synthetic-private-text') if phase=='response_headers' else None
                self.reply.read.side_effect=TimeoutError('synthetic-private-text') if phase=='response_body' else None
                with self.assertRaises(settings.SettingsError) as caught:settings.post(self.spec,{})
                self.assertEqual(str(caught.exception),'timeout')
                self.assertEqual(caught.exception.phase,phase)
                self.assertNotIn('private',str(caught.exception))

    def test_retry_after_and_status_survive_http_failure(self):
        for status,reason in ((429,'rate_limit'),(401,'auth'),(503,'http_error')):
            self.opener.open.side_effect=urllib.error.HTTPError('https://example.invalid',status,'private',{'Retry-After':'123'},io.BytesIO())
            with self.assertRaises(settings.SettingsError) as caught:settings.post(self.spec,{})
            self.assertEqual((str(caught.exception),caught.exception.retry_after,caught.exception.http_status),(reason,123,status))

    def test_malformed_json_is_a_reply_failure(self):
        self.reply.read.return_value=b'broken'
        with self.assertRaises(settings.SettingsError) as caught:settings.post(self.spec,{})
        self.assertEqual((str(caught.exception),caught.exception.phase),('invalid_reply','decode'))

    def test_preference_adapter_preserves_intent_and_error_metadata(self):
        self.enterContext(patch.object(runtime_settings,'model_settings',return_value=Path(settings.__file__)))
        self.enterContext(patch.object(llm,'_key',side_effect=AssertionError('credential read disabled')))
        fake=SimpleNamespace(selected=Mock(return_value=self.spec),post=Mock(return_value={}))
        loader=Mock()
        with patch('importlib.util.spec_from_file_location',return_value=SimpleNamespace(loader=loader)),patch('importlib.util.module_from_spec',return_value=fake):
            self.assertEqual(llm._post({}),{})
            fake.post.assert_called_once_with(self.spec,{},timeout=60,disable_thinking=True)
            fake.post.side_effect=settings.SettingsError('timeout',phase='response_body',http_status=504,retry_after=17)
            with self.assertRaises(llm.ModelError) as caught:llm._post({})
            self.assertEqual((caught.exception.reason,caught.exception.phase,caught.exception.http_status,caught.exception.retry_after),('timeout','response_body',504,17))


if __name__=='__main__':unittest.main()
