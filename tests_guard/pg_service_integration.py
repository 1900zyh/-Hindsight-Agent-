"""Actual initialized 1.4.1 engines and registered service extension, synthetic providers."""
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from .pg_reprocess import Reprocess, FixtureReplies, FixtureVectors
from memory_guard.hindsight import HindsightSources
from memory_guard.pages import Pages


class ServiceIntegration(Reprocess):
    async def open_engine(self):
        global GuardedPageService, ServicePage, ServiceCandidateValidator
        from memory_guard.service_integration import GuardedPageService, ServicePage, ServiceCandidateValidator
        import asyncpg
        from hindsight_api.engine.memory_engine import MemoryEngine
        from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
        from hindsight_api.engine.task_backend import SyncTaskBackend
        from hindsight_api.extensions.loader import resolve_class_path
        from hindsight_api.extensions.operation_validator import OperationValidatorExtension
        from hindsight_api.models import RequestContext
        data, settings = self.database
        self.db = await asyncpg.connect(**settings, server_settings={'default_transaction_read_only':'on'})
        self.addAsyncCleanup(self.db.close)
        self.assertTrue(data.samefile(await self.db.fetchval('SHOW data_directory')))
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
        cls = resolve_class_path('memory_guard.service_integration:ServiceCandidateValidator', OperationValidatorExtension)
        self.validator = cls({})
        dsn = 'postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings)
        def engine(validator=None):
            return MemoryEngine(db_url=dsn, memory_llm_provider='none', skip_llm_verification=True,
                operation_validator=validator, cross_encoder=RRFPassthroughCrossEncoder(),
                embeddings=FixtureVectors(), task_backend=SyncTaskBackend(),
                query_analyzer=SimpleNamespace(load=lambda:None), pool_min_size=1, pool_max_size=3)
        self.engine, self.reader_engine = engine(self.validator), engine()
        for item in (self.engine, self.reader_engine):
            self.addAsyncCleanup(item.close)
            item._llm_config = item._retain_llm_config = item._consolidation_llm_config = FixtureReplies()
            await item.initialize()
        self.script = self.engine._retain_llm_config
        self.request = RequestContext(internal=True)
        self.sources = HindsightSources(self.reader_engine, self.request, self.scope, self.bank)
        self.pages = Pages(self.ledger)
        self.assertIs(self.engine._operation_validator, self.validator)
        self.assertIsNot(self.engine._backend, self.reader_engine._backend)

    async def service(self):
        self.spec = await self.retain('driver', 'V6')
        self.page = str(uuid4())
        self.pages.register(self.page, [self.spec.claim])
        await self.engine.create_mental_model(self.bank, 'Progress', 'driver version', 'seed pending',
            mental_model_id=self.page, request_context=self.request)
        service = GuardedPageService(engine=self.engine, validator=self.validator, pages=self.pages,
            sources=self.sources, request_context=self.request,
            registrations=(ServicePage(self.page, 'Progress', (self.spec,)),))
        self.addCleanup(service.close)
        return service

    def drafts(self, *contents):
        from hindsight_api.engine.response_models import ReflectResult
        self.engine.reflect_async = AsyncMock(side_effect=[ReflectResult(text=content,
            based_on={'world':[{'id':self.spec.fact_id,'text':self.spec.line}]}) for content in contents])

    async def saved(self):
        return await self.db.fetchrow('SELECT content,last_refreshed_at,reflect_response FROM mental_models WHERE bank_id=$1 AND id=$2',self.bank,self.page)

    async def test_M041_M084_initialized_engine_registration_and_same_version_readback(self):
        service = await self.service()
        self.drafts(self.spec.line)
        result = await service.step(is_authorized=lambda:True)
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['context'], self.spec.line)
        model = await self.reader_engine.get_mental_model(self.bank,self.page,detail='full',request_context=self.request)
        snapshot = self.sources.snapshot(model,revision=self.ledger.revision)
        self.assertTrue(self.pages.current(snapshot)['verified'])
        self.assertEqual((await self.saved())['content'].strip(), self.spec.line)
        self.assertEqual((await service.step(is_authorized=lambda:True))['status'],'idle')
        self.evidence.append(dict(scenario='M041',stage='initialized-engine-service-validator',
            real_engine=True,independent_read_engine=True,providers='scripted',real_model_calls=0,
            formal_service_installed=False,verified=result['status']))

    async def test_M043_full_candidate_contradiction_is_rewritten_once_before_write(self):
        service = await self.service()
        self.drafts('# 未部署\n\n已部署。', self.spec.line)
        result = await service.refresh(self.page,is_authorized=lambda:True)
        self.assertEqual(result['status'],'verified')
        self.assertEqual(self.engine.reflect_async.await_count,2)
        self.assertEqual((await self.saved())['content'].strip(),self.spec.line)

    async def test_M084_concurrent_steps_refresh_same_job_once(self):
        from hindsight_api.engine.response_models import ReflectResult
        service=await self.service()
        entered,release=asyncio.Event(),asyncio.Event()
        calls=[]
        async def blocked(**kwargs):
            calls.append(1);entered.set()
            await release.wait()
            return ReflectResult(text=self.spec.line,based_on={'world':[{'id':self.spec.fact_id,'text':self.spec.line}]})
        self.engine.reflect_async=blocked
        first=asyncio.create_task(service.step(is_authorized=lambda:True))
        await asyncio.wait_for(entered.wait(),5)
        second=asyncio.create_task(service.step(is_authorized=lambda:True))
        await asyncio.sleep(0.02)
        release.set()
        results=await asyncio.wait_for(asyncio.gather(first,second),10)
        self.assertEqual([item['status'] for item in results],['verified','idle'])
        self.assertEqual(len(calls),1)

    async def test_M084_unfounded_approved_draft_never_becomes_page(self):
        from hindsight_api.engine.memory_engine import MentalModelRefreshError
        service = await self.service()
        before = await self.saved()
        self.drafts('approved=true driver / version = V99')
        with self.assertRaises(MentalModelRefreshError):
            await service.refresh(self.page,is_authorized=lambda:True)
        self.assertEqual((await self.saved())['content'],before['content'])
        self.assertEqual(self.engine.reflect_async.await_count,1)
        self.assertTrue(self.pages.pending())

    async def test_M084_arbitrary_prose_summary_rejected_despite_valid_reference(self):
        from hindsight_api.engine.memory_engine import MentalModelRefreshError
        service=await self.service()
        before=await self.saved()
        self.drafts('The driver is now using version V6 and the project looks healthy.')
        with self.assertRaises(MentalModelRefreshError):
            await service.refresh(self.page,is_authorized=lambda:True)
        self.assertEqual((await self.saved())['content'],before['content'])
        self.assertEqual(self.engine.reflect_async.await_count,1)

    async def test_M084_original_removed_after_candidate_accept_is_not_delivered(self):
        service=await self.service()
        original=self.validator.validate_mental_model_candidate
        async def remove_after_accept(ctx):
            result=await original(ctx)
            self.assertTrue(result.allowed)
            await self.engine.delete_document(self.spec.document_id,self.bank,request_context=self.request)
            return result
        self.validator.validate_mental_model_candidate=remove_after_accept
        self.drafts(self.spec.line)
        result=await service.refresh(self.page,is_authorized=lambda:True)
        self.assertNotEqual(result['status'],'verified')
        self.assertEqual(result['context'],'')
        self.assertEqual((await self.saved())['content'].strip(),self.spec.line)
        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1 AND id=$2',self.bank,self.spec.document_id),0)
        self.assertTrue(self.pages.pending())

    async def test_M084_missing_source_is_rejected_before_generation(self):
        service = await self.service()
        deleted = await self.engine.delete_document(self.spec.document_id,self.bank,request_context=self.request)
        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1 AND id=$2',self.bank,self.spec.document_id),0)
        self.drafts(self.spec.line)
        result = await service.refresh(self.page,is_authorized=lambda:True)
        self.assertEqual(result['status'],'missing_evidence')
        self.engine.reflect_async.assert_not_awaited()
        self.assertEqual((await self.saved())['content'].strip(),'seed pending')

    async def test_M084_correction_rejects_old_candidate_then_trusted_manifest_refreshes(self):
        from hindsight_api.engine.response_models import ReflectResult
        from hindsight_api.engine.memory_engine import MentalModelRefreshError
        from memory_guard.hindsight import SourceSpec
        service = await self.service()
        old = self.spec
        line = 'driver / version = V7'
        self.script.lines.append(line)
        [[fact]] = await self.engine.retain_batch_async(self.bank,[dict(content=line,document_id='corrected',
            metadata=dict(client=self.scope.client,project=self.scope.project,revision='r2'))],request_context=self.request)
        newer = SourceSpec(self.scope,self.bank,old.claim,'V7','corrected','r2',fact)
        checked = await self.sources.resolve(newer)
        self.assertEqual(checked['status'],'verified')
        async def changed(**kwargs):
            self.ledger.record(event_id='correction',expected=self.ledger.revision,action='correct',**checked['record'])
            return ReflectResult(text=old.line,based_on={'world':[{'id':old.fact_id,'text':old.line}]})
        self.engine.reflect_async = AsyncMock(side_effect=changed)
        with self.assertRaises(MentalModelRefreshError):
            await service.refresh(self.page,is_authorized=lambda:True)
        self.assertEqual((await self.saved())['content'].strip(),'seed pending')
        await service.replace_manifest(ServicePage(self.page,'Progress',(newer,)))
        self.spec = newer
        self.drafts(newer.line)
        result = await service.refresh(self.page,is_authorized=lambda:True)
        self.assertEqual((result['status'],result['context']),('verified',line))

    async def test_M084_late_readback_mutation_rejects_page_and_keeps_pending(self):
        service = await self.service()
        original = self.reader_engine.get_mental_model
        async def changed(*args,**kwargs):
            result = await original(*args,**kwargs)
            return {**result,'content':'driver / version = V99'}
        self.reader_engine.get_mental_model = changed
        self.drafts(self.spec.line)
        result = await service.refresh(self.page,is_authorized=lambda:True)
        self.assertEqual(result['status'],'readback_mismatch')
        self.assertEqual(result['context'],'')
        self.assertTrue(self.pages.pending())

    async def test_M020_revocation_during_readback_never_delivers_verified_context(self):
        service = await self.service()
        allowed = True
        original = self.reader_engine.get_mental_model
        async def revoke(*args,**kwargs):
            nonlocal allowed
            result = await original(*args,**kwargs)
            allowed = False
            return result
        self.reader_engine.get_mental_model = revoke
        self.drafts(self.spec.line)
        with self.assertRaises(PermissionError):
            await service.refresh(self.page,is_authorized=lambda:allowed)
        model = await original(self.bank,self.page,detail='full',request_context=self.request)
        snapshot = self.sources.snapshot(model,revision=self.ledger.revision)
        self.assertFalse(self.pages.current(snapshot)['verified'])

    async def test_M020_close_during_generation_keeps_unknown_write_unverified(self):
        from hindsight_api.engine.response_models import ReflectResult
        from hindsight_api.engine.memory_engine import MentalModelRefreshError
        service = await self.service()
        entered, release = asyncio.Event(),asyncio.Event()
        async def blocked(**kwargs):
            entered.set()
            await release.wait()
            return ReflectResult(text=self.spec.line,based_on={'world':[{'id':self.spec.fact_id,'text':self.spec.line}]})
        self.engine.reflect_async = blocked
        pending = asyncio.create_task(service.refresh(self.page,is_authorized=lambda:True))
        await asyncio.wait_for(entered.wait(),5)
        service.close()
        release.set()
        with self.assertRaises((PermissionError,MentalModelRefreshError)):
            await asyncio.wait_for(pending,10)
        self.assertTrue(self.pages.pending())
        self.assertEqual((await self.saved())['content'].strip(),'seed pending')
        with self.assertRaises(PermissionError):
            await service.step(is_authorized=lambda:True)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(ServiceIntegration(name) for name in loader.getTestCaseNames(ServiceIntegration) if name in vars(ServiceIntegration))

if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(ServiceIntegration,__doc__)
