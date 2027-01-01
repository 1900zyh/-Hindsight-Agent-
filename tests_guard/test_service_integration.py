"""Registration and boundary tests without engine I/O."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch
from uuid import uuid4

from memory_guard import Claim,Ledger,Scope
from memory_guard.pages import Pages
from memory_guard.hindsight import HindsightSources,SourceSpec


class ServiceRegistration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from memory_guard.service_integration import ServiceCandidateValidator,ServicePage,GuardedPageService
        self.Page,self.Service = ServicePage,GuardedPageService
        self.home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('dsh','synthetic-project')
        self.ledger = Ledger(self.home,self.scope,create=True)
        self.pages = Pages(self.ledger)
        self.claim = Claim('driver','version')
        self.spec = SourceSpec(self.scope,'synthetic-bank',self.claim,'7','document','r1',str(uuid4()))
        self.ledger.record(self.claim,event_id='initial',kind='world',value='7',source=self.spec.source)
        self.pages.register('page',[self.claim])
        self.validator = ServiceCandidateValidator({})
        self.engine = SimpleNamespace(_operation_validator=self.validator,refresh_mental_model=AsyncMock())
        self.sources = HindsightSources(object(),object(),self.scope,'synthetic-bank')
        self.sources.resolve = AsyncMock(return_value={'status':'verified'})
        self.page = self.Page('page','Progress',(self.spec,))
        self.options = dict(engine=self.engine,validator=self.validator,pages=self.pages,sources=self.sources,
            request_context=object(),registrations=(self.page,))

    def service(self,**options):
        service=self.Service(**{**self.options,**options})
        self.addCleanup(service.close)
        return service

    def test_empty_list_or_duplicate_source_manifest_rejected(self):
        for specs in ([],(),(self.spec,self.spec)):
            with self.assertRaises(ValueError):self.Page('page','Progress',specs)
        with self.assertRaises(ValueError):self.Page('page',' ',(self.spec,))

    def test_requires_distinct_reader_engine_and_bound_constructor_validator(self):
        with self.assertRaises(ValueError):self.service(sources=HindsightSources(self.engine,object(),self.scope,'synthetic-bank'))
        with self.assertRaises(ValueError):self.service(engine=SimpleNamespace(_operation_validator=None))

    def test_duplicate_registration_fails_without_rebinding(self):
        self.service()
        previous=self.validator._service_pages.copy()
        with self.assertRaises(ValueError):self.service()
        self.assertEqual(self.validator._service_pages,previous)

    def test_mixed_scope_registration_is_rejected_before_any_binding(self):
        foreign=replace(self.spec,bank_id='foreign')
        with self.assertRaises(ValueError):
            self.service(registrations=(self.page,self.Page('other','Other',(foreign,))))
        self.assertFalse(getattr(self.validator,'_service_pages',{}))

    def test_failed_second_registration_restores_entire_previous_registry(self):
        self.pages.register('second',[self.claim])
        original=self.validator.register_service_page
        def fails(bank,page,pages,sources):
            original(bank,page,pages,sources)
            if page.page_id=='second':raise RuntimeError('synthetic registration failure')
        self.validator.register_service_page=fails
        with self.assertRaises(RuntimeError):
            self.service(registrations=(self.page,self.Page('second','Other',(self.spec,))))
        self.assertFalse(hasattr(self.validator,'_service_pages'))
        self.assertFalse(hasattr(self.validator,'_guard_bindings'))

    async def test_observed_denial_cannot_retry_when_callback_later_returns_true(self):
        service=self.service();calls=[]
        def authorization():calls.append(1);return len(calls)>1
        with self.assertRaises(PermissionError):await service.refresh('page',is_authorized=authorization)
        self.assertEqual(calls,[1])
        self.engine.refresh_mental_model.assert_not_awaited()

    async def test_close_during_empty_queue_lookup_cannot_return_idle(self):
        service=self.service()
        def closes(**kwargs):service.close();return []
        with patch.object(self.pages,'pending',closes):
            with self.assertRaises(PermissionError):await service.step(is_authorized=lambda:True)

    async def test_close_during_initial_draft_lookup_prevents_later_source_reads(self):
        service=self.service()
        original=self.pages.draft
        def closes(*args):service.close();return original(*args)
        with patch.object(self.pages,'draft',closes),patch.object(self.pages,'invalidate') as invalidate:
            with self.assertRaises(PermissionError):await service.refresh('page',is_authorized=lambda:True)
            invalidate.assert_not_called()
        self.sources.resolve.assert_not_awaited()

    async def test_authorization_revoked_during_source_lookup_stops_before_generation(self):
        service=self.service();allowed=True
        async def revoke(spec):
            nonlocal allowed
            allowed=False
            return {'status':'verified'}
        self.sources.resolve=AsyncMock(side_effect=revoke)
        with self.assertRaises(PermissionError):await service.refresh('page',is_authorized=lambda:allowed)
        self.engine.refresh_mental_model.assert_not_awaited()

    async def test_unknown_page_cannot_select_engine_io(self):
        service=self.service()
        with self.assertRaises(ValueError):await service.refresh('foreign',is_authorized=lambda:True)
        self.engine.refresh_mental_model.assert_not_awaited()

    async def test_false_async_and_closing_authorization_cannot_start_generation(self):
        service=self.service()
        async def asynchronous():return True
        def closes():service.close();return True
        for authorize in (lambda:False,asynchronous,closes):
            with self.assertRaises(PermissionError):await service.refresh('page',is_authorized=authorize)
        self.engine.refresh_mental_model.assert_not_awaited()

    async def test_source_failure_or_incomplete_manifest_blocks_generation(self):
        service=self.service()
        self.sources.resolve.return_value={'status':'missing_document'}
        self.assertEqual((await service.refresh('page',is_authorized=lambda:True))['status'],'missing_evidence')
        self.engine.refresh_mental_model.assert_not_awaited()

    async def test_trusted_manifest_replacement_keeps_scope_and_name_fixed(self):
        service=self.service()
        for page in (self.Page('foreign','Progress',(self.spec,)),self.Page('page','Changed',(self.spec,)),
                self.Page('page','Progress',(replace(self.spec,bank_id='other'),))):
            with self.assertRaises(ValueError):await service.replace_manifest(page)
        next_page=self.Page('page','Progress',(replace(self.spec,revision='r2'),))
        await service.replace_manifest(next_page)
        self.assertIs(service.registrations['page'],next_page)
        self.assertIsNone(await self.validator.check_sources('synthetic-bank','page'))

    async def test_closed_service_validator_rejects_direct_later_refresh_candidate(self):
        service=self.service();service.close()
        context=SimpleNamespace(bank_id='synthetic-bank',mental_model_id='page',name='Progress',
            candidate_content='driver / version = 7',attempt=0)
        decision=await self.validator.validate_mental_model_candidate(context)
        self.assertFalse(decision.allowed);self.assertFalse(decision.retry)
        with self.assertRaises(PermissionError):await service.replace_manifest(self.page)
