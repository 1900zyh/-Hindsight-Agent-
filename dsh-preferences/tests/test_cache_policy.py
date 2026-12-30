"""Profile-bound strategies and explicit synthetic probes, never real memory or credentials."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('cache_policy_settings',ROOT/'model_settings/llm_settings.py')
settings=importlib.util.module_from_spec(spec);spec.loader.exec_module(settings)


class CachePolicyTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(settings,'credential',return_value='synthetic-key'))
        self.enterContext(patch('socket.socket',side_effect=AssertionError('network disabled')))
        self.a='custom-a';self.b='custom-b'
        state=settings.load(self.root)
        for identity,model in ((self.a,'model-a'),(self.b,'model-b')):
            state['profiles'][identity]=dict(label=model,model=model,base_url='https://example.invalid/v1',credential='new',thinking=False,max_tokens=4096)
        state['preferences']=self.a
        settings.atomic(settings.state_path(self.root),state)

    def state(self):return settings.load(self.root)

    def save(self,profile,mode):
        return settings.save(dict(action='save',target='global',scope='cache',profile=profile,cache_mode=mode,
                                  revision=self.state()['revision']),self.root)

    def probe(self,profile=None):
        return settings.test_profile(dict(action='test',target='global',kind='cache',profile=profile or self.a,
                                         revision=self.state()['revision']),self.root)

    def reply(self,read=0,write=0,text='OK'):
        return dict(choices=[dict(finish_reason='stop',message=dict(content=text))],usage=dict(prompt_tokens=1500,
            completion_tokens=1,prompt_tokens_details=dict(cached_tokens=read,cache_creation_input_tokens=write)))

    def test_old_profiles_default_to_auto_without_sending_new_parameters(self):
        selected=settings.selected(None,'preferences',self.root)
        self.assertEqual((selected['cache_mode'],selected['cache_effective'],selected['cache_capability']),('auto','implicit','untested'))

    def test_profile_policy_follows_switch_and_keeps_other_scopes(self):
        before=copy.deepcopy(self.state())
        self.save(self.a,'explicit');self.save(self.b,'disabled')
        self.assertEqual(settings.selected(None,'preferences',self.root)['cache_effective'],'explicit')
        state=self.state();state['preferences']=self.b;settings.atomic(settings.state_path(self.root),state)
        self.assertEqual(settings.selected(None,'preferences',self.root)['cache_effective'],'disabled')
        self.assertEqual(self.state()['project_models'],before['project_models'])
        self.assertEqual(self.state()['profiles'],before['profiles'])

    def test_all_modes_persist_without_upstream_calls(self):
        with patch.object(settings,'post',side_effect=AssertionError('save must not call upstream')):
            for mode in settings.CACHE_MODES:
                result=self.save(self.a,mode)
                row=next(p for p in result['profiles'] if p['id']==self.a)
                self.assertEqual(row['cache_mode'],mode)

    def test_invalid_or_stale_write_preserves_configuration(self):
        before=settings.state_path(self.root).read_bytes()
        for changes in (dict(cache_mode='invalid'),dict(profile='missing'),dict(revision='stale'),dict(extra='invalid')):
            request=dict(action='save',target='global',scope='cache',profile=self.a,cache_mode='explicit',revision=self.state()['revision'])
            request.update(changes)
            with self.assertRaises(settings.SettingsError):settings.save(request,self.root)
            self.assertEqual(settings.state_path(self.root).read_bytes(),before)

    def test_successful_probe_verifies_actual_write_then_read(self):
        post=Mock(side_effect=[self.reply(write=1400),self.reply(read=1400)])
        with patch.object(settings,'post',post):result=self.probe()
        self.assertEqual((result['cache_test']['result'],post.call_count),('verified',2))
        self.assertEqual(settings.selected(None,'preferences',self.root)['cache_effective'],'explicit')
        payloads=[call.args[1] for call in post.call_args_list]
        self.assertEqual(payloads[0]['messages'][:2],payloads[1]['messages'][:2])
        self.assertNotEqual(payloads[0]['messages'][2],payloads[1]['messages'][2])
        self.assertEqual(payloads[0]['messages'][1]['content'][0]['cache_control'],dict(type='ephemeral'))
        state=self.state();cap=state['cache_capabilities'][self.a]
        self.assertEqual(set(cap),{'signature','result','protocol','observed_at'})
        self.assertNotIn('synthetic-key',json.dumps(result))

    def test_accepted_but_ignored_markers_remain_unconfirmed(self):
        for responses in ([self.reply(),self.reply(read=1400)],[self.reply(write=1400),self.reply(write=1400)],
                          [self.reply(write=1400,text='wrong'),self.reply(read=1400)]):
            with patch.object(settings,'post',side_effect=responses):result=self.probe()
            self.assertEqual(result['cache_test']['result'],'unconfirmed')
            self.assertEqual(settings.selected(None,'preferences',self.root)['cache_effective'],'implicit')

    def test_unknown_token_fields_do_not_prove_support(self):
        reply=self.reply();reply.pop('usage')
        with patch.object(settings,'post',return_value=reply):result=self.probe()
        self.assertEqual(result['cache_test']['result'],'unconfirmed')

    def test_only_parameter_rejection_marks_protocol_unsupported(self):
        with patch.object(settings,'post',side_effect=settings.SettingsError('http_error',http_status=400)) as post:
            result=self.probe()
        self.assertEqual((result['cache_test']['result'],post.call_count),('unsupported',1))
        before=settings.state_path(self.root).read_bytes()
        with patch.object(settings,'post',side_effect=settings.SettingsError('rate_limit',http_status=429)) as post:
            with self.assertRaises(settings.SettingsError):self.probe()
        self.assertEqual(post.call_count,1);self.assertEqual(settings.state_path(self.root).read_bytes(),before)

    def test_model_or_endpoint_change_invalidates_old_verification(self):
        with patch.object(settings,'post',side_effect=[self.reply(write=1400),self.reply(read=1400)]):self.probe()
        state=self.state();state['profiles'][self.a]['model']='new-version';settings.atomic(settings.state_path(self.root),state)
        row=settings.selected(None,'preferences',self.root)
        self.assertEqual((row['cache_effective'],row['cache_capability']),('implicit','untested'))

    def test_capability_cannot_be_reused_for_a_different_protocol(self):
        with patch.object(settings,'post',side_effect=[self.reply(write=1400),self.reply(read=1400)]):self.probe()
        state=self.state();state['cache_capabilities'][self.a]['protocol']='another-protocol'
        settings.atomic(settings.state_path(self.root),state)
        row=settings.selected(None,'preferences',self.root)
        self.assertEqual((row['cache_effective'],row['cache_capability']),('implicit','untested'))

    def test_probe_cannot_overwrite_concurrent_selection(self):
        def response(*args,**kwargs):
            state=self.state();state['revision']='concurrent';state['preferences']=self.b
            settings.atomic(settings.state_path(self.root),state)
            return self.reply(write=1400)
        with patch.object(settings,'post',side_effect=response):
            with self.assertRaisesRegex(settings.SettingsError,'conflict'):self.probe()
        self.assertEqual(self.state()['preferences'],self.b)
        self.assertNotIn('cache_capabilities',self.state())

    def test_default_and_multi_provider_usage_shapes(self):
        cases=[(dict(usage=dict(prompt_tokens=1000,completion_tokens=1,prompt_cache_hit_tokens=700,prompt_cache_miss_tokens=300)),1000,700),
               (dict(usage=dict(input_tokens=100,output_tokens=1,cache_read_input_tokens=700,cache_creation_input_tokens=200)),1000,700),
               (dict(usage=dict(input_tokens=1000,output_tokens=1,input_tokens_details=dict(cached_tokens=700))),1000,700)]
        for reply,total,read in cases:
            result=settings.cache_usage(reply)
            self.assertTrue(result['known']);self.assertEqual((result['input_tokens'],result['cached_tokens']),(total,read))


if __name__=='__main__':unittest.main()
