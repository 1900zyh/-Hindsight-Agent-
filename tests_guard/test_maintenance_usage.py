"""Synthetic typed records exercise the actual installed extension contract."""
from datetime import datetime,timezone
import unittest
from memory_guard.async_maintenance import UsageCapture
from memory_guard.maintenance_usage import MaintenanceUsageExtension,capture_engine_usage
from hindsight_api.extensions.model_call import ModelCall,OperationRun

def call(id='call',op='reflect',bank='fixed',n=4,failed=False):
 now=datetime.now(timezone.utc)
 return ModelCall(id=id,started_at=now,ended_at=now,duration_ms=1,tenant='public',bank_id=bank,
 operation='reflect',trace_id='trace',operation_id=op,scope='reflect',call_type='chat',provider='synthetic',model='fixture',
 served_by=None,success=not failed,error='parse' if failed else None,input_tokens=n,output_tokens=1,
 cached_input_tokens=1,thoughts_tokens=2,input_count=None,finish_reason='stop',request_params={},metadata={},
 input='PRIVATE_SYNTHETIC_INPUT',output='PRIVATE_SYNTHETIC_OUTPUT',tool_calls=None)
def run(id='reflect',parent='refresh',count=1):
 now=datetime.now(timezone.utc)
 return OperationRun(id=id,parent_id=parent,operation='reflect',tenant='public',bank_id='fixed',task_id=None,queued_at=None,
 started_at=now,ended_at=now,duration_ms=1,success=True,error=None,model_calls=count,model_ms=1,input_tokens=4,
 output_tokens=1,store_calls=0,store_ms=0,phases_ms={})
class UsageTests(unittest.TestCase):
 def setUp(self):self.ext=MaintenanceUsageExtension({});self.capture=UsageCapture('ticket','fixed')
 def test_nested_refresh_redraft_and_failed_attempt_all_counted_without_payloads(self):
  with capture_engine_usage(self.capture):
   self.ext.record(call('failed','reflect-1',failed=True));self.ext.record(call('retry','reflect-1'))
   self.ext.record_operation(run('reflect-1',count=2))
   self.ext.record(call('redraft','reflect-2'));self.ext.record_operation(run('reflect-2'))
   self.ext.record_operation(run('refresh',None,0))
  self.assertEqual(self.capture.total(),21);self.assertNotIn('PRIVATE_SYNTHETIC',repr(self.capture))
 def test_late_unattributed_or_malformed_call_invokes_parent_quarantine(self):
  events=[];self.capture.on_late=lambda:events.append('quarantine')
  with capture_engine_usage(self.capture):
   self.ext.record_operation(run('refresh',None,0))
   self.capture.closed=True
   self.ext.record(call(op=None));self.ext.record(object())
  self.assertEqual(events,['quarantine','quarantine'])
  with self.assertRaises(ValueError):self.capture.total()
 def test_no_active_capture_retains_nothing(self):self.ext.record(call());self.assertEqual(self.capture.calls,{})
 def test_missing_call_or_operation_keeps_usage_unknown(self):
  with capture_engine_usage(self.capture):self.ext.record(call());self.ext.record_operation(run('refresh',None,0))
  with self.assertRaises(ValueError):self.capture.total()
 def test_foreign_bank_never_settles(self):
  with capture_engine_usage(self.capture):self.ext.record(call(bank='other'));self.ext.record_operation(run());self.ext.record_operation(run('refresh',None,0))
  with self.assertRaises(ValueError):self.capture.total()
 def test_complete_no_call_tree_is_explicit_zero(self):
  with capture_engine_usage(self.capture):self.ext.record_operation(run('refresh',None,0))
  self.assertEqual(self.capture.total(),0)
 def test_sink_missing_child_is_unknown(self):
  with capture_engine_usage(self.capture):self.ext.record(call());self.ext.record_operation(run())
  with self.assertRaises(ValueError):self.capture.total()
if __name__=='__main__':unittest.main(verbosity=2)
