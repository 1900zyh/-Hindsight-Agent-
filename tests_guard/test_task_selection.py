from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from memory_guard.tasks import TaskStore
from memory_guard.task_execution import TaskRunBinding,TaskExecutionHost
from memory_guard.task_selection import TaskSelectionHost,TaskUserInput

class SelectionTests(unittest.TestCase):
 def setUp(self):
  self.tmp=TemporaryDirectory(prefix='guard-selection-');self.addCleanup(self.tmp.cleanup)
  self.store=TaskStore(Path(self.tmp.name)/'tasks.sqlite3','dsh','fixture')
  self.live=dict(build='A',attempt=1)
  for task,title in [('UI-4','界面校验'),('API-8','接口校验')]:
   self.store.checkpoint(task,dict(title=title,goal=title,phase='准备',progress='待运行',next_step='计算',
    environment=self.live,allowed_actions=['compute'],constraints=['不得发布']),expected_revision=0,event_id='seed-'+task)
  self.allowed=True;self.calls=[];self.created=[];self.states={};self.runtimes={};self.serial=0
  self.host=self.make_host()
 def make_host(self):
  return TaskSelectionHost(self.store,session='session',is_current=lambda event:self.allowed,
   environment=lambda:dict(self.live),action_for=lambda task:'compute',create_execution=self.factory,
   execution_for=self.runtimes.get,probe=self.probe)
 def probe(self,run):return dict(run,status=self.states.get(run['id'],'unknown'),evidence='proof-'+run['id'])
 def factory(self,task,grant,session):
  binding=TaskRunBinding(task_id=task['task_id'],action='compute',version=grant['version'],revision=task['revision'],
   operation_id='op-'+task['task_id']+'-'+str(grant['version']),session=session,environment=self.live,
   phase='运行',running_progress='运行中',passed_progress='通过',failed_progress='失败',next_phase='复核',next_step='读取报告',failure_next_step='核对失败')
  def submit(op):self.calls.append((task['task_id'],op));self.states[op]='running'
  execution=TaskExecutionHost(self.store,binding,submit=submit,observe=self.probe,live_environment=lambda:dict(self.live))
  self.created.append(binding);self.runtimes[task['task_id']]=execution
  return execution
 def event(self,text,reply_to='',**fields):
  self.serial+=1
  return TaskUserInput(session='session',turn='user-'+str(self.serial),source='event-'+str(self.serial),text=text,reply_to=reply_to,**fields)
 def approve(self,task='UI-4',question='question-1'):
  selected=self.host.select(self.event('继续 '+task+' 任务'))
  self.assertEqual(selected['status'],'ready')
  plan=self.host.propose_selected(question);self.assertEqual(plan['status'],'pending')
  result=self.host.receive(self.event('确认',reply_to=question));self.assertEqual(result['status'],'approved')
  return plan
 def request(self,op):return self.host.request(op,recheck=lambda:True)
 def test_ambiguous_continue_shows_choices_and_never_runs(self):
  result=self.host.receive(self.event('继续'))
  self.assertEqual(result['status'],'choose');self.assertFalse(result['execute'])
  self.assertEqual({x['task_id'] for x in result['view']['检查点']},{'UI-4','API-8'})
  self.assertEqual(self.request('start')['status'],'choose');self.assertEqual(self.calls,[])
 def test_selected_current_proposal_confirm_then_real_guard_starts_once(self):
  self.approve();result=self.request('start')
  self.assertEqual(result['checkpoint']['status'],'saved');self.assertEqual(len(self.calls),1)
  resumed=self.host.receive(self.event('继续'));self.assertEqual(resumed['status'],'track')
  self.assertEqual(self.request('start')['status'],'track')
  self.assertEqual(self.request('continue')['status'],'track');self.assertEqual(len(self.calls),1)
  self.states[self.calls[0][1]]='passed';done=self.request('continue')
  self.assertEqual(done['status'],'read_result');self.assertEqual(len(self.calls),1)
  task=self.store.resume(task_id='UI-4')['task'];self.assertEqual((task['phase'],task['next_step']),('复核','读取报告'))
  self.assertEqual(self.store.resume(task_id='API-8')['task']['progress'],'待运行')
 def test_continue_short_reply_does_not_approve_pending_action(self):
  self.host.select(self.event('继续 UI-4 任务'));plan=self.host.propose_selected('question')
  self.assertEqual(self.host.receive(self.event('继续',reply_to='question'))['status'],'blocked')
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked')
  self.request('start');self.assertEqual(self.calls,[])
 def test_archive_confirmation_and_wrong_session_cannot_mutate_pending(self):
  self.host.select(self.event('继续 UI-4 任务'));plan=self.host.propose_selected('question')
  for event in [self.event('确认',reply_to='question',origin='archive'),replace(self.event('确认',reply_to='question'),session='sibling')]:
   with self.assertRaises(PermissionError):self.host.receive(event)
  self.assertEqual(self.host.pending['version'],plan['version'])
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked')
  self.assertEqual(self.calls,[])
 def test_stale_reply_to_and_revision_never_approve(self):
  self.host.select(self.event('继续 UI-4 任务'));self.host.propose_selected('old-question');plan=self.host.propose_selected('new-question')
  self.assertEqual(self.host.receive(self.event('确认',reply_to='old-question'))['status'],'stale')
  self.store.checkpoint('UI-4',dict(progress='改要求'),expected_revision=1,event_id='changed')
  self.assertEqual(self.host.receive(self.event('确认',reply_to='new-question'))['status'],'stale')
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked');self.assertEqual(self.calls,[])
 def test_new_question_expires_unanswered_proposal(self):
  self.host.select(self.event('继续 UI-4 任务'));self.host.propose_selected('question')
  self.host.receive(self.event('当前进度是什么？'))
  result=self.store.confirm('UI-4','compute',session='session',turn='question',version=1,reply='确认',source='late-event',origin='live_user')
  self.assertEqual(result['status'],'stale');self.assertEqual(self.calls,[])
 def test_selection_switch_does_not_transfer_approval(self):
  self.approve();self.assertEqual(self.host.receive(self.event('继续 API-8 任务'))['task_id'],'API-8')
  self.request('start');self.assertEqual(self.calls,[])
  self.assertEqual(self.store.authorization('API-8','compute')['status'],'blocked')
 def test_lost_or_unknown_existing_operation_only_observes(self):
  self.approve();self.request('start');op=self.calls[0][1];self.states[op]='lost'
  self.assertEqual(self.request('continue')['status'],'verify');self.assertEqual(self.request('start')['status'],'verify')
  restored=self.make_host();restored.select(self.event('继续 UI-4 任务'))
  self.assertEqual(restored.request('start',recheck=lambda:True)['status'],'verify')
  self.assertEqual(len(self.calls),1)
 def test_environment_change_and_live_revocation_prevent_factory_dispatch(self):
  self.approve();self.live['build']='B';self.assertEqual(self.request('start')['status'],'verify');self.assertEqual(self.calls,[])
  self.allowed=False
  with self.assertRaises(PermissionError):self.host.select(self.event('继续 API-8 任务'))
  with self.assertRaises(PermissionError):self.request('start')
 def test_missing_owned_handle_for_saved_run_cannot_restart(self):
  self.approve();self.request('start');self.runtimes.clear()
  new=self.make_host();self.assertEqual(new.select(self.event('继续 UI-4 任务'))['status'],'track')
  self.assertEqual(new.request('start',recheck=lambda:True)['status'],'track');self.assertEqual(len(self.calls),1)
 def test_paused_task_is_read_only_and_cannot_gain_proposal(self):
  self.store.checkpoint('UI-4',dict(status='paused'),expected_revision=1,event_id='pause')
  result=self.host.select(self.event('继续 UI-4 任务'))
  self.assertEqual(result['status'],'missing');self.assertEqual(self.host.propose_selected('question')['status'],'choose')
  self.assertEqual(self.calls,[])
 def test_close_expires_question_and_invalidates_sdk_requests(self):
  self.host.select(self.event('继续 UI-4 任务'));self.host.propose_selected('question');self.host.close();self.host.close()
  with self.assertRaises(PermissionError):self.request('continue')
  self.assertEqual(self.store.confirm('UI-4','compute',session='session',turn='question',version=1,reply='确认',source='late',origin='live_user')['status'],'stale')
 def test_new_session_composition_cannot_start_old_stored_approval(self):
  self.approve();new=self.make_host();new.receive(self.event('继续 UI-4 任务'))
  self.assertEqual(new.request('start',recheck=lambda:True)['status'],'ready')
  self.assertEqual(self.calls,[])
 def test_synchronous_policy_reentry_cannot_switch_selection_during_tool(self):
  self.approve();entered=False;blocked=[]
  def policy(event):
   nonlocal entered
   if not entered:
    entered=True
    try:self.host.select(self.event('继续 API-8 任务'))
    except RuntimeError:blocked.append(True)
   return True
  self.host.is_current=policy
  self.assertEqual(self.request('start')['checkpoint']['status'],'saved')
  self.assertEqual(blocked,[True]);self.assertEqual(self.calls[0][0],'UI-4')
 def test_sdk_recheck_closing_host_never_calls_factory_or_submit(self):
  self.approve()
  def close():self.host.close();return True
  with self.assertRaises(PermissionError):self.host.request('start',recheck=close)
  self.assertEqual(self.created,[]);self.assertEqual(self.calls,[])
 def test_multiple_displayed_proposals_cannot_turn_bare_confirmation_into_consent(self):
  self.host.receive(self.event('继续 UI-4 任务'));self.host.propose_selected('question')
  sibling=self.store.propose('API-8','compute',session='session',turn='question',item='2',expected_revision=1)
  self.assertEqual(sibling['status'],'pending')
  self.assertEqual(self.host.receive(self.event('确认',reply_to='question'))['status'],'choose')
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked')
  self.assertEqual(self.store.authorization('API-8','compute')['status'],'blocked')
  self.assertEqual(self.host.receive(self.event('确认第1项',reply_to='question'))['status'],'approved')
  self.assertEqual(self.request('start')['checkpoint']['status'],'saved')
  self.assertEqual([task for task,op in self.calls],['UI-4'])
 def test_old_reply_cannot_replace_already_confirmed_current_proposal(self):
  self.host.receive(self.event('继续 UI-4 任务'));old=self.host.propose_selected('question-old')
  self.host.propose_selected('question-new')
  current=self.host.receive(self.event('确认',reply_to='question-new'))
  self.assertEqual(current['status'],'approved')
  self.host.receive(self.event('确认',reply_to='question-old'))
  self.assertEqual(self.calls,[])
  self.assertEqual(self.store.authorization('UI-4','compute')['version'],old['version']+1)
 def test_environment_callback_close_before_confirmation_cannot_write_approval(self):
  self.host.receive(self.event('继续 UI-4 任务'));self.host.propose_selected('question')
  def environment():self.host.close();return dict(self.live)
  self.host.environment=environment
  with self.assertRaises(PermissionError):self.host.receive(self.event('确认',reply_to='question'))
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked');self.assertEqual(self.calls,[])
 def test_environment_callback_close_before_proposal_cannot_create_question(self):
  self.host.receive(self.event('继续 UI-4 任务'))
  def environment():self.host.close();return dict(self.live)
  self.host.environment=environment
  with self.assertRaises(PermissionError):self.host.propose_selected('question')
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked')
  self.assertIsNone(self.host.pending)
 def test_environment_callback_revokes_policy_before_confirmation_cannot_write_approval(self):
  self.host.receive(self.event('继续 UI-4 任务'));self.host.propose_selected('question')
  def environment():self.allowed=False;return dict(self.live)
  self.host.environment=environment
  with self.assertRaises(PermissionError):self.host.receive(self.event('确认',reply_to='question'))
  self.assertEqual(self.store.authorization('UI-4','compute')['status'],'blocked')
 def test_probe_closing_session_cannot_reconcile_persist_or_deliver_terminal_result(self):
  self.approve();self.request('start');execution=self.runtimes['UI-4']
  def close_after_probe(run):self.host.close();return dict(run,status='passed',evidence='late-proof')
  execution.observe=close_after_probe
  with self.assertRaises(PermissionError):self.request('continue')
  self.assertEqual(self.store.receipt(execution.binding.operation_id)['status'],'unknown')
  self.assertEqual(self.store.resume(task_id='UI-4')['task']['progress'],'运行中')
 def test_probe_revoking_sdk_check_cannot_reconcile_or_return_old_scope_result(self):
  self.approve();self.request('start');execution=self.runtimes['UI-4'];allowed=True
  def revoke_after_probe(run):
   nonlocal allowed
   allowed=False;return dict(run,status='passed',evidence='late-proof')
  execution.observe=revoke_after_probe
  with self.assertRaises(PermissionError):self.host.request('continue',recheck=lambda:allowed)
  self.assertEqual(self.store.receipt(execution.binding.operation_id)['status'],'unknown')
  self.assertEqual(self.store.resume(task_id='UI-4')['task']['progress'],'运行中')
 def test_final_execution_environment_callback_closing_session_cannot_submit(self):
  self.approve();factory=self.host.create_execution
  def make(task,grant,session):
   execution=factory(task,grant,session)
   def env():self.host.close();return dict(self.live)
   execution.live_environment=env;return execution
  self.host.create_execution=make
  with self.assertRaises(PermissionError):self.request('start')
  self.assertEqual(self.calls,[])
 def test_factory_cannot_relabel_selected_task_or_approval(self):
  self.approve();original=self.host.create_execution
  def wrong(task,grant,session):
   task['task_id']='API-8';return original(task,grant,session)
  self.host.create_execution=wrong
  with self.assertRaises(PermissionError):self.request('start')
  self.assertEqual(self.calls,[])
 def test_view_probe_revoking_session_cannot_return_proposal_status(self):
  self.approve();self.request('start')
  def revoke(run):self.allowed=False;return dict(run,status='running')
  self.host.probe=revoke
  with self.assertRaises(PermissionError):self.host.propose_selected('late-question')
  self.assertIsNone(self.host.pending);self.assertEqual(len(self.calls),1)
 def test_view_probe_revoking_sdk_binding_cannot_return_continuation_status(self):
  self.approve();self.request('start');allowed=True
  def revoke(run):
   nonlocal allowed
   allowed=False;return dict(run,status='running')
  self.host.probe=revoke
  with self.assertRaises(PermissionError):self.host.request('continue',recheck=lambda:allowed)
  self.assertEqual(len(self.calls),1)
 def test_action_policy_revoking_session_cannot_return_environment_mismatch_status(self):
  self.approve();self.live['build']='B'
  def action(task):self.allowed=False;return 'compute'
  self.host.action_for=action
  with self.assertRaises(PermissionError):self.request('start')
  self.assertEqual(self.created,[]);self.assertEqual(self.calls,[])

if __name__=='__main__':unittest.main(verbosity=2)
