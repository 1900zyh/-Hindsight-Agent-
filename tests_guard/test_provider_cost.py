"""Authored provider usage and SQL receipts. No model, API or database."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memory_guard.ledger import fingerprint
from tests_guard import provider_cost as cost

IDENTITY=dict(provider='synthetic',model='fixture',revision=None,version_pinning='unfixed')
COLLECTOR=dict(name='cost-unit',version='1')
SETTINGS=dict(max_completion_tokens=502,temperature=0)
CHECKS=('independent_source_resolve','independent_page_readback','sql_content_timestamp_references',
        'canonical_page_verify','zero_pending','history_write_count','actual_hook_count','correction_first_answer','budget_settlement')

def reply(answer='7',*,usage=None,finish='stop',complete=True):
    if usage is None:usage=dict(prompt_tokens=17,completion_tokens=3,total_tokens=20)
    return dict(status='answered',answer=answer,raw_response=dict(synthetic=True,text=answer),
                provider_request_id='fixture',finish=dict(reason=finish,complete=complete),usage=usage)

class ProviderCostTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.home=Path(tmp.name);self.path=self.home/'cost.json'
        self.source={'fixture.py':'a'*64};self.source_digest=fingerprint(self.source)
    def capture(self,callback):
        item=cost.CostCapture(self.source,IDENTITY,COLLECTOR,SETTINGS,callback,self.path,
                              check_source=lambda:self.source_digest,simulated=True)
        self.addCleanup(item.close);return item
    def build(self,callback=None,omit=(),fail_arm=None):
        def provider(payload):
            data=json.loads(payload['messages'][-1]['content'])
            with self.path.with_suffix('.attempts.jsonl').open(encoding='utf8')as f:
                events=[json.loads(line)for line in f]
            self.assertEqual(events[-1]['event'],'request')
            self.assertEqual(set(payload),{'provider_identity','settings','messages'})
            return callback(payload)if callback else reply('7'if data['stage']=='first'else'driver / version = '+data['value'])
        capture=self.capture(provider);arms=[]
        for batch,arm in cost.ARMS:
            selected=[]
            for b,a,stage,at in cost.CALLS:
                if (b,a)!=(batch,arm)or(b,a,stage,at)in omit:continue
                data=dict(stage=stage,value='6'if at==0 else'7')
                selected.append(capture.invoke(batch,arm,stage,at,[dict(role='user',content=json.dumps(data))],
                    injected=['source-'+str(at)],retrieved=['source-'+str(at)],revision=at//2+1))
            writes=3 if arm=='A'else 2
            events=[]
            for at in(0,2,4):
                event=dict(at=at,revision=at//2+1,due=at+(5 if arm=='B'and at!=2 else 0),
                    state='superseded'if arm=='B'and at==0 else'verified')
                if event['state']=='verified':event.update(virtual_wait_ms=5000 if arm=='B'and at==4 else 0,
                    sql_step_wall_ms=1.0,combined_ms=5001 if arm=='B'and at==4 else 1,
                    readback=dict(content='driver / version = '+('6'if at==0 else'7'),references=['a','b']if at==4 else['a']))
                events.append(event)
            charged=sum(r['response']['usage']['total_tokens']for r in selected if r['request']['stage']=='refresh'and r['response']['usage'])
            arms.append(dict(batch=batch,arm=arm,calls=[r['digest']for r in selected],events=events,
                passed=(batch,arm)!=fail_arm,error_type='SyntheticFailure'if(batch,arm)==fail_arm else None,
                checks={name:True for name in CHECKS},database=batch+arm,bank=batch+arm,
                maintenance=dict(charged=charged,requests=writes,uncertain=0),persisted_writes=writes,hook_calls=writes,pending=0))
        return capture.finish(arms)
    def test_real_usage_replaces_fictional12_without_modifying_old_test(self):
        value=self.build();summary=value['summary']
        self.assertTrue(summary['passed']);self.assertTrue(value['plan']['simulated'])
        self.assertEqual(summary['planned_calls'],14);self.assertEqual(summary['attempted_calls'],14)
        self.assertEqual(summary['usage']['total'],280)
        self.assertEqual(summary['policies']['A']['total_tokens'],160)
        self.assertEqual(summary['policies']['B']['total_tokens'],120)
        self.assertEqual(summary['policies']['A']['tokens_per_correct'],80)
        self.assertEqual(summary['policies']['B']['tokens_per_correct'],60)
        self.assertIsNone(summary['price']);self.assertIsNone(summary['provider_bill']);self.assertIsNone(summary['monetary_savings'])
        self.assertIsNone(summary['usage']['cached']);self.assertIsNone(summary['usage']['reasoning'])
        self.assertEqual(cost.read_cost(self.path),summary)
    def test_unfixed_provider_is_explicit_and_no_local_model_artifact_required(self):
        value=self.build();plan=value['plan']
        self.assertEqual(plan['provider_identity']['version_pinning'],'unfixed')
        self.assertNotIn('model_sha256',plan);self.assertNotIn('runner_sha256',plan)
    def test_first_answer_and_refresh_usage_are_both_counted_but_settle_separately(self):
        value=self.build()
        self.assertEqual([r['maintenance']['charged']for r in value['arms']],[60,40,40,60])
        self.assertEqual(value['summary']['usage']['total'],280)
        self.assertEqual(sum(r['maintenance']['charged']for r in value['arms']),200)
    def test_original_source_hash_and_callback_mutation_latch_capture(self):
        def provider(payload):payload['messages'][0]['content']='changed';return reply()
        capture=self.capture(provider)
        with self.assertRaises(ValueError):capture.invoke('AB','A','refresh',0,[dict(role='user',content='original')],injected=[],retrieved=[],revision=1)
        with self.assertRaises(ValueError):capture.finish([])
        self.assertFalse(self.path.exists())
    def test_source_changes_after_callback_are_saved_and_block_finish(self):
        def provider(payload):self.source_digest='b'*64;return reply()
        capture=self.capture(provider)
        with self.assertRaises(ValueError):capture.invoke('AB','A','refresh',0,[dict(role='user',content='original')],injected=[],retrieved=[],revision=1)
        self.source_digest=fingerprint(self.source)
        with self.assertRaises(ValueError):capture.finish([])
    def test_timeout_and_truncation_remain_failure_without_shrinking_denominator(self):
        count=0
        def provider(payload):
            nonlocal count
            count+=1
            if count==1:raise TimeoutError('PRIVATE')
            return reply(finish='max_completion_tokens',complete=True)
        value=self.build(callback=provider)
        self.assertFalse(value['summary']['passed']);self.assertEqual(value['summary']['planned_calls'],14)
        self.assertEqual(value['attempts'][0]['response']['status'],'timeout')
        self.assertTrue(all(r['response']['status']=='incomplete'for r in value['attempts'][1:]))
        self.assertNotIn('PRIVATE',self.path.read_text(encoding='utf8'));self.assertEqual(cost.read_cost(self.path),value['summary'])
    def test_missing_call_keeps14_planned_and_case_failed(self):
        value=self.build(omit=(cost.CALLS[-1],))
        self.assertFalse(value['summary']['passed']);self.assertEqual(value['summary']['attempted_calls'],13)
        self.assertEqual(value['summary']['missing_calls'],[list(cost.CALLS[-1])])
    def test_engine_failure_is_not_converted_to_pass(self):
        value=self.build(fail_arm=('AB','A'))
        self.assertFalse(value['summary']['passed']);self.assertFalse(value['summary']['arms'][0]['passed'])
        self.assertTrue(all(r['passed']for r in value['summary']['arms'][1:]))
    def test_unknown_invalid_and_bool_usage_cannot_settle(self):
        for usage in(None,{},dict(prompt_tokens=True,completion_tokens=1,total_tokens=2),
                     dict(prompt_tokens=1,completion_tokens=1,total_tokens=3)):
            with self.subTest(usage=usage),self.assertRaises(ValueError):cost.numeric_usage(usage)
    def test_wrong_settlement_readback_virtual_clock_and_shared_database_rejected(self):
        value=self.build()
        changes=[lambda v:v['arms'][0]['maintenance'].update(charged=36),
            lambda v:v['arms'][0]['events'][1]['readback'].update(content='driver / version = 6'),
            lambda v:v['arms'][1]['events'][-1].update(virtual_wait_ms=0),
            lambda v:v['arms'][1].update(database=v['arms'][0]['database']),
            lambda v:v['arms'][0].update(hook_calls=0),lambda v:v['arms'][0].update(calls=[])]
        for change in changes:
            altered=deepcopy(value);change(altered)
            with self.subTest(change=change),self.assertRaises(ValueError):cost.summarize(altered['plan'],altered['attempts'],altered['arms'])
    def test_saved_response_and_plan_tampering_or_pending_journal_are_rejected(self):
        value=self.build()
        altered=deepcopy(value);altered['summary']['policies']['A']['total_tokens']=1
        altered['digest']=fingerprint({k:v for k,v in altered.items()if k!='digest'})
        self.path.write_text(json.dumps(altered),encoding='utf8')
        with self.assertRaises(ValueError):cost.read_cost(self.path)
        self.path.write_text(json.dumps(value),encoding='utf8')
        with self.path.with_suffix('.attempts.jsonl').open('a',encoding='utf8')as f:f.write(json.dumps(dict(event='request'))+chr(10))
        with self.assertRaises(ValueError):cost.read_cost(self.path)
    def test_no_overwrite_or_duplicate_stage(self):
        value=self.build();before=self.path.read_bytes()
        with self.assertRaises(FileExistsError):self.capture(lambda payload:reply())
        self.assertEqual(self.path.read_bytes(),before)
    def test_missing_numeric_usage_has_unknown_total_and_no_cost_success(self):
        value=self.build(callback=lambda payload:dict(reply(),usage=None))
        self.assertFalse(value['summary']['passed'])
        self.assertIsNone(value['summary']['usage']['total'])
        self.assertEqual(value['summary']['planned_calls'],14)
        self.assertEqual(cost.read_cost(self.path),value['summary'])
    def test_single_refresh_above_reserved_budget_cannot_be_marked_success(self):
        def provider(payload):
            data=json.loads(payload['messages'][-1]['content'])
            answer='7'if data['stage']=='first'else'driver / version = '+data['value']
            return reply(answer,usage=dict(prompt_tokens=1100,completion_tokens=1,total_tokens=1101))
        with self.assertRaises(ValueError):self.build(callback=provider)

if __name__=='__main__':unittest.main(verbosity=2)
