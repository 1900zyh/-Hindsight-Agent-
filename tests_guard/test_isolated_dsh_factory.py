"""Explicit factory boundaries using scripted engine objects and local stores."""
import asyncio,ast,importlib.util,json,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch
from memory_guard.isolated_dsh_factory import create_worker
from memory_guard.dsh_worker import WorkerBindings


class FactoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.home=self.root/'home';self.home.mkdir()
        self.work=self.root/'worker';self.work.mkdir()
        self.binding=dict(client='dsh',project='factory-fixture',bank='factory-bank',scope_identity='fixed-scope')
        self.row=dict(event_id='mapped-six',original='driver / version = 6',revision='v1',
            claim=dict(subject='driver',attribute='version'),value='6',fact_text='The driver version is 6.',action='fact',expected=0)
        self.manifest=self.root/'mapping.json';self.write_manifest()
        self.builder=self.root/'engine.py'
        self.builder.write_text('async def create_engine(options):\n import factory_unit_holder\n return factory_unit_holder.engine\n')
        self.fact=str(uuid4());self.calls=[]
        test=self
        class Engine:
            closed=False
            async def close(self):self.closed=True
            async def list_memory_units(self,bank,**kwargs):
                test.calls.append('list')
                if test.on_list:await test.on_list()
                return dict(total=len(test.units),offset=0,items=list(test.units))
            async def get_memory_unit(self,bank,ref,**kwargs):
                test.calls.append('unit');return next((u for u in test.units if u['id']==ref),None)
            async def get_document(self,doc,bank,**kwargs):
                test.calls.append('doc');return test.doc
        self.engine=Engine();self.on_list=None
        self.units=[dict(id=self.fact,document_id='doc-six',text=self.row['fact_text'],type='world',
            state='valid',invalidated_at=None,metadata=dict(client='dsh',project='factory-fixture',revision='v1'))]
        self.doc=dict(id='doc-six',bank_id='factory-bank',original_text=self.row['original'],
            document_metadata=dict(client='dsh',project='factory-fixture',revision='v1'))
        self.allowed=True
        self.permissions=SimpleNamespace(active=True,admission_current=lambda a:self.allowed,read_current=lambda:self.allowed)
        self.runtime=SimpleNamespace(binding=self.binding,permissions=self.permissions,options=dict(root=str(self.work),
            gateway_home=str(self.home),manifest=str(self.manifest),engine_factory=str(self.builder),
            engine_options=dict(synthetic='one',credential='UNIT_SECRET')))
        self.patch1=patch.dict(sys.modules,{'memory_guard_worker':SimpleNamespace(WorkerBindings=WorkerBindings),
            'factory_unit_holder':SimpleNamespace(engine=self.engine)})
        self.patch1.start();self.addCleanup(self.patch1.stop)
    def write_manifest(self):
        self.manifest.write_text(json.dumps(dict(format='trusted-dsh-source-manifest-v1',binding=self.binding,mappings=[self.row])))
    async def compose(self):
        bindings=await create_worker(self.runtime);self.addAsyncCleanup(bindings.close)
        from memory_guard.turns import HostTurn,turn_key
        from memory_guard.privacy import PrivacyStore
        turn=HostTurn('dsh','dsh',self.binding['project'],'unit-original','user',self.row['original'],version='v1')
        box=bindings.storage.outbox
        result=box.enqueue(turn,recheck=lambda:True)
        self.assertIn(result['status'],('pending','stored','duplicate','queued'))
        box._state(turn.turn_id,'stored')
        with PrivacyStore(box.policy,'dsh',readonly=True)as policy:
            self.turn_ref=policy.turn_ref(turn_key(turn.project,turn.turn_id))
        doc='turn-'+self.turn_ref
        self.doc['id']=doc
        for unit in self.units:unit['document_id']=doc
        return bindings
    def scope(self):return dict(client='dsh',project='factory-fixture',home=str(self.home),branch='',zone='')
    async def context(self,bindings):
        reads=bindings.create_reads(1)
        result=await reads.request(self.scope(),'context','driver 当前版本号是多少？',recheck=lambda:self.allowed)
        return reads,result
    def test_import_has_no_top_level_effects(self):
        path=Path(__file__).parents[1]/'memory_guard/isolated_dsh_factory.py'
        tree=ast.parse(path.read_text())
        self.assertTrue(all(isinstance(n,(ast.Expr,ast.AsyncFunctionDef))for n in tree.body))
        self.assertTrue(all(not isinstance(n,ast.Call)for n in tree.body))
    async def test_host_fact_text_resolves_and_binding_file_contains_no_raw_engine_options(self):
        bindings=await self.compose();reads,value=await self.context(bindings)
        self.assertIn('"值":"6"',value['context'])
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        pin=(self.work/'factory-binding.json').read_text()
        self.assertNotIn('UNIT_SECRET',pin);self.assertNotIn('credential',pin)
    async def test_wrong_scope_fails_before_engine_or_local_identity(self):
        self.runtime.binding=dict(self.binding,bank='wrong-bank')
        with self.assertRaises(ValueError):await create_worker(self.runtime)
        self.assertFalse((self.work/'factory-binding.json').exists());self.assertFalse(self.calls)
    async def test_revoked_or_child_permission_does_not_read_engine(self):
        bindings=await self.compose();self.allowed=False
        with self.assertRaises((ValueError,PermissionError)):
            await self.context(bindings)
        self.assertEqual(self.calls,[])
    async def test_manifest_change_between_context_and_revision_rejects_pair(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        self.manifest.write_text(self.manifest.read_text()+' ')
        with self.assertRaises((PermissionError,ValueError)):
            await reads.request(self.scope(),'revision','',recheck=lambda:True)
    async def test_permission_lost_during_await_prevents_ledger_mapping(self):
        bindings=await self.compose()
        async def revoke():self.allowed=False
        self.on_list=revoke
        with self.assertRaises((ValueError,PermissionError)):await self.context(bindings)
        self.assertEqual(bindings.storage.ledger.revision,0)
    async def test_deleted_original_returns_unknown_and_never_cached_value(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        self.doc=None
        _,value=await self.context(bindings)
        self.assertNotIn('"值"',value['context']);self.assertIn('待核验',value['context'])
    async def test_restart_rechecks_same_binding_without_duplicate_revision(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        await bindings.close()
        again=await self.compose();reads,value=await self.context(again)
        self.assertIn('"值":"6"',value['context']);self.assertEqual(again.storage.ledger.revision,1)
    async def test_restart_different_manifest_refused(self):
        await self.compose();self.row['event_id']='changed';self.write_manifest()
        with self.assertRaisesRegex(ValueError,'restart binding'):await create_worker(self.runtime)
    async def test_parent_eof_active_false_revokes_existing_reader(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        self.permissions.active=False
        with self.assertRaises((PermissionError,ValueError)):
            await reads.request(self.scope(),'revision','',recheck=lambda:True)
    async def test_engine_closed_if_storage_construction_fails(self):
        with patch('memory_guard.dsh_storage.DshHostStorage',side_effect=RuntimeError('synthetic')):
            with self.assertRaises(RuntimeError):await create_worker(self.runtime)
        self.assertTrue(self.engine.closed)
    async def test_unowned_bank_document_never_qualifies_a_mapping(self):
        bindings=await self.compose()
        with bindings.storage.outbox._db(write=True)as db:db.execute('DELETE FROM originals')
        self.units[0]['document_id']='unowned-document';self.doc['id']='unowned-document'
        _,value=await self.context(bindings)
        self.assertEqual(bindings.storage.ledger.revision,0)
        self.assertNotIn('"值"',value['context']);self.assertEqual(self.calls,[])
    async def test_blocked_original_before_and_after_mapping_cannot_reenter(self):
        from memory_guard.privacy import PrivacyStore
        from memory_guard.turns import turn_key
        bindings=await self.compose();reads,_=await self.context(bindings)
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        with bindings.storage.ledger.connect()as db:
            payload=json.loads(db.execute('SELECT payload FROM events').fetchone()[0])
        self.assertEqual(payload['turn_ref'],self.turn_ref)
        with PrivacyStore(bindings.storage.outbox.policy,'dsh')as policy:
            policy.block(turn_key(self.binding['project'],'unit-original'))
        _,value=await self.context(bindings)
        self.assertNotIn('"值"',value['context'])
        await bindings.close()
        close=(self.work/'factory-close.json').read_text()
        self.assertNotIn('The driver',close);self.assertNotIn('driver / version',close)
    async def test_blocked_prior_to_first_context_never_creates_event(self):
        from memory_guard.privacy import PrivacyStore
        from memory_guard.turns import turn_key
        bindings=await self.compose()
        with PrivacyStore(bindings.storage.outbox.policy,'dsh')as policy:
            policy.block(turn_key(self.binding['project'],'unit-original'))
        _,value=await self.context(bindings)
        self.assertEqual(bindings.storage.ledger.revision,0)
        self.assertNotIn('"值"',value['context']);self.assertEqual(self.calls,[])
    async def test_read_guards_run_before_source_side_effects(self):
        bindings=await self.compose()
        reads=bindings.create_reads(1)
        with self.assertRaises(PermissionError):
            await reads.request(dict(self.scope(),project='foreign'),'context','driver',recheck=lambda:True)
        self.assertEqual(self.calls,[]);self.assertEqual(bindings.storage.ledger.revision,0)
        reads.close()
        with self.assertRaises(PermissionError):
            await reads.request(self.scope(),'context','driver',recheck=lambda:True)
        self.assertEqual(self.calls,[])
        reads=bindings.create_reads(2);self.allowed=False
        with self.assertRaises(PermissionError):
            await reads.request(self.scope(),'context','driver',recheck=lambda:True)
        self.assertEqual(self.calls,[])
    async def test_prepare_context_contract_and_overlap_use_existing_read_guard(self):
        bindings=await self.compose();reads=bindings.create_reads(1)
        entered=asyncio.Event();release=asyncio.Event()
        async def prepare(*,recheck):
            self.assertTrue(recheck());entered.set();await release.wait();self.assertTrue(recheck())
        reads._prepare_context=prepare
        first=asyncio.create_task(reads.request(self.scope(),'context','driver',recheck=lambda:True))
        await entered.wait()
        with self.assertRaises(RuntimeError):
            await reads.request(self.scope(),'context','driver',recheck=lambda:True)
        release.set();await first
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        async def false_result(**kwargs):return False
        reads._prepare_context=false_result
        with self.assertRaises(ValueError):
            await reads.request(self.scope(),'context','driver',recheck=lambda:True)
        reads._prepare_context=lambda **kwargs:False
        with self.assertRaises(TypeError):
            await reads.request(self.scope(),'context','driver',recheck=lambda:True)
    async def test_prepare_cancellation_cleans_pair_and_allows_next_attempt(self):
        bindings=await self.compose();reads=bindings.create_reads(1)
        entered=asyncio.Event()
        async def prepare(*,recheck):entered.set();await asyncio.Event().wait()
        reads._prepare_context=prepare
        call=asyncio.create_task(reads.request(self.scope(),'context','driver',recheck=lambda:True))
        await entered.wait();call.cancel()
        with self.assertRaises(asyncio.CancelledError):await call
        self.assertIsNone(reads._reader);self.assertFalse(reads._busy)
        reads._prepare_context=None
        await reads.request(self.scope(),'context','driver',recheck=lambda:True)


if __name__=='__main__':unittest.main(verbosity=2)
