"""Explicit factory startup and cleanup using synthetic owned engines."""
from dataclasses import asdict
import asyncio
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memory_guard import Claim,Ledger,Scope
from memory_guard.dsh_worker import WorkerBindings
from memory_guard.hindsight import SourceSpec
from memory_guard.isolated_dsh_maintenance_factory import create_worker

ENGINE = '''
import asyncio
from tests_guard.test_maintenance_worker_permissions import engines
from hindsight_api.tracing import get_span_recorder
async def create_engines(options,*,validator):
    writer,reader=engines(validator)
    recorder=writer._model_call_recorder
    get_span_recorder().register(recorder)
    close=writer.close
    async def shutdown():
        if options.get('close_signal'):
            import sys
            state=sys.modules['_maintenance_factory_close_fixture']
            state.entered.set()
            await state.release.wait()
        await close()
        get_span_recorder().unregister(recorder)
        if options.get('fail_close'):raise RuntimeError('synthetic cleanup failure')
    writer.close=shutdown
    return writer,reader
'''

class MaintenanceFactoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home=Path(self.enterContext(TemporaryDirectory(prefix='guard-maintenance-factory-')))
        self.root=self.home/'worker';self.root.mkdir()
        self.scope=Scope('dsh','factory-fixture');self.ledger=Ledger(self.home/'ledger',self.scope,create=True)
        self.spec=SourceSpec(self.scope,'fixed-bank',Claim('driver','version'),'7','document','v1','00000000-0000-4000-8000-000000000001')
        self.engine=self.home/'engine.py';self.engine.write_text(ENGINE,encoding='utf8')
        self.manifest=self.home/'manifest.json';self.manifest.write_text(json.dumps([dict(page_id='progress',name='版本进度',sources=[asdict(self.spec)])],ensure_ascii=False),encoding='utf8')
        self.options=dict(root=str(self.root),ledger_home=str(self.home/'ledger'),engine_factory=str(self.engine),engine_options={},
            manifest=str(self.manifest),daily_limit=100,per_refresh=10,lease=30)
        self.permissions=SimpleNamespace(active=True,current=lambda:True,recheck_parent=lambda:True)
        self.runtime=SimpleNamespace(options=self.options,binding=dict(client='dsh',project=self.scope.project,bank='fixed-bank',scope_identity='identity'),permissions=self.permissions)
        self.enterContext(patch.dict(sys.modules,{'memory_guard_worker':SimpleNamespace(WorkerBindings=WorkerBindings)}))

    async def test_startup_creates_only_fixed_optional_binding_without_refresh_or_usage(self):
        binding=await create_worker(self.runtime)
        try:
            self.assertTrue(binding.maintenance.authorized());self.assertIsNone(binding.create_reads);self.assertIsNone(binding.tasks)
            self.assertEqual(binding.maintenance.worker.usage(),dict(charged=0,requests=0,uncertain=0))
            pending=binding.maintenance.worker.pages.pending()
            self.assertEqual([(row['page'],row['rev'],row['state'])for row in pending],[('progress',0,'pending')])
            self.assertTrue((self.root/'maintenance-factory-binding.json').is_file())
        finally:await binding.close()
        self.assertFalse(binding.maintenance.authorized())
        self.assertTrue(json.loads((self.root/'maintenance-factory-close.json').read_text())['closed'])

    async def test_engine_or_manifest_file_change_invalidates_loaded_binding(self):
        for file in(self.engine,self.manifest):
            with self.subTest(file=file.name):
                binding=await create_worker(self.runtime);raw=file.read_bytes()
                try:
                    file.write_bytes(raw+b' ')
                    self.assertFalse(binding.maintenance.authorized())
                finally:
                    file.write_bytes(raw);await binding.close()

    async def test_same_restart_identity_preserves_usage_and_changed_budget_is_refused(self):
        first=await create_worker(self.runtime);await first.close()
        second=await create_worker(self.runtime);await second.close()
        self.options['per_refresh']=11
        with self.assertRaisesRegex(ValueError,'restart maintenance binding changed'):await create_worker(self.runtime)

    async def test_current_parent_runtime_binding_and_permission_object_are_rechecked(self):
        binding=await create_worker(self.runtime)
        try:
            self.runtime.binding['bank']='foreign';self.assertFalse(binding.maintenance.authorized())
            self.runtime.binding['bank']='fixed-bank'
            self.runtime.permissions=SimpleNamespace(active=True,current=lambda:True,recheck_parent=lambda:True)
            self.assertFalse(binding.maintenance.authorized())
        finally:await binding.close()

    async def test_missing_or_extra_startup_options_and_nonnumeric_limits_are_rejected(self):
        for change in(dict(extra=True),dict(per_refresh=True),dict(daily_limit=0),dict(engine_factory='relative.py')):
            with self.subTest(change=change):
                with self.assertRaises((ValueError,FileNotFoundError)):await create_worker(SimpleNamespace(options={**self.options,**change},binding=self.runtime.binding,permissions=self.permissions))
        self.assertFalse((self.root/'maintenance-factory-binding.json').exists())

    async def test_foreign_source_duplicate_or_empty_page_manifest_fails_before_engine_import(self):
        original=json.loads(self.manifest.read_text(encoding='utf8'))
        changed=json.loads(json.dumps(original));changed[0]['sources'][0]['bank_id']='foreign'
        for value in([],original+original,changed):
            self.manifest.write_text(json.dumps(value),encoding='utf8')
            with self.assertRaises(ValueError):await create_worker(self.runtime)
        self.assertFalse((self.root/'maintenance-factory-binding.json').exists())

    async def test_failed_cleanup_receipt_does_not_report_closed(self):
        self.options['engine_options']['fail_close']=True
        binding=await create_worker(self.runtime)
        with self.assertRaisesRegex(RuntimeError,'synthetic cleanup failure'):await binding.close()
        self.assertFalse(json.loads((self.root/'maintenance-factory-close.json').read_text())['closed'])
        self.assertTrue(binding.maintenance.service.sources.engine.closed)

    async def test_cancelled_close_joins_owned_engines_before_returning(self):
        state=SimpleNamespace(entered=asyncio.Event(),release=asyncio.Event())
        self.enterContext(patch.dict(sys.modules,{'_maintenance_factory_close_fixture':state}))
        self.options['engine_options']['close_signal']=True
        binding=await create_worker(self.runtime)
        closing=asyncio.create_task(binding.close())
        await asyncio.wait_for(state.entered.wait(),1)
        for _ in range(3):
            closing.cancel();await asyncio.sleep(0)
            self.assertFalse(closing.done())
        self.assertFalse((self.root/'maintenance-factory-close.json').exists())
        state.release.set()
        with self.assertRaises(asyncio.CancelledError):await closing
        self.assertTrue(json.loads((self.root/'maintenance-factory-close.json').read_text())['closed'])
        self.assertTrue(binding.maintenance.service.sources.engine.closed)

if __name__=='__main__':unittest.main(verbosity=2)
