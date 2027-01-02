from dataclasses import replace
import unittest
from tests_guard import test_task_selection


class TaskProjectionTests(test_task_selection.SelectionTests):
 def test_view_requires_input_and_preserves_pending(self):
  with self.assertRaises(PermissionError):self.host.view()
  event=self.event('继续 UI-4 任务');self.host.receive(event)
  self.host.propose_selected('question');pending=dict(self.host.pending)
  before=self.store.path.read_bytes();result=self.host.view()
  self.assertEqual(result['status'],'ready');self.assertFalse(result['execute'])
  self.assertEqual(result['input'],dict(session='session',turn=event.turn,source=event.source))
  self.assertEqual(self.host.pending,pending);self.assertEqual(self.store.path.read_bytes(),before)
  self.assertEqual(self.calls,[])
 def test_view_choose_fresh_heads_and_input_identity(self):
  self.host.receive(self.event('继续'));first=self.host.view()
  self.assertEqual(first['status'],'choose')
  self.assertEqual(first['revision'],self.host.view()['revision'])
  self.store.checkpoint('API-8',dict(progress='更新'),expected_revision=1,event_id='later')
  second=self.host.view();self.assertNotEqual(first['revision'],second['revision'])
  self.assertEqual(first['view'],second['view'])
  self.host.last_input=replace(self.host.last_input,source='another-source')
  self.assertNotEqual(second['revision'],self.host.view()['revision'])
 def test_view_environment_and_lease_token_are_versioned(self):
  self.host.receive(self.event('继续 UI-4 任务'));first=self.host.view()
  self.store.claim('UI-4','other');second=self.host.view()
  self.assertEqual(second['status'],'track');self.assertNotEqual(first['revision'],second['revision'])
  with self.store._db(write=True)as db:
   db.execute('UPDATE task_leases SET token=? WHERE scope=?',('lease-two',self.store.scope))
  self.assertNotEqual(second['revision'],self.host.view()['revision'])
  self.live['extra']='current';self.assertNotEqual(second['revision'],self.host.view()['revision'])
 def test_view_rejects_mid_read_change_and_revocation(self):
  self.host.receive(self.event('继续 UI-4 任务'))
  original=self.host._view_state;calls=[]
  def changed():
   calls.append(1)
   if len(calls)==2:self.store.checkpoint('API-8',dict(progress='concurrent'),expected_revision=1,event_id='concurrent')
   return original()
  self.host._view_state=changed
  with self.assertRaises(PermissionError):self.host.view()
  self.allowed=False
  with self.assertRaises(PermissionError):self.host.view()
 def test_view_rejects_same_input_object_changed_by_final_callback(self):
  self.host.receive(self.event('继续 UI-4 任务'))
  environment=self.host.environment;calls=[]
  def mutate():
   calls.append(1)
   if len(calls)==2:object.__setattr__(self.host.last_input,'text','继续 API-8 任务')
   return environment()
  self.host.environment=mutate
  with self.assertRaises(PermissionError):self.host.view()

def load_tests(loader,tests,pattern):
 return unittest.TestSuite(TaskProjectionTests(n)for n in vars(TaskProjectionTests)if n.startswith('test_'))
