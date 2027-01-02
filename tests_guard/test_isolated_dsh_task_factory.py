"""Optional trusted task composition, real local stores and scripted dependencies."""
import asyncio,json,sys,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from memory_guard.task_worker_permissions import dispatch_task_call,TaskWorkerBindings
from memory_guard.tasks import TaskStore
from memory_guard.task_selection import TaskSelectionHost
from tests_guard.test_isolated_dsh_intent_factory import IntentFactory

class TaskFactory(IntentFactory):
 def setUp(self):
  super().setUp();self.parent_allowed=True;self.parent_queries=0;self.task_hook=None;self.hosts=[];self.starts=[]
  self.permissions.current=lambda:self.parent_allowed
  async def parent():self.parent_queries+=1;await asyncio.sleep(0);return self.parent_allowed
  self.permissions.recheck_parent=parent
  self.taskfile=self.home/'tasks.py';self.taskfile.write_text("async def create_tasks(storage,options,*,is_authorized):\n import task_factory_holder\n return await task_factory_holder.build(storage,options,is_authorized)\n")
  self.taskoptions=dict(path=str(self.home/'owned-tasks.sqlite3'),session='task-session')
  self.runtime.options.update(task_factory=str(self.taskfile),task_options=self.taskoptions)
  async def build(storage,options,permit):
   if self.task_hook:await self.task_hook()
   store=TaskStore(Path(options['path']),storage.scope.client,storage.scope.project)
   def denied_execution(*args):self.starts.append(args);raise AssertionError('no implicit execution')
   host=TaskSelectionHost(store,session=options['session'],is_current=permit,environment=lambda:{'build':'A'},action_for=lambda t:'compute',create_execution=denied_execution)
   self.hosts.append(host);return TaskWorkerBindings(host)
  self.builder_tasks=build;self.patchtasks=patch.dict(sys.modules,{'task_factory_holder':SimpleNamespace(build=build)});self.patchtasks.start();self.addCleanup(self.patchtasks.stop)
 async def asyncSetUp(self):self.runtime.loop=asyncio.get_running_loop()
 async def compose_task(self):
  b=await self.compose();return b
 def seed(self,store):
  for tid in ['UI-4','API-8']:store.checkpoint(tid,dict(title=tid,goal=tid,phase='准备',progress='待运行',next_step='计算',environment={'build':'A'},allowed_actions=['compute']),expected_revision=0,event_id='fixture-'+tid)
 async def call(self,b,op='receive',text='继续',session='task-session',turn='current'):
  value=dict(session=session,turn=turn,source='sdk-'+turn,text=text,reply_to='')if op=='receive'else {'question':'card'}if op=='propose'else{}
  return await dispatch_task_call(self.runtime,b.tasks,dict(operation=op,input=value))
 async def test_default_tasks_none_and_existing_factory_options_unchanged(self):
  self.runtime.options.pop('task_factory');self.runtime.options.pop('task_options');b=await self.compose_task();self.assertIsNone(b.tasks);self.assertEqual(self.ledger.revision,0);self.assertEqual(self.hosts,[])
 async def test_optional_fields_must_be_paired_before_engine_or_binding(self):
  for missing in ['task_factory','task_options']:
   value=self.runtime.options.pop(missing)
   from memory_guard.isolated_dsh_intent_factory import create_worker
   with self.assertRaises(ValueError):await create_worker(self.runtime)
   self.runtime.options[missing]=value
  self.assertFalse((self.work/'intent-factory-binding.json').exists())
 async def test_task_startup_is_not_a_task_request_and_adds_no_seed(self):
  b=await self.compose_task();self.assertIsNotNone(b.tasks);self.assertFalse(b.tasks.host.is_current());self.assertEqual(self.parent_queries,0);self.assertEqual(self.ledger.revision,0);self.assertEqual(b.tasks.host.store.resume()['status'],'missing');self.assertEqual(self.starts,[])
 async def test_multiple_tasks_ambiguous_then_explicit_selection_never_executes(self):
  b=await self.compose_task();self.seed(b.tasks.host.store);v=await self.call(b);self.assertEqual(v['status'],'choose');self.assertEqual({x['task_id']for x in v['view']['检查点']},{'UI-4','API-8'})
  v=await self.call(b,text='继续 UI-4 任务',turn='select');self.assertEqual(v['task_id'],'UI-4');self.assertFalse(v['execute']);self.assertEqual(self.starts,[]);self.assertGreater(self.parent_queries,0)
 async def test_foreign_session_task_refused_while_memory_stays_readable(self):
  b=await self.compose_task();self.seed(b.tasks.host.store)
  with self.assertRaises(PermissionError):await self.call(b,session='another-session')
  self.assertNotIn('"值"',(await self.readpair(b))['context']);self.assertEqual(self.starts,[])
 async def test_parent_task_permission_revocation_prevents_host_receive(self):
  b=await self.compose_task();self.parent_allowed=False
  with self.assertRaises(PermissionError):await self.call(b)
  self.assertIsNone(b.tasks.host.selected);self.assertEqual(self.starts,[])
 async def test_task_file_change_blocks_task_but_no_silent_restart(self):
  b=await self.compose_task();self.taskfile.write_text(self.taskfile.read_text()+'\n')
  with self.assertRaises(PermissionError):await self.call(b)
 async def test_binding_host_or_method_replacement_cannot_skip_current_policy(self):
  for mode in ['host','method']:
   b=await self.compose_task();host=b.tasks.host
   if mode=='host':object.__setattr__(b.tasks,'host',TaskSelectionHost(host.store,session=host.session,is_current=host.is_current,environment=host.environment,action_for=host.action_for,create_execution=host.create_execution,execution_for=host.execution_for,probe=host.probe))
   else:host.receive=lambda e:{'status':'forged'}
   self.assertFalse(b.tasks.current())
   with self.assertRaises(PermissionError):await self.call(b)
   await b.close()
 async def test_task_factory_wrong_scope_or_wrong_current_callback_refused(self):
  async def wrong(storage,options,permit):
   store=TaskStore(self.home/'other.sqlite3','dsh','foreign')
   return TaskWorkerBindings(TaskSelectionHost(store,session='s',is_current=permit,environment=lambda:{},action_for=lambda t:'compute',create_execution=lambda *a:None))
  sys.modules['task_factory_holder'].build=wrong
  from memory_guard.isolated_dsh_intent_factory import create_worker
  with self.assertRaises(ValueError):await create_worker(self.runtime)
  self.assertTrue(self.engine.closed)
 async def test_parent_revoked_during_task_builder_await_closes_resources(self):
  async def revoke():self.permissions.active=False
  self.task_hook=revoke
  from memory_guard.isolated_dsh_intent_factory import create_worker
  with self.assertRaises(ValueError):await create_worker(self.runtime)
  self.assertTrue(self.engine.closed);self.assertTrue(self.holder.reviewer.closed)
 async def test_restart_new_root_same_store_new_session_keeps_tasks_not_old_approval(self):
  b=await self.compose_task();self.seed(b.tasks.host.store);await self.call(b,text='继续 UI-4 任务');plan=await self.call(b,op='propose')
  approved=await dispatch_task_call(self.runtime,b.tasks,dict(operation='receive',input=dict(session='task-session',turn='approve-current',source='sdk-approve',text='确认',reply_to='card')))
  self.assertEqual(approved['status'],'approved');await b.close()
  self.work=self.home/'new-root';self.work.mkdir();self.runtime.options['root']=str(self.work);self.runtime.options['task_options']=dict(self.taskoptions,session='new-session')
  b=await self.compose_task();v=await self.call(b,text='继续 UI-4 任务',session='new-session');self.assertEqual(v['status'],'ready');r=await self.call(b,op='start');self.assertFalse(r.get('executed',False));self.assertEqual(self.starts,[])
 async def test_same_root_changed_task_session_options_is_rejected(self):
  b=await self.compose_task();await b.close();self.runtime.options['task_options']=dict(self.taskoptions,session='other')
  from memory_guard.isolated_dsh_intent_factory import create_worker
  with self.assertRaisesRegex(ValueError,'restart intent binding'):await create_worker(self.runtime)
 async def test_close_captures_host_method_and_always_closes_memory_engine(self):
  b=await self.compose_task();old=b.tasks.host.close;b.tasks.host.close=lambda:None;await b.close();self.assertTrue(b.tasks.host.closed);self.assertTrue(self.engine.closed);self.assertTrue(self.holder.reviewer.closed)
 async def test_wrong_task_return_closes_engine_without_seed(self):
  async def wrong(*args,**kwargs):return object()
  sys.modules['task_factory_holder'].build=wrong
  from memory_guard.isolated_dsh_intent_factory import create_worker
  with self.assertRaises(ValueError):await create_worker(self.runtime)
  self.assertTrue(self.engine.closed)

def load_tests(loader,tests,pattern):return unittest.TestSuite(TaskFactory(n)for n in vars(TaskFactory)if n.startswith('test_'))
if __name__=='__main__':unittest.main(verbosity=2)
