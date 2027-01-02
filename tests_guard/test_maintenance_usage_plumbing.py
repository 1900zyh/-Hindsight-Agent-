"""Installed Hindsight tracing plumbing, synthetic events, no providers or engine.

Each case uses a fresh interpreter to own its sole ModelCallRecorder and global
operation sink. The candidate adapter receives real installed ModelCall and
OperationRun objects created by that plumbing. Event contents and token values
are synthetic and establish no real provider usage or billing claim.
"""
from pathlib import Path
import json
import os
import subprocess
import sys
import unittest


REPOSITORY = Path(__file__).resolve().parents[1]
SCRIPT = r'''import asyncio
from dataclasses import asdict
import json
import sys
sys.path.insert(0,sys.argv[1])
from memory_guard.async_maintenance import UsageCapture
from memory_guard.maintenance_usage import MaintenanceUsageExtension,capture_engine_usage
from hindsight_api.extensions.model_call import ModelCallRecorder
from hindsight_api.operation_runs import timed_operation as operation_run,set_sink as set_operation_sink,current_operation_id
from hindsight_api.schema_context import _current_bank_id,_current_schema,get_current_bank_id
from hindsight_api.engine.llm_trace import new_trace_context,set_trace_context,reset_trace_context
from hindsight_api.tracing import register_span_recorder,unregister_span_recorder,get_span_recorder

class Extension(MaintenanceUsageExtension):
    def __init__(self):
        super().__init__({})
        self.calls=[]
        self.runs=[]
    def record(self,call):
        self.calls.append(dict(id=call.id,operation_id=call.operation_id,bank=call.bank_id,
            tenant=call.tenant,input=call.input_tokens,output=call.output_tokens,
            thoughts=call.thoughts_tokens,cached=call.cached_input_tokens,success=call.success))
        super().record(call)
    def record_operation(self,run):
        self.runs.append(dict(id=run.id,parent_id=run.parent_id,bank=run.bank_id,
            count=run.model_calls,input=run.input_tokens,output=run.output_tokens,success=run.success))
        super().record_operation(run)

def event(i=10,o=2,t=1,c=3,*,error=None,scope='reflect'):
    assert current_operation_id() is not None
    get_span_recorder().record_llm_call(provider='synthetic-provider',model='synthetic-model',
        scope=scope,messages=[dict(role='user',content='PRIVATE_SYNTHETIC_PROMPT_57')],
        response_content='PRIVATE_SYNTHETIC_RESPONSE_57',input_tokens=i,output_tokens=o,
        cached_tokens=c,thoughts_tokens=t,duration=0.001,error=error)

ext=Extension()
recorder=ModelCallRecorder(ext)
# This child owns an empty plumbing registry. No MemoryEngine is constructed.
assert get_span_recorder()._recorders == []
register_span_recorder(recorder)
set_operation_sink(ext.record_operation)
bank_token=_current_bank_id.set('synthetic-bank')
schema_token=_current_schema.set('synthetic-tenant')
capture=UsageCapture('synthetic-ticket','synthetic-bank')
case=sys.argv[2]
result={}
try:
    assert current_operation_id() is None and get_current_bank_id()=='synthetic-bank'
    if case=='rewrites':
        with capture_engine_usage(capture):
            with operation_run('mental_model_refresh','synthetic-bank'):
                outer=current_operation_id()
                # First draft has a failed billed attempt and then an answer.
                with operation_run('reflect','synthetic-bank'):
                    event(4,1,2,0,error=ValueError('PRIVATE_SYNTHETIC_ERROR_57'))
                    event(10,2,1,3)
                # Candidate rejection makes a second independent reflect run.
                with operation_run('reflect','synthetic-bank'):
                    event(8,3,0,2)
        assert capture.total()==31
        assert len(capture.calls)==3 and len(ext.calls)==3 and len(ext.runs)==3
        assert sorted(run['count'] for run in ext.runs)==[0,1,2]
        assert sum(run['count'] for run in ext.runs)==3
        assert sum(run['input'] for run in ext.runs)==22
        assert sum(run['output'] for run in ext.runs)==9
        assert len([r for r in ext.runs if r['parent_id']==outer])==2
        assert [call['success'] for call in ext.calls]==[False,True,True]
        assert all(call['bank']=='synthetic-bank' and call['tenant']=='synthetic-tenant' for call in ext.calls)
        assert len({call['operation_id'] for call in ext.calls})==2
        assert all(call['operation_id'] in capture.operations for call in ext.calls)
        saved=json.dumps(asdict(capture),sort_keys=True)
        assert all(secret not in saved for secret in ('PRIVATE_SYNTHETIC_PROMPT_57','PRIVATE_SYNTHETIC_RESPONSE_57','PRIVATE_SYNTHETIC_ERROR_57'))
        result=dict(total=capture.total(),model_calls=len(capture.calls),run_counts=sorted(r['count'] for r in ext.runs))
    elif case=='unknown_zero':
        with capture_engine_usage(capture):
            with operation_run('mental_model_refresh','synthetic-bank'):
                event(0,0,0,0,error=TimeoutError('synthetic timeout with no response'))
        assert capture.invalid and len(capture.calls)==1 and not capture.no_calls
        try:capture.total()
        except ValueError:pass
        else:raise AssertionError('unreported zero usage became free')
        assert ext.runs[0]['count']==1
        result=dict(unknown_usage_rejected=True,observed_calls=1)
    elif case=='default_unknown_zero':
        with capture_engine_usage(capture):
            with operation_run('mental_model_refresh','synthetic-bank'):
                # Actual plumbing defaults normalize absent usage to zero.
                get_span_recorder().record_llm_call(provider='synthetic-provider',model='synthetic-model',
                    scope='reflect',messages=[],response_content=None,duration=0.0,error=TimeoutError())
        assert capture.invalid and len(capture.calls)==1
        try:capture.total()
        except ValueError:pass
        else:raise AssertionError('missing usage accepted')
        result=dict(default_missing_usage_rejected=True)
    elif case=='no_model_calls':
        with capture_engine_usage(capture):
            with operation_run('mental_model_refresh','synthetic-bank'):pass
        assert not capture.invalid and capture.no_calls and capture.total()==0
        assert ext.runs[0]['count']==0 and not ext.calls
        result=dict(complete_observed_no_call_tree=True,total=capture.total())
    elif case=='wrong_bank':
        with capture_engine_usage(capture):
            with operation_run('mental_model_refresh','other-bank'):
                tok=_current_bank_id.set('other-bank')
                try:event()
                finally:_current_bank_id.reset(tok)
        assert capture.invalid
        try:capture.total()
        except ValueError:pass
        else:raise AssertionError('foreign-bank usage accepted')
        assert not capture.calls
        result=dict(foreign_bank_rejected=True)
    elif case=='trace_bank_wins':
        trace_token=set_trace_context(new_trace_context('other-bank','reflect',None))
        try:
            with capture_engine_usage(capture):
                with operation_run('mental_model_refresh','synthetic-bank'):event()
        finally:reset_trace_context(trace_token)
        assert ext.calls[0]['bank']=='other-bank' and capture.invalid
        result=dict(trace_bank_checked=True)
    elif case=='failure_operation':
        try:
            with capture_engine_usage(capture):
                with operation_run('mental_model_refresh','synthetic-bank'):
                    event(6,2,1,0,error=ValueError('synthetic billed parse failure'))
                    raise RuntimeError('synthetic refresh failed after model response')
        except RuntimeError:pass
        assert capture.total()==9 and ext.runs[0]['success'] is False
        assert ext.runs[0]['count']==1 and not ext.calls[0]['success']
        result=dict(failed_operation_charged=9,model_calls=1)
    elif case=='child_async_context':
        async def main():
            with capture_engine_usage(capture):
                with operation_run('mental_model_refresh','synthetic-bank'):
                    async def child():
                        with operation_run('reflect','synthetic-bank'):
                            await asyncio.sleep(0)
                            assert get_current_bank_id()=='synthetic-bank'
                            event(3,1,1,0)
                    await asyncio.gather(child(),child())
        asyncio.run(main())
        assert capture.total()==10 and len(capture.calls)==2
        assert sorted(run['count'] for run in ext.runs)==[0,1,1]
        result=dict(inherited_capture=True,total=10,run_counts=[0,1,1])
    elif case=='unclosed_child_run':
        # A ModelCall attributed to an outer run whose completion was not
        # observed before capture closes cannot settle a partial receipt.
        with operation_run('mental_model_refresh','synthetic-bank'):
            with capture_engine_usage(capture):event()
        assert capture.invalid
        try:capture.total()
        except ValueError:pass
        else:raise AssertionError('partial operation tree settled')
        result=dict(partial_tree_rejected=True)
    else:raise AssertionError(case)
    assert current_operation_id() is None
finally:
    set_operation_sink(None)
    unregister_span_recorder(recorder)
    _current_bank_id.reset(bank_token)
    _current_schema.reset(schema_token)
assert get_span_recorder()._recorders==[] and current_operation_id() is None
print(json.dumps(dict(case=case,synthetic_events=True,provider_calls=0,engine_constructed=False,
    installed_model_call_recorder=True,restored_owned_globals=True,result=result),sort_keys=True))
'''


class UsagePlumbingTests(unittest.TestCase):
    def run_case(self,case):
        keep={'SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','TEMP','TMP','HOME','USERPROFILE','APPDATA','LOCALAPPDATA', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
        env={k:v for k,v in os.environ.items() if k.upper() in keep}
        env.update(PYTHON_DOTENV_DISABLED='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
        run=subprocess.run([sys.executable,'-I','-B','-X','utf8','-c',SCRIPT,str(REPOSITORY),case],
            cwd=REPOSITORY,env=env,capture_output=True,text=True,encoding='utf8',timeout=30,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.assertEqual(run.returncode,0,run.stderr+'\n'+run.stdout)
        rows=[json.loads(line) for line in run.stdout.splitlines() if line.startswith('{')]
        self.assertEqual(len(rows),1,run.stdout)
        self.assertIs(rows[0]['synthetic_events'],True)
        self.assertEqual(rows[0]['provider_calls'],0)
        self.assertIs(rows[0]['restored_owned_globals'],True)
        return rows[0]

    def test_unique_recorder_two_reflect_drafts_and_billed_failed_attempt_total_once(self):
        row=self.run_case('rewrites')
        self.assertEqual(row['result'],dict(total=31,model_calls=3,run_counts=[0,1,2]))

    def test_explicit_unknown_zero_call_never_settles_free(self):
        self.run_case('unknown_zero')

    def test_missing_usage_plumbing_defaults_are_rejected(self):
        self.run_case('default_unknown_zero')

    def test_complete_no_call_operation_is_observed_zero_cost(self):
        self.run_case('no_model_calls')

    def test_current_bank_and_operation_bank_must_match_capture(self):
        self.run_case('wrong_bank')

    def test_trace_context_bank_override_is_not_hidden_by_current_bank(self):
        self.run_case('trace_bank_wins')

    def test_failed_refresh_operation_still_charges_observed_attempt(self):
        self.run_case('failure_operation')

    def test_async_child_runs_inherit_one_capture_without_double_count(self):
        self.run_case('child_async_context')

    def test_capture_exiting_before_operation_completion_cannot_settle(self):
        self.run_case('unclosed_child_run')


if __name__=='__main__':
    unittest.main(verbosity=2)
