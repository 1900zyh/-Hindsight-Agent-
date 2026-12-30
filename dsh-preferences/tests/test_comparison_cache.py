"""Synthetic cache payloads, provider gates, fallbacks and text-free counters."""
import copy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from dsh_prefs import comparison_cache as cache, llm, prefs


class UpstreamError(Exception):
    def __init__(self,status):self.http_status=status


class ComparisonCacheTests(unittest.TestCase):
    def setUp(self):
        self.folder=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(prefs,'DB',self.folder/'preferences.sqlite3'))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.spec=dict(id='synthetic-profile',model='qwen3.8-flash',
            base_url='https://example.invalid/v1',credential='synthetic',cache_mode='explicit')
        self.existing=[dict(id='reference-b',text='交付时附复现步骤。',scope='通用'),
                       dict(id='reference-a',text='报告使用纯文本。',scope='通用')]
        self.proposals=[dict(id='proposal-0',text='交付时附复现步骤。',scope='通用')]
        self.request=cache.payload(llm.COMPARISON_SYSTEM,self.proposals,self.existing,llm.MODEL)

    def reply(self,read=0,written=0):
        return dict(usage=dict(prompt_tokens=1500,completion_tokens=21,
             prompt_tokens_details=dict(cached_tokens=read,cache_creation_input_tokens=written)))

    def test_fixed_reference_message_unchanged_when_candidates_change(self):
        other=cache.payload(llm.COMPARISON_SYSTEM,[dict(self.proposals[0],id='proposal-1')],list(reversed(self.existing)),llm.MODEL)
        self.assertEqual(self.request['messages'][:2],other['messages'][:2])
        self.assertNotEqual(self.request['messages'][2],other['messages'][2])
        self.assertIn(cache.OWNER,self.request['messages'][0]['content'])
        self.assertEqual(json.loads(self.request['messages'][1]['content'])['existing'][0]['id'],'reference-a')

    def test_status_excludes_expired_days_even_without_new_writes(self):
        cache.record(cache.identity(self.spec),'implicit',self.reply(read=1400),time.monotonic())
        with cache._db() as db:db.execute("UPDATE usage_daily SET day='2000-01-01'")
        self.assertEqual(cache.status()['requests'],0)

    def test_explicit_marker_is_at_end_of_stable_message_only(self):
        saved=copy.deepcopy(self.request);call=Mock(return_value=self.reply(written=1400))
        cache.send(self.spec,self.request,call)
        data=call.call_args.args[0];messages=data['messages']
        self.assertEqual(messages[1]['content'][0]['cache_control'],{'type':'ephemeral'})
        self.assertEqual(messages[1]['content'][0]['text'],saved['messages'][1]['content'])
        self.assertEqual(messages[2],saved['messages'][2]);self.assertEqual(self.request,saved)
        status=cache.status()
        self.assertEqual((status['inputTokens'],status['cacheCreatedTokens'],status['cachedTokens'],status['uncachedTokens']),(1500,1400,0,100))

    def test_unknown_auto_implicit_and_disabled_do_not_get_markers(self):
        for changes in (dict(model='other-model',cache_mode='auto'),dict(cache_mode='implicit'),
                        dict(cache_mode='disabled'),dict(base_url='http://example.invalid/v1')):
            with self.subTest(changes=changes):
                call=Mock(return_value=self.reply(read=1024));cache.send(dict(self.spec,**changes),self.request,call)
                self.assertEqual(call.call_args.args[0],self.request)

    def test_verified_auto_and_explicit_support_other_models_and_interfaces(self):
        for spec in (dict(self.spec,model='another-model'),dict(self.spec,cache_mode='auto',cache_capability='verified')):
            call=Mock(return_value=self.reply(read=1400));cache.send(spec,self.request,call)
            self.assertIsInstance(call.call_args.args[0]['messages'][1]['content'],list)

    def test_deepseek_and_anthropic_usage_are_normalized(self):
        deepseek=dict(usage=dict(prompt_tokens=1500,prompt_cache_hit_tokens=1400,prompt_cache_miss_tokens=100,completion_tokens=21))
        self.assertEqual(cache.usage(deepseek),(1500,1400,0,21,0))
        native=dict(usage=dict(input_tokens=100,cache_read_input_tokens=1400,cache_creation_input_tokens=300,output_tokens=21))
        self.assertEqual(cache.usage(native),(1800,1400,300,21,0))
        details=dict(usage=dict(input_tokens=1500,input_tokens_details=dict(cached_tokens=1400),output_tokens=21))
        self.assertEqual(cache.usage(details),(1500,1400,0,21,0))

    def test_empty_reference_list_has_no_explicit_cache(self):
        call=Mock(return_value=self.reply())
        request=cache.payload(llm.COMPARISON_SYSTEM,self.proposals,[],llm.MODEL)
        cache.send(self.spec,request,call);self.assertEqual(call.call_args.args[0],request)

    def test_rejected_marker_falls_back_once_and_disables_it_per_profile(self):
        call=Mock(side_effect=[UpstreamError(400),self.reply(read=1024)])
        cache.send(self.spec,self.request,call)
        self.assertEqual(call.call_count,2);self.assertEqual(call.call_args.args[0],self.request)
        second=Mock(return_value=self.reply());cache.send(self.spec,self.request,second)
        self.assertEqual(second.call_args.args[0],self.request)
        changed=Mock(return_value=self.reply());cache.send(dict(self.spec,id='another-profile'),self.request,changed)
        self.assertIsInstance(changed.call_args.args[0]['messages'][1]['content'],list)
        self.assertEqual(cache.status()['errors'],1)

    def test_no_fallback_or_bypass_for_rate_auth_timeout_and_server_errors(self):
        for code in (401,403,429,500,503,504):
            with self.subTest(code=code):
                exc=UpstreamError(code);call=Mock(side_effect=exc)
                with self.assertRaises(UpstreamError) as caught:cache.send(self.spec,self.request,call)
                self.assertIs(caught.exception,exc);self.assertEqual(call.call_count,1)

    def test_fallback_failure_is_not_swallowed(self):
        call=Mock(side_effect=[UpstreamError(422),UpstreamError(429)])
        with self.assertRaises(UpstreamError) as caught:cache.send(self.spec,self.request,call)
        self.assertEqual(caught.exception.http_status,429);self.assertEqual(call.call_count,2)

    def test_cache_read_write_stats_are_not_double_counted(self):
        start=time.monotonic();key=cache.identity(self.spec)
        for read,write in ((0,1400),(1400,0),(1400,0)):cache.record(key,'explicit',self.reply(read,write),start)
        status=cache.status()
        self.assertEqual((status['requests'],status['inputTokens'],status['cachedTokens'],status['cacheCreatedTokens'],status['uncachedTokens']),
                         (3,4500,2800,1400,300))
        self.assertEqual(status['hitRate'],round(2800/4500,6))

    def test_missing_or_malformed_usage_is_not_reported_as_a_known_zero(self):
        for reply in ({},dict(usage=dict(prompt_tokens=True,completion_tokens=-4)),
                      dict(usage=dict(prompt_tokens=5,completion_tokens=1,prompt_tokens_details=dict(cached_tokens=99)))):
            cache.record(cache.identity(self.spec),'implicit',reply,time.monotonic())
        result=cache.status();self.assertEqual(result['missingUsageRequests'],3);self.assertIsNone(result['hitRate'])

    def test_only_counters_and_fingerprints_persist_and_status_is_read_only(self):
        self.assertEqual(cache.status()['requests'],0)
        self.assertFalse((self.folder/'comparison-cache.sqlite3').exists())
        cache.send(self.spec,self.request,Mock(return_value=self.reply(read=1400)))
        self.assertFalse(prefs.DB.exists())
        raw=(self.folder/'comparison-cache.sqlite3').read_bytes()
        for secret in (self.spec['base_url'],self.spec['id'],self.existing[0]['text']):self.assertNotIn(secret.encode(),raw)

    def test_statistics_failure_never_prevents_the_model_request(self):
        with patch.object(cache,'_db',side_effect=sqlite3.OperationalError('synthetic')):
            call=Mock(return_value=self.reply());self.assertEqual(cache.send(self.spec,self.request,call),self.reply())
            self.assertEqual(call.call_count,1)

    def test_selected_model_adapter_only_caches_comparison(self):
        self.enterContext(patch('dsh_prefs.settings.model_settings',return_value=Path(__file__)))
        response=self.reply(read=1400)
        fake=SimpleNamespace(selected=Mock(return_value=self.spec),post=Mock(return_value=response))
        with patch('importlib.util.spec_from_file_location',return_value=SimpleNamespace(loader=Mock())),patch('importlib.util.module_from_spec',return_value=fake):
            self.assertEqual(llm._post(self.request),response)
            self.assertIsInstance(fake.post.call_args.args[1]['messages'][1]['content'],list)
            llm._post(dict(messages=[dict(role='system',content=llm.SYSTEM),dict(role='user',content='synthetic')]))
            self.assertIsInstance(fake.post.call_args.args[1]['messages'][1]['content'],str)

    def test_changed_owner_has_a_distinct_prefix_and_compatibility_key(self):
        key=cache.identity(self.spec)
        with patch.object(cache,'OWNER','other-owner'):
            self.assertNotEqual(cache.identity(self.spec),key)
            other=cache.payload(llm.COMPARISON_SYSTEM,self.proposals,self.existing,llm.MODEL)
            self.assertNotEqual(other['messages'][0],self.request['messages'][0])

    def test_expired_incompatibility_block_retries_explicit_mode(self):
        key=cache.identity(self.spec);cache.block(key)
        with cache._db() as db:db.execute('UPDATE compatibility SET blocked_until=0')
        call=Mock(return_value=self.reply());cache.send(self.spec,self.request,call)
        self.assertIsInstance(call.call_args.args[0]['messages'][1]['content'],list)

    def test_concurrent_counter_writes_preserve_totals(self):
        from concurrent.futures import ThreadPoolExecutor
        key=cache.identity(self.spec)
        with cache._db():pass
        def write(_):cache.record(key,'explicit',self.reply(1400),time.monotonic())
        with ThreadPoolExecutor(max_workers=4) as executor:list(executor.map(write,range(24)))
        self.assertEqual(cache.status()['requests'],24)
        self.assertEqual(cache.status()['cachedTokens'],24*1400)


if __name__=='__main__':unittest.main()
