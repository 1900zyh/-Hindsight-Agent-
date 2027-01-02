"""Synthetic permissions and publishers around real local maintenance stores."""
import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.async_maintenance import AsyncMaintenance
from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.pages import Pages
from memory_guard.service_integration import GuardedPageService, ServiceCandidateValidator, ServicePage
from memory_guard.maintenance_worker_permissions import MaintenanceWorkerBindings, dispatch_maintenance_call,check_maintenance_response


def engines(validator):
    from memory_guard.maintenance_usage import MaintenanceUsageExtension
    from hindsight_api.extensions.model_call import ModelCallRecorder
    async def noop(*args,**kwargs):
        return None
    def engine():
        value = SimpleNamespace(_initialized=True,closed=False,_operation_validator=None,
            _model_call_extension=None,_model_call_recorder=None)
        async def close():
            value.closed = True
        value.close = close
        for name in ('refresh_mental_model','get_document','get_memory_unit','list_memory_units','get_mental_model'):
            setattr(value,name,noop)
        return value
    writer, reader = engine(), engine()
    writer._operation_validator = validator
    writer._model_call_extension = MaintenanceUsageExtension({})
    writer._model_call_recorder = ModelCallRecorder(writer._model_call_extension)
    return writer, reader


class MaintenanceDispatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix='maintenance-dispatch-')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.scope = Scope('dsh','maintenance-fixture')
        self.ledger = Ledger(self.home/'ledger-home',self.scope,create=True,clock=lambda:1)
        self.claim = Claim('driver','version')
        self.spec = SourceSpec(self.scope,'fixed-bank',self.claim,'7','document','v1',str(uuid4()))
        self.ledger.record(self.claim,event_id='current',source=self.spec.source,kind='world',value='7',delay=0)
        self.pages = Pages(self.ledger)
        self.pages.register('progress',[self.claim])
        self.validator = ServiceCandidateValidator({})
        self.writer, self.reader = engines(self.validator)
        self.sources = HindsightSources(self.reader,object(),self.scope,'fixed-bank')
        self.service = GuardedPageService(engine=self.writer,validator=self.validator,pages=self.pages,
            sources=self.sources,request_context=object(),registrations=(ServicePage('progress','版本进度',(self.spec,)),))
        self.worker = AsyncMaintenance(self.ledger,bank_id='fixed-bank',daily_limit=100,per_refresh=10,
            page_names={'progress':'版本进度'})
        self.live = SimpleNamespace(current=True,allowed=True,queries=0,hook=None)
        self.published = []
        self.publication_hook = None
        self.saved_current = []
        async def publish(draft,cap,key,capture,*,is_authorized):
            self.published.append(draft.page)
            self.saved_current.append(is_authorized)
            capture.record(call_id='generation-'+str(len(self.published)),bank='fixed-bank',input_tokens=2,output_tokens=1)
            if self.publication_hook is not None:
                await self.publication_hook()
            snapshot = replace(draft,refreshed='2027-01-02T00:00:01Z')
            return snapshot,snapshot
        self.service.publish_for_maintenance = publish
        self.binding = MaintenanceWorkerBindings(self.worker,self.service,lambda:self.live.current)

    async def asyncSetUp(self):
        async def parent():
            self.live.queries += 1
            if self.live.hook is not None:
                await self.live.hook()
            await asyncio.sleep(0)
            return self.live.allowed
        self.runtime = SimpleNamespace(loop=asyncio.get_running_loop(),
            permissions=SimpleNamespace(current=lambda:self.live.current,recheck_parent=parent))

    async def call(self, payload=None, **kwargs):
        return await dispatch_maintenance_call(self.runtime,self.binding,
            payload if payload is not None else dict(operation='step',input={}),**kwargs)

    async def test_one_due_page_uses_existing_usage_then_next_request_is_idle(self):
        self.assertTrue(self.binding.current())
        self.assertEqual((await self.call())['status'],'verified')
        self.assertEqual((await self.call())['status'],'idle')
        self.assertEqual(self.published,['progress'])
        self.assertEqual(self.worker.usage(),dict(charged=3,requests=1,uncertain=0))
        self.assertTrue(self.pages.progress('current')['pages_verified'])
        self.assertGreater(self.live.queries,0)

    async def test_payload_cannot_choose_target_path_scope_or_budget(self):
        for key in ('page','task','path','scope','bank','session','budget','expected'):
            with self.subTest(key=key),self.assertRaises(ValueError):
                await self.call(dict(operation='step',input={key:'untrusted'}))
        for payload in ({},dict(operation='run',input={}),dict(operation='step',input=[]),
                dict(operation='step',input={},extra=True)):
            with self.assertRaises(ValueError):
                await self.call(payload)
        self.assertEqual(self.published,[])

    async def test_wrong_binding_and_no_configuration_refuse(self):
        for value in (None,object()):
            with self.assertRaises(ValueError):
                await dispatch_maintenance_call(self.runtime,value,dict(operation='step',input={}))
        from memory_guard.dsh_worker import WorkerBindings
        self.assertIsNone(WorkerBindings(object()).maintenance)

    async def test_delivered_cancel_prevents_parent_query_or_publication(self):
        self.live.current = False
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.live.queries,0)
        self.assertEqual(self.published,[])

    async def test_nonliteral_parent_answer_refuses_before_request(self):
        for value in (False,1,None,'true'):
            self.live.allowed = value
            with self.subTest(value=value),self.assertRaises(PermissionError):
                await self.call()
        self.assertEqual(self.published,[])

    async def test_parent_revoke_at_publish_boundary_keeps_pending_and_unknown_usage(self):
        async def revoke():
            if self.live.queries == 2:
                self.live.allowed = False
        self.live.hook = revoke
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.published,[])
        self.assertEqual(self.worker.usage(),dict(charged=10,requests=1,uncertain=1))
        self.assertTrue(self.worker.paused())

    async def test_parent_revoke_after_publication_settles_actual_usage_without_verification(self):
        async def revoke():
            self.live.allowed = False
        self.publication_hook = revoke
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.worker.usage(),dict(charged=3,requests=1,uncertain=0))
        self.assertFalse(self.pages.progress('current')['pages_verified'])

    async def test_saved_authorization_expires_when_request_finishes(self):
        await self.call()
        self.assertIs(self.saved_current[0](),False)

    async def test_worker_budget_mutation_is_refused_before_publication(self):
        self.worker.maximum = 1000
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.published,[])

    async def test_service_callback_replacement_is_refused_before_invocation(self):
        called = []
        async def forged(*args,**kwargs):
            called.append(True)
        self.service.publish_for_maintenance = forged
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(called,[])

    async def test_binding_current_method_replacement_does_not_grant_permission(self):
        object.__setattr__(self.binding,'current',lambda:True)
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.published,[])

    async def test_final_policy_callback_mutation_is_detected(self):
        def changed():
            self.worker.maximum = 1000
            return True
        self.runtime.permissions.current = changed
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.published,[])

    async def test_same_object_manifest_field_mutation_is_detected(self):
        object.__setattr__(self.spec,'value','99')
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.published,[])

    async def test_permission_object_replacement_during_parent_await_is_detected(self):
        async def replace_permissions():
            self.runtime.permissions = SimpleNamespace(current=lambda:True,recheck_parent=lambda:True)
        self.live.hook = replace_permissions
        with self.assertRaises(PermissionError):
            await self.call()
        self.assertEqual(self.published,[])

    async def test_parent_timeout_refuses_before_publication(self):
        async def wait():
            await asyncio.sleep(10)
        self.live.hook = wait
        with self.assertRaises(PermissionError):
            await self.call(timeout=.01)
        self.assertEqual(self.published,[])

    async def test_cancel_joins_actual_cleanup_even_after_repeated_cancel(self):
        entered,cleaning,release = asyncio.Event(),asyncio.Event(),asyncio.Event()
        async def held():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
        self.publication_hook = held
        work = asyncio.create_task(self.call())
        await asyncio.wait_for(entered.wait(),1)
        work.cancel()
        await asyncio.wait_for(cleaning.wait(),1)
        for _ in range(3):
            work.cancel()
            await asyncio.sleep(.001)
            self.assertFalse(work.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertEqual(self.worker.usage(),dict(charged=3,requests=1,uncertain=0))
        self.assertTrue(self.pages.pending())

    async def test_concurrent_request_cannot_duplicate_existing_publication(self):
        entered,release = asyncio.Event(),asyncio.Event()
        async def held():
            entered.set()
            await release.wait()
        self.publication_hook = held
        work = asyncio.create_task(self.call())
        await asyncio.wait_for(entered.wait(),1)
        second = await self.call()
        self.assertEqual(second['status'],'busy')
        release.set()
        self.assertEqual((await work)['status'],'verified')
        self.assertEqual(self.published,['progress'])

    async def test_newer_correction_while_publishing_preserves_new_pending(self):
        async def correct():
            self.ledger.record(self.claim,event_id='newer',source='new-user',kind='user',value='8',
                action='correct',expected=self.ledger.revision)
        self.publication_hook = correct
        self.assertEqual((await self.call())['status'],'superseded')
        self.assertEqual(self.ledger.resolve(self.claim)['value'],'8')
        self.assertTrue(self.pages.pending())

    async def test_final_parent_callback_correction_refuses_old_success_response(self):
        async def correct():
            if self.live.queries==5:
                self.ledger.record(self.claim,event_id='final-correction',source='current-user',kind='user',value='8',
                    action='correct',expected=self.ledger.revision)
        self.live.hook=correct
        with self.assertRaisesRegex(PermissionError,'result changed'):await self.call()
        self.assertEqual(self.ledger.resolve(self.claim)['value'],'8')
        self.assertTrue(self.pages.pending())

    async def test_final_delivery_rechecks_usage_and_public_payload_without_private_wire_fields(self):
        import json
        result=await self.call()
        self.assertTrue(check_maintenance_response(self.binding,result))
        self.assertEqual(set(json.loads(json.dumps(result))),{'status','revision','usage','pending'})
        result['pending']=99
        self.assertFalse(check_maintenance_response(self.binding,result))
        result['pending']=0
        self.assertTrue(check_maintenance_response(self.binding,result))
        with self.ledger.connect(write=True)as db:db.execute("INSERT INTO usage VALUES(0,'late-change',1,1)")
        self.assertFalse(check_maintenance_response(self.binding,result))

    async def test_final_delivery_rechecks_callback_mutation_after_earlier_valid_result(self):
        result=await self.call()
        def changed():
            self.worker.maximum=999
            return True
        object.__setattr__(self.binding,'is_current',changed)
        self.assertFalse(check_maintenance_response(self.binding,result))

    async def test_final_snapshot_clock_callback_cannot_change_fixed_source_binding(self):
        armed=False
        def clock():
            if armed:self.sources.bank='foreign'
            return 1
        self.ledger.clock=clock
        self.binding=MaintenanceWorkerBindings(self.worker,self.service,lambda:self.live.current)
        result=await self.call();armed=True
        self.assertFalse(check_maintenance_response(self.binding,result))


def load_tests(loader,tests,pattern):
    return unittest.TestSuite(MaintenanceDispatchTests(n) for n in vars(MaintenanceDispatchTests) if n.startswith('test_'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
