"""Bounded optional runner scheduling with synthetic subprocess wrappers only."""
from contextlib import ExitStack
from pathlib import Path
import tempfile,threading,time,unittest
from unittest.mock import patch
from tests_guard import report

HELPERS=('dsh_steps','dsh_owner_intake','task_execution_sdk','task_selection_sdk','owner_task_card_sdk','task_worker_sdk','codex_boundary','codex_original','codex_simultaneous','codex_native_child','codex_native_cancel','codex_subtask_scope')
class OptionalParallel(unittest.TestCase):
 def run_fake(self,*,fail=False,ui=False):
  lock=threading.Lock();active=0;maximum=0;environments=[];seen=[];initial=[];preflight=[];first_three=threading.Barrier(3);entered=0;timed=[]
  optional_names={'dsh_steps','dsh_owner_intake','task_execution_sdk','task_selection_sdk','owner_task_card_sdk','task_worker_sdk','codex_boundary','pg_codex_original','pg_codex_restart','pg_codex_app_restart','pg_codex_app_abrupt','pg_codex_interrupted','pg_codex_server_restart','pg_codex_fork','pg_codex_simultaneous','codex_native_child','codex_native_cancel','pg_codex_subtask_scope','pg_semantic_pages','pg_semantic_maintenance','pg_semantic_correction','pg_compact_reviewer','pg_dsh_owner_retain','pg_dsh_retain_control','pg_dsh_controller','pg_dsh_prepared','pg_dsh_lifecycle','pg_dsh_read','pg_dsh_multi','pg_dsh_loader','pg_dsh_isolated_factory','pg_dsh_progress_entry','pg_dsh_correction_intent','pg_dsh_intent_factory','pg_dsh_latest_progress','pg_dsh_task_factory','pg_dsh_task_projection','pg_dsh_maintenance'}
  def execute(name,env):
   nonlocal active,maximum,entered
   if name in ('pg_recall','pg_pair','pg_prompt'):
    with lock:timed.append((name,active))
   if name not in optional_names:
    with lock:initial.append(name)
    if name in ('recent_ui','privacy_ui'):
     with lock:self.assertEqual(active,0)
     self.assertIn('HS_WEB_ROOT',env)
    return dict(group=name,count=1)
   with lock:
    self.assertTrue(preflight);self.assertEqual(timed,[('pg_recall',0),('pg_pair',0),('pg_prompt',0)])
    self.assertNotIn('job_marker',env);self.assertNotIn('HS_WEB_ROOT',env)
    environments.append(env);env['job_marker']=name;active+=1;maximum=max(maximum,active);entered+=1;number=entered;seen.append(name)
   try:
    if number<=3:first_three.wait(timeout=5)
    time.sleep(.005)
    if fail and name=='dsh_steps':raise RuntimeError('synthetic optional failure')
    return dict(group=name,count=1)
   finally:
    with lock:active-=1
  def suite(name,args,env,**kwargs):return execute(name,env)
  def helper(name):
   def call(*args,**kwargs):
    env=next(value for value in args if type(value)is dict)
    group=name
    if name=='codex_original':group=('pg_codex_fork'if kwargs.get('fork')else'pg_codex_server_restart'if kwargs.get('server')else'pg_codex_interrupted'if kwargs.get('interrupted')else'pg_codex_app_abrupt'if kwargs.get('abrupt')else'pg_codex_app_restart'if kwargs.get('application')else'pg_codex_restart'if kwargs.get('restart')else'pg_codex_original')
    if name=='codex_subtask_scope':group='pg_codex_subtask_scope'
    if name=='codex_simultaneous':group='pg_codex_simultaneous'
    return execute(group,env)
   return call
  with tempfile.TemporaryDirectory()as folder,ExitStack()as stack:
   root=Path(folder);cli=root/'cli.exe';cli.touch();startup=root/'startup.json';startup.write_text('{}')
   stack.enter_context(patch.object(report,'cli_preflight',side_effect=lambda *a:preflight.append('checked')))
   stack.enter_context(patch.object(report,'suite',side_effect=suite))
   for name in HELPERS:stack.enter_context(patch.object(report,name,side_effect=helper(name)))
   if fail:
    with self.assertRaisesRegex(RuntimeError,'synthetic optional failure'):report.run_suites(root,root,skip_m099=True,dsh_sdk_root=root,codex_cli=cli,codex_startup_manifest=startup)
    result=None
   else:result=report.run_suites(root,root,skip_m099=True,dsh_sdk_root=root,codex_cli=cli,codex_startup_manifest=startup,ui_root=root if ui else None)
  self.assertEqual(preflight,['checked']);self.assertLessEqual(maximum,3);self.assertEqual(maximum,3);self.assertEqual(active,0)
  self.assertEqual(len(environments),len({id(value)for value in environments}))
  return result,seen,initial
 def test_three_optional_workers_overlap_after_isolated_timed_groups(self):
  result,seen,_=self.run_fake();self.assertEqual(len(seen),38);self.assertEqual(len(seen),len(set(seen)))
  self.assertTrue(all(type(row)is dict and row['count']==1 for row in result.values()))
 def test_results_preserve_declared_dsh_then_cli_order(self):
  result,_,_=self.run_fake();keys=list(result);start=keys.index('dsh_steps')
  self.assertEqual(keys[start:start+6],['dsh_steps','dsh_owner_intake','task_execution_sdk','task_selection_sdk','owner_task_card_sdk','task_worker_sdk'])
  self.assertLess(keys.index('pg_dsh_loader'),keys.index('codex_boundary'))
  self.assertLess(keys.index('codex_boundary'),keys.index('pg_codex_original'));self.assertEqual(keys[-1],'pg_codex_subtask_scope')
  self.assertLess(keys.index('pg_codex_fork'),keys.index('pg_codex_simultaneous'))
  self.assertLess(keys.index('pg_codex_simultaneous'),keys.index('codex_native_child'))
 def test_each_job_receives_own_environment_and_ui_runs_after_all_jobs(self):
  result,_,_=self.run_fake(ui=True);self.assertEqual(list(result)[-2:],['recent_ui','privacy_ui'])
 def test_failure_remains_failure_and_pool_drains_or_cancels_all_work(self):self.run_fake(fail=True)

if __name__=='__main__':unittest.main(verbosity=2)
