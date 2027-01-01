"""Synthetic host protocol units without an SDK, network or model."""
from pathlib import Path
import tempfile,unittest,json
from dataclasses import replace
from unittest.mock import patch
from memory_guard.task_card_selection import TaskCardAction,TaskCardSelectionHost
from memory_guard.task_selection import TaskUserInput
from memory_guard.tasks import TaskStore

class CardHostTests(unittest.TestCase):
 def setUp(self):
  folder=tempfile.TemporaryDirectory(prefix='card-unit-');self.addCleanup(folder.cleanup)
  self.store=TaskStore(Path(folder.name)/'task.sqlite3','dsh','card-fixture')
  self.store.checkpoint('UI-4',dict(title='界面校验',goal='界面校验',phase='准备',progress='待运行',next_step='计算',environment=dict(build='A',attempt=1),allowed_actions=['compute']),expected_revision=0,event_id='seed')
  self.allowed=True;self.creates=[]
  def factory(*args):self.creates.append(args);raise AssertionError('approval cannot dispatch')
  self.host=TaskCardSelectionHost(self.store,session='session',is_current=lambda _:self.allowed,environment=lambda:dict(build='A',attempt=1),action_for=lambda task:'compute',create_execution=factory)
  self.host.receive(TaskUserInput(session='session',turn='selection',source='actual-user',text='继续 UI-4 任务'))
  self.plan=self.host.propose_selected('actual-card')
  self.event=TaskCardAction(id='actual-call-id',peer_id='host-owner-peer',session='session',card_id='actual-card',task_id='UI-4',action='compute',version=1,revision=1)
 def approve(self,event=None,recheck=lambda:True):return self.host.approve_card(event or self.event,recheck=recheck)
 def assert_no_grant(self):
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked');self.assertEqual(self.creates,[])
 def test_card_approval_keeps_distinct_event_source_and_never_dispatches(self):
  with patch.object(self.store,'confirm',wraps=self.store.confirm)as confirm:result=self.approve()
  self.assertEqual(result,dict(status='approved',version=1,revision=1));self.assertEqual(self.creates,[])
  self.assertIsNone(self.host.pending);self.assertEqual(self.host.approved['UI-4']['turn'],'actual-card')
  call=confirm.call_args.kwargs
  self.assertEqual(json.loads(call['source']),['dsh-owner-card','host-owner-peer','actual-card','actual-call-id'])
  self.assertNotEqual(call['source'],'actual-user');self.assertEqual(call['origin'],'live_user')
 def test_wrong_card_session_task_action_and_version_never_grants(self):
  for change in [dict(session='sibling'),dict(card_id='old-card'),dict(task_id='API-8'),dict(action='publish'),dict(version=2),dict(revision=2)]:
   with self.subTest(change=change),self.assertRaises(PermissionError):self.approve(replace(self.event,**change))
   self.assert_no_grant()
 def test_invalid_dataclass_and_boolean_numbers_never_grant(self):
  for event in [dict(self.event.__dict__),replace(self.event,version=True),replace(self.event,revision=True),replace(self.event,id=''),replace(self.event,peer_id=1)]:
   with self.subTest(event=event),self.assertRaises((TypeError,ValueError)):self.approve(event)
   self.assert_no_grant()
 def test_revoked_current_session_cannot_approve(self):
  self.allowed=False
  with self.assertRaises(PermissionError):self.approve()
  self.assert_no_grant()
 def test_closed_host_cannot_approve(self):
  self.host.close()
  with self.assertRaises(PermissionError):self.approve()
  self.assert_no_grant()
 def test_later_checkpoint_invalidates_displayed_card(self):
  self.store.checkpoint('UI-4',dict(progress='已改要求'),expected_revision=1,event_id='changed')
  self.assertEqual(self.approve()['status'],'stale');self.assert_no_grant()
 def test_same_card_cannot_repeat_or_transfer_approval(self):
  self.approve()
  with self.assertRaises(PermissionError):self.approve(replace(self.event,id='repeat-call'))
  self.assertEqual(self.creates,[])
 def test_superseded_card_cannot_approve_new_proposal(self):
  self.host.propose_selected('new-card')
  with self.assertRaises(PermissionError):self.approve()
  self.assert_no_grant()
 def test_ordinary_continue_expires_pending_without_approval(self):
  self.host.receive(TaskUserInput(session='session',turn='continue',source='new-user',text='继续'))
  with self.assertRaises(PermissionError):self.approve()
  self.assert_no_grant()
 def test_sdk_recheck_false_or_truthy_value_cannot_approve(self):
  for value in (False,1,None):
   with self.subTest(value=value),self.assertRaises(PermissionError):self.approve(recheck=lambda:value)
   self.assert_no_grant()
 def test_recheck_callback_closing_host_blocks_before_confirm(self):
  def close():self.host.close();return True
  with self.assertRaises(PermissionError):self.approve(recheck=close)
  self.assert_no_grant()
 def test_final_recheck_mutating_pending_cannot_confirm_old_binding(self):
  count=0
  def mutate():
   nonlocal count
   count+=1
   if count==2:self.host.pending['turn']='other-card'
   return True
  with self.assertRaises(PermissionError):self.approve(recheck=mutate)
  self.assert_no_grant()
 def test_callback_reentry_cannot_replace_selection_or_proposal(self):
  blocked=[]
  def reenter():
   try:self.host.propose_selected('reentered')
   except RuntimeError:blocked.append(True)
   return True
  self.assertEqual(self.approve(recheck=reenter)['status'],'approved');self.assertTrue(blocked);self.assertEqual(self.creates,[])
 def test_async_policy_is_rejected_and_coroutine_closed(self):
  async def asynchronous():return True
  with self.assertRaises(TypeError):self.approve(recheck=asynchronous)
  self.assert_no_grant()
 def test_post_confirm_revocation_preserves_stored_approval_but_cannot_submit(self):
  count=0
  def close_after_confirm():
   nonlocal count
   count+=1
   if count==3:self.host.close()
   return True
  with self.assertRaises(PermissionError):self.approve(recheck=close_after_confirm)
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'approved')
  self.assertEqual(self.host.approved,{})
  with self.assertRaises(PermissionError):self.host.request('start',recheck=lambda:True)
  new=TaskCardSelectionHost(self.store,session='session',is_current=lambda _:True,environment=lambda:dict(build='A',attempt=1),action_for=lambda task:'compute',create_execution=self.host.create_execution)
  new.receive(TaskUserInput(session='session',turn='fresh',source='fresh-user',text='继续 UI-4 任务'))
  self.assertEqual(new.request('start',recheck=lambda:True)['status'],'ready');self.assertEqual(self.creates,[])
 def test_final_callback_selection_mutation_cannot_confirm_another_task(self):
  count=0
  def mutate():
   nonlocal count
   count+=1
   if count==2:self.host.selected='API-8'
   return True
  with self.assertRaises(PermissionError):self.approve(recheck=mutate)
  self.assert_no_grant()

if __name__=='__main__':unittest.main(verbosity=2)
