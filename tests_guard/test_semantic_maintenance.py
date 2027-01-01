"""Reviewer numerical receipts, without model or database calls."""
from copy import deepcopy
import unittest
from memory_guard.async_maintenance import UsageCapture
from memory_guard.maintenance_usage import CURRENT_CAPTURE
from memory_guard.semantic_pages import SemanticPageHost

class ReviewerUsage(unittest.TestCase):
 def setUp(self):
  self.host=SemanticPageHost.__new__(SemanticPageHost)
  self.request=dict(input_binding='binding')
  self.row=dict(call_id='call-1',bank='bank',input_tokens=2,output_tokens=1,thoughts_tokens=0,cached_tokens=1)
 def capture(self,callback):
  capture=UsageCapture('ticket','bank');capture.operations={};capture.call_operations={}
  self.host.reviewer_usage=callback
  token=CURRENT_CAPTURE.set(capture)
  try:self.host._review_usage(self.request)
  finally:CURRENT_CAPTURE.reset(token)
  return capture
 def test_explicit_zero_has_a_completed_zero_call_operation(self):
  capture=self.capture(lambda q:dict(input_binding=q['input_binding'],no_calls=True,calls=[]))
  self.assertFalse(capture.invalid);self.assertEqual(capture.calls,{})
  self.assertEqual(list(capture.operations.values()),[(None,0)])
 def test_metered_reviewer_records_full_input_output_once_and_cached_is_subset(self):
  capture=self.capture(lambda q:dict(input_binding=q['input_binding'],no_calls=False,calls=[self.row]))
  self.assertEqual(capture.total(),3);self.assertEqual(len(capture.calls),1)
  self.assertEqual(set(capture.call_operations),set(capture.calls))
 def test_missing_async_throwing_or_malformed_receipts_latch_unknown(self):
  good=dict(input_binding='binding',no_calls=False,calls=[self.row])
  changes=[lambda r:r.update(input_binding='foreign'),lambda r:r.update(no_calls=True),
   lambda r:r.update(no_calls=0),lambda r:r.update(calls=[]),lambda r:r.update(extra=True),
   lambda r:r['calls'][0].update(bank='foreign'),lambda r:r['calls'][0].update(input_tokens=True),
   lambda r:r['calls'][0].update(input_tokens=-1),lambda r:r['calls'][0].update(cached_tokens=3),
   lambda r:r['calls'][0].update(input_tokens=0,output_tokens=0,cached_tokens=0),
   lambda r:r['calls'].append(deepcopy(r['calls'][0]))]
  for change in changes:
   value=deepcopy(good);change(value)
   with self.subTest(value=value):self.assertTrue(self.capture(lambda q:value).invalid)
  async def asynchronous(q):return good
  def throwing(q):raise RuntimeError('unavailable')
  for callback in (None,asynchronous,throwing):
   with self.subTest(callback=callback):self.assertTrue(self.capture(callback).invalid)
 def test_receipt_callback_cannot_mutate_the_bound_review_request(self):
  def callback(q):
   q['input_binding']='foreign'
   return dict(input_binding='foreign',no_calls=True,calls=[])
  self.assertTrue(self.capture(callback).invalid);self.assertEqual(self.request['input_binding'],'binding')

if __name__=='__main__':unittest.main(verbosity=2)
