"""Adapter tests use synthetic permissions, no SDK, socket or model."""
import asyncio
from contextvars import ContextVar
from types import SimpleNamespace
import unittest
from memory_guard.task_worker_permissions import run_task_call
from memory_guard.task_worker_permissions import TaskWorkerBindings,dispatch_task_call,task_request_current
from memory_guard.task_card_selection import TaskCardSelectionHost
from memory_guard.task_selection import TaskSelectionHost
from memory_guard.tasks import TaskStore
from pathlib import Path
from tempfile import TemporaryDirectory


class PermissionAdapterTests(unittest.IsolatedAsyncioTestCase):
    def runtime(self,*,allowed=True):
        live=SimpleNamespace(current=True,allowed=allowed,queries=0)
        async def check():
            live.queries+=1
            await asyncio.sleep(0)
            return live.allowed
        return SimpleNamespace(loop=asyncio.get_running_loop(),permissions=SimpleNamespace(
            current=lambda:live.current,recheck_parent=check)),live

    async def test_real_thread_queries_actual_loop_and_propagates_request_context(self):
        context=ContextVar('synthetic_actual_request',default=None);context.set('request-7')
        runtime,live=self.runtime();observed=[]
        async def check():observed.append(context.get());return True
        runtime.permissions.recheck_parent=check
        value=await run_task_call(runtime,lambda recheck:(context.get(),recheck()))
        self.assertEqual(value,('request-7',True));self.assertEqual(observed,['request-7']*3)

    async def test_nonliteral_parent_allow_never_passes(self):
        for value in (False,1,None,'true'):
            runtime,live=self.runtime(allowed=value)
            with self.subTest(value=value),self.assertRaises(PermissionError):
                await run_task_call(runtime,lambda recheck:'unreachable')

    async def test_revoked_delivered_control_state_prevents_query_and_call(self):
        runtime,live=self.runtime();live.current=False
        with self.assertRaises(PermissionError):await run_task_call(runtime,lambda recheck:'unreachable')
        self.assertEqual(live.queries,0)

    async def test_parent_denial_latches_until_call_ends(self):
        runtime,live=self.runtime();answers=[]
        def task(recheck):
            live.allowed=False;answers.append(recheck());live.allowed=True;answers.append(recheck())
        with self.assertRaises(PermissionError):await run_task_call(runtime,task)
        self.assertEqual(answers,[False,False]);self.assertEqual(live.queries,2)
        self.assertEqual(await run_task_call(runtime,lambda recheck:'fresh-request'),'fresh-request')

    async def test_post_result_delivery_revocation_cannot_return_success(self):
        runtime,live=self.runtime()
        def task(recheck):live.allowed=False;return 'success'
        with self.assertRaises(PermissionError):await run_task_call(runtime,task)

    async def test_recheck_cannot_escape_its_original_call(self):
        runtime,live=self.runtime();saved=[]
        await run_task_call(runtime,lambda recheck:saved.append(recheck))
        self.assertIs(await asyncio.to_thread(saved[0]),False)

    async def test_timeout_closes_pending_question_without_dispatch(self):
        runtime,live=self.runtime();entered=asyncio.Event();cancelled=asyncio.Event()
        async def check():
            entered.set()
            try:await asyncio.sleep(10)
            finally:cancelled.set()
        runtime.permissions.recheck_parent=check
        with self.assertRaises(PermissionError):await run_task_call(runtime,lambda recheck:'unreachable',timeout=.02)
        await asyncio.wait_for(cancelled.wait(),1)
        self.assertTrue(entered.is_set())

    async def test_cancellation_waits_for_cooperative_sync_callback_cleanup(self):
        runtime,live=self.runtime();entered=asyncio.Event();finished=[]
        async def wait_enter():await entered.wait()
        def task(recheck):
            runtime.loop.call_soon_threadsafe(entered.set)
            import time
            while recheck():time.sleep(.001)
            finished.append(True)
        work=asyncio.create_task(run_task_call(runtime,task))
        await asyncio.wait_for(wait_enter(),1);work.cancel()
        with self.assertRaises(asyncio.CancelledError):await work
        self.assertEqual(finished,[True])

    async def test_async_callback_and_awaitable_result_refused(self):
        runtime,live=self.runtime()
        async def task(recheck):return True
        with self.assertRaises(TypeError):await run_task_call(runtime,task)
        with self.assertRaises(TypeError):await run_task_call(runtime,lambda recheck:task(recheck))

    async def test_query_exception_is_denial(self):
        runtime,live=self.runtime()
        async def check():raise OSError('synthetic disconnected parent')
        runtime.permissions.recheck_parent=check
        with self.assertRaises(PermissionError):await run_task_call(runtime,lambda recheck:'unreachable')

    async def test_true_reply_after_delivered_invalidation_cannot_dispatch(self):
        runtime,live=self.runtime();called=[]
        async def check():live.current=False;return True
        runtime.permissions.recheck_parent=check
        with self.assertRaises(PermissionError):await run_task_call(runtime,lambda recheck:called.append(True))
        self.assertEqual(called,[])

    async def test_repeated_cancel_cannot_release_before_sync_cleanup_finishes(self):
        from threading import Event
        runtime,live=self.runtime();entered=asyncio.Event();cleaning=asyncio.Event()
        release=Event();finished=[]
        self.addCleanup(release.set)
        def task(recheck):
            runtime.loop.call_soon_threadsafe(entered.set)
            import time
            while recheck():time.sleep(.001)
            runtime.loop.call_soon_threadsafe(cleaning.set)
            release.wait(timeout=2)
            finished.append(True)
        work=asyncio.create_task(run_task_call(runtime,task))
        await asyncio.wait_for(entered.wait(),1)
        work.cancel();await asyncio.wait_for(cleaning.wait(),1)
        for _ in range(3):
            work.cancel();await asyncio.sleep(.005)
            self.assertFalse(work.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):await work
        self.assertEqual(finished,[True])

    async def test_recheck_called_on_worker_loop_refuses_deadlock(self):
        runtime,live=self.runtime();results=[]
        def task(recheck):
            async def on_loop():results.append(recheck())
            asyncio.run_coroutine_threadsafe(on_loop(),runtime.loop).result(timeout=1)
        with self.assertRaises(PermissionError):await run_task_call(runtime,task)
        self.assertEqual(results,[False])


class WorkerTaskDispatchTests(unittest.IsolatedAsyncioTestCase):
    runtime=PermissionAdapterTests.runtime
    def setUp(self):
        folder=TemporaryDirectory(prefix='task-dispatch-');self.addCleanup(folder.cleanup)
        self.store=TaskStore(Path(folder.name)/'tasks.sqlite3','dsh','fixture')
        self.store.checkpoint('UI-4',dict(title='界面校验',goal='界面校验',phase='准备',progress='待运行',next_step='计算',
            environment=dict(build='A',attempt=1),allowed_actions=['compute']),expected_revision=0,event_id='seed')
        self.calls=[]
        self.host=TaskCardSelectionHost(self.store,session='fixed-session',is_current=lambda _:task_request_current(),
            environment=lambda:dict(build='A',attempt=1),action_for=lambda task:'compute',create_execution=lambda *args:self.calls.append(args))
        self.binding=TaskWorkerBindings(self.host)

    async def call(self,operation,value):
        runtime,_=self.runtime()
        return await dispatch_task_call(runtime,self.binding,dict(operation=operation,input=value))

    async def test_current_host_receives_only_exact_transport_user_identity(self):
        result=await self.call('receive',dict(session='fixed-session',turn='current-turn',source='actual-message',text='继续 UI-4 任务',reply_to=''))
        self.assertEqual(result['task_id'],'UI-4');self.assertEqual(result['status'],'ready');self.assertEqual(self.calls,[])

    async def test_card_flow_reuses_current_host_approval_without_submitting(self):
        await self.test_current_host_receives_only_exact_transport_user_identity()
        proposal=await self.call('propose',dict(question='actual-card'))
        approval=await self.call('approve',dict(id='actual-call',peer_id='actual-peer',session='fixed-session',card_id='actual-card',
            task_id='UI-4',action='compute',version=proposal['version'],revision=proposal['revision']))
        self.assertEqual(approval['status'],'approved');self.assertEqual(self.calls,[])

    async def test_execution_input_cannot_supply_task_command_grant_or_action(self):
        for operation in('start','continue'):
            for value in(dict(task_id='UI-4'),dict(command='anything'),dict(grant=True),dict(action='compute')):
                with self.subTest(operation=operation,value=value),self.assertRaises(ValueError):await self.call(operation,value)
        self.assertEqual(self.calls,[])

    async def test_missing_extra_or_unrecognized_operation_fields_are_refused(self):
        runtime,_=self.runtime()
        for value in(None,{},dict(operation='start',input={},extra=True),dict(operation='shell',input={}),dict(operation='start',input=[])):
            with self.subTest(value=value),self.assertRaises(ValueError):await dispatch_task_call(runtime,self.binding,value)

    async def test_receive_payload_cannot_claim_archive_origin_or_missing_reply_identity(self):
        value=dict(session='fixed-session',turn='turn',source='message',text='继续',reply_to='')
        for wrong in(dict(value,origin='live_user'),{k:v for k,v in value.items()if k!='reply_to'}):
            with self.assertRaises(ValueError):await self.call('receive',wrong)

    async def test_cross_session_current_input_is_refused(self):
        with self.assertRaises(PermissionError):await self.call('receive',dict(session='sibling',turn='turn',source='message',text='继续',reply_to=''))
        self.assertIsNone(self.host.selected)

    async def test_task_host_binding_requires_actual_fixed_product_type(self):
        for value in(None,SimpleNamespace(),self.store):
            with self.assertRaises(TypeError):TaskWorkerBindings(value)

    async def test_plain_task_host_cannot_accept_owner_card_operation(self):
        runtime,_=self.runtime()
        host=TaskSelectionHost(self.store,session='fixed-session',is_current=lambda _:task_request_current(),
            environment=lambda:dict(build='A',attempt=1),action_for=lambda task:'compute',create_execution=lambda *args:None)
        with self.assertRaises(ValueError):await dispatch_task_call(runtime,TaskWorkerBindings(host),dict(operation='approve',input={}))

    async def test_parent_revocation_before_dispatch_prevents_host_selection(self):
        runtime,live=self.runtime(allowed=False)
        with self.assertRaises(PermissionError):await dispatch_task_call(runtime,self.binding,dict(operation='receive',input=dict(
            session='fixed-session',turn='turn',source='message',text='继续 UI-4 任务',reply_to='')))
        self.assertIsNone(self.host.selected);self.assertEqual(self.calls,[])

    async def test_task_request_current_is_false_outside_its_actual_call(self):
        self.assertIs(task_request_current(),False)
        await self.test_current_host_receives_only_exact_transport_user_identity()
        self.assertIs(task_request_current(),False)

    async def test_fixed_host_session_store_scope_path_and_callbacks_cannot_be_replaced(self):
        original_store=self.host.store;original_session=self.host.session;original_path=original_store.path
        original_project=original_store.project;original_callback=self.host.environment
        cases=[lambda:setattr(self.host,'store',TaskStore(original_path,'dsh','fixture')),
            lambda:setattr(self.host,'store',TaskStore(original_path,'dsh','other')),
            lambda:setattr(self.host,'session','sibling'),lambda:setattr(original_store,'path',original_path.parent/'other.sqlite3'),
            lambda:setattr(original_store,'project','other'),lambda:setattr(self.host,'environment',lambda:dict(build='A',attempt=1))]
        for mutate in cases:
            self.host.store=original_store;self.host.session=original_session;original_store.path=original_path
            original_store.project=original_project;self.host.environment=original_callback
            mutate()
            with self.assertRaises(PermissionError):await self.call('continue',{})
        self.assertEqual(self.calls,[])

    async def test_parent_callback_replacing_same_scope_host_store_is_rechecked(self):
        runtime,live=self.runtime();old=self.host.store
        async def replace_store():self.host.store=TaskStore(old.path,'dsh','fixture');return True
        runtime.permissions.recheck_parent=replace_store
        with self.assertRaises(PermissionError):await dispatch_task_call(runtime,self.binding,dict(operation='continue',input={}))
        self.assertEqual(self.calls,[])

    async def test_worker_delivery_rejects_replaced_binding_storage_or_session(self):
        from memory_guard.dsh_worker import ProjectWorker,WorkerBindings
        worker=ProjectWorker(Path('unused-bootstrap'))
        scope=SimpleNamespace(client='dsh',project='fixture')
        storage=SimpleNamespace(scope=scope,bank='bank',scope_identity='stamp')
        worker.task_binding=self.binding;worker.task_storage=storage
        worker.bindings=WorkerBindings(storage,tasks=self.binding)
        worker.binding=dict(client='dsh',project='fixture',bank='bank',scope_identity='stamp')
        self.assertTrue(worker.task_current())
        worker.bindings=WorkerBindings(storage,tasks=TaskWorkerBindings(self.host))
        self.assertFalse(worker.task_current())
        worker.bindings=WorkerBindings(SimpleNamespace(scope=scope,bank='bank',scope_identity='stamp'),tasks=self.binding)
        self.assertFalse(worker.task_current())
        worker.bindings=WorkerBindings(storage,tasks=self.binding)
        self.host.session='replaced';self.assertFalse(worker.task_current())


    async def test_host_identity_replacement_cannot_reuse_old_task_binding(self):
        original=self.host
        other=TaskCardSelectionHost(self.store,session=original.session,is_current=original.is_current,
            environment=original.environment,action_for=original.action_for,create_execution=original.create_execution,
            execution_for=original.execution_for,probe=original.probe)
        forged=[]
        other.receive=lambda event:forged.append(event)or{'status':'forged'}
        object.__setattr__(self.binding,'host',other)
        self.assertFalse(self.binding.current())
        with self.assertRaises(PermissionError):
            await self.call('receive',dict(session='fixed-session',turn='turn',source='sdk',text='继续',reply_to=''))
        self.assertEqual(forged,[])

    async def test_bound_host_method_replacement_cannot_skip_live_checks(self):
        for name in ('receive','propose_selected','request','approve_card','close'):
            old=getattr(self.host,name);forged=[]
            setattr(self.host,name,lambda *a,**k:forged.append(True)or{'status':'forged'})
            self.assertFalse(self.binding.current())
            with self.assertRaises(PermissionError):
                await self.call('receive',dict(session='fixed-session',turn='turn',source='sdk',text='继续',reply_to=''))
            self.assertEqual(forged,[]);setattr(self.host,name,old)
        self.assertTrue(self.binding.current())

if __name__=='__main__':unittest.main(verbosity=2)
