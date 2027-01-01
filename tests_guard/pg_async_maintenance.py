"""Real temporary engines/PG, installed operation recorder, synthetic providers."""
import asyncio
from functools import partial
from uuid import uuid4
from .pg_service_integration import ServiceIntegration
from memory_guard.async_maintenance import AsyncMaintenance

class AsyncMaintenanceService(ServiceIntegration):
 async def test_owned_loop_drains_two_registered_page_names_with_real_engine_readbacks(self):
  from memory_guard.async_maintenance import AsyncMaintenanceLoop
  from memory_guard.service_integration import GuardedPageService,ServicePage
  from hindsight_api.engine.response_models import ReflectResult
  from hindsight_api.tracing import get_span_recorder
  from hindsight_api.operation_runs import timed_operation
  from hindsight_api.schema_context import _current_bank_id
  from hindsight_api.engine.llm_trace import add_provider_input_tokens
  self.spec=await self.retain('driver','V6')
  names={str(uuid4()):name for name in ('版本进度','组件配置')}
  for page,name in names.items():
   self.pages.register(page,[self.spec.claim])
   await self.engine.create_mental_model(self.bank,name,'driver version','seed pending',
    mental_model_id=page,max_tokens=8,request_context=self.request)
  service=GuardedPageService(engine=self.engine,validator=self.validator,pages=self.pages,sources=self.sources,
   request_context=self.request,registrations=tuple(ServicePage(page,name,(self.spec,)) for page,name in names.items()))
  self.addCleanup(service.close)
  encode=self.engine.embeddings.encode_documents
  async def vectors(texts):add_provider_input_tokens(2);return await encode(texts)
  self.engine.embeddings.encode_documents=vectors
  requests=[]
  async def reflect(**kwargs):
   requests.append(kwargs['query']);token=_current_bank_id.set(self.bank)
   try:
    with timed_operation('reflect',self.bank):
     get_span_recorder().record_llm_call(provider='scripted',model='fixture',scope='reflect',messages=[],response_content=None,
      input_tokens=2,output_tokens=1,cached_tokens=0,thoughts_tokens=0,duration=.001)
   finally:_current_bank_id.reset(token)
   return ReflectResult(text=self.spec.line,based_on={'world':[{'id':self.spec.fact_id,'text':self.spec.line}]})
  self.engine.reflect_async=reflect
  worker=AsyncMaintenance(self.ledger,bank_id=self.bank,daily_limit=100,per_refresh=10,lease=30,page_names=names)
  done=asyncio.Event();results=[]
  def observe(result):
   results.append(result)
   if result=='idle':done.set()
  owner=AsyncMaintenanceLoop(worker,partial(service.publish_for_maintenance,is_authorized=lambda:True),
   is_authorized=lambda:True,interval_seconds=60,on_result=observe)
  owner.start()
  try:await asyncio.wait_for(done.wait(),15)
  finally:await owner.close()
  self.assertEqual(results,['verified','verified','idle']);self.assertEqual(len(requests),2)
  saved=await self.db.fetch('SELECT id,name,content FROM mental_models WHERE bank_id=$1',self.bank)
  self.assertEqual({str(row['id']):row['name'] for row in saved},names)
  self.assertTrue(all(row['content'].strip()==self.spec.line for row in saved))
  self.assertTrue(self.pages.progress('driver')['pages_verified'])
  self.assertEqual(worker.usage(),dict(charged=10,requests=2,uncertain=0))
  self.assertTrue(owner.task.done())
  self.evidence.append(dict(stage='async-real-engine-multiple-names-loop',real_engine=True,temporary_pg=True,
   registered_names=list(names.values()),verified_pages=2,actual_refreshes=len(requests),
   independent_read_engine=True,independent_sql=True,loop_results=results,loop_closed=owner.task.done(),
   charged=10,requests=2,uncertain=0,real_model_calls=0,scripted_provider_events=True,formal_service_installed=False))

 async def open_engine(self):
  from unittest.mock import patch
  import os
  from hindsight_api.engine import memory_engine
  from hindsight_api.extensions.model_call import ModelCallRecorder
  from memory_guard.maintenance_usage import MaintenanceUsageExtension
  from hindsight_api.tracing import get_span_recorder
  real=memory_engine.MemoryEngine;instances=[]
  def construct(*args,**kwargs):
   # A dedicated writer loads its sole recorder through the installed extension
   # loader. The independent read engine does not register a duplicate sink.
   setting='memory_guard.maintenance_usage:MaintenanceUsageExtension' if not instances else ''
   with patch.dict(os.environ,{'HINDSIGHT_API_MODEL_CALL_EXTENSION':setting}):
    engine=real(*args,**kwargs)
   instances.append(engine);return engine
  with patch.object(memory_engine,'MemoryEngine',side_effect=construct):
   await super().open_engine()
  self.assertIsInstance(self.engine._model_call_extension,MaintenanceUsageExtension)
  self.assertIsNone(self.reader_engine._model_call_extension)
  self.assertEqual(sum(isinstance(r,ModelCallRecorder) for r in get_span_recorder()._recorders),1)

 async def test_owned_async_refresh_real_engine_independent_receipt_and_real_trace_plumbing(self):
  from memory_guard.maintenance_usage import MaintenanceUsageExtension
  from hindsight_api.tracing import get_span_recorder
  from hindsight_api.operation_runs import timed_operation
  from hindsight_api.schema_context import _current_bank_id
  from hindsight_api.engine.response_models import ReflectResult
  service=await self.service()
  self.assertIsInstance(self.engine._model_call_extension,MaintenanceUsageExtension)
  # Cap is persisted in the actual mental model, consumed by engine refresh.
  await self.engine.update_mental_model(self.bank,self.page,max_tokens=8,request_context=self.request)
  original_encode=self.engine.embeddings.encode_documents
  async def counted_vectors(texts):
   from hindsight_api.engine.llm_trace import add_provider_input_tokens
   add_provider_input_tokens(2)
   return await original_encode(texts)
  self.engine.embeddings.encode_documents=counted_vectors
  self.engine.embeddings.encode_query=counted_vectors
  entered,release,late_release=asyncio.Event(),asyncio.Event(),asyncio.Event();calls=[];late_tasks=[]
  async def reflect(**kwargs):
   self.assertEqual(kwargs['max_tokens'],8)
   calls.append(kwargs['query']);entered.set();await release.wait()
   token=_current_bank_id.set(self.bank)
   try:
    with timed_operation('reflect',self.bank):
     # Synthetic provider receipt through the installed unique recorder.
     # Two attempts include a failed billed parse and a valid replacement.
     for error in [ValueError('synthetic failed attempt'),None]:
      get_span_recorder().record_llm_call(provider='scripted',model='fixture',scope='reflect',messages=[],
       response_content=None,input_tokens=2,output_tokens=1,cached_tokens=0,thoughts_tokens=0,
       duration=.001,error=error)
     async def late():
      await late_release.wait()
      get_span_recorder().record_llm_call(provider='scripted',model='fixture',scope='reflect',messages=[],response_content=None,
       input_tokens=1,output_tokens=1,cached_tokens=0,thoughts_tokens=0,duration=.001)
     late_tasks.append(asyncio.create_task(late()))
   finally:_current_bank_id.reset(token)
   return ReflectResult(text=self.spec.line,based_on={'world':[{'id':self.spec.fact_id,'text':self.spec.line}]})
  self.engine.reflect_async=reflect
  worker=AsyncMaintenance(self.ledger,bank_id=self.bank,daily_limit=100,per_refresh=10,lease=30)
  async def publish(d,c,k,m):
   try:return await service.publish_for_maintenance(d,c,k,m,is_authorized=lambda:True)
   finally:
    self.assertTrue(hasattr(m,'operations'))
  pending=asyncio.create_task(worker.step(publish,name='Progress',is_authorized=lambda:True))
  await asyncio.wait_for(entered.wait(),5)
  self.assertEqual(await worker.step(publish,name='Progress',is_authorized=lambda:True),'busy')
  release.set();self.assertEqual(await asyncio.wait_for(pending,15),'verified')
  self.assertEqual(worker.usage(),dict(charged=8,requests=1,uncertain=0))
  self.assertEqual((await self.saved())['content'].strip(),self.spec.line)
  self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
  self.assertTrue(self.pages.progress('driver')['pages_verified'])
  self.assertEqual(await worker.step(publish,name='Progress',is_authorized=lambda:True),'idle')
  late_release.set();await late_tasks[0];await asyncio.sleep(0)
  self.assertTrue(worker.paused());self.assertFalse(self.pages.progress('driver')['pages_verified'])
  self.assertEqual(worker.usage(),dict(charged=10,requests=1,uncertain=1))
  self.evidence.append(dict(stage='async-real-engine-source-receipt',real_engine=True,temporary_pg=True,
   independent_page_and_lineage=True,scripted_provider_events=True,real_provider_usage=False,
   actual_generation_max_tokens=8,reserved=10,charged_before_late=8,final_reserved=10,final_uncertain=1,
   late_inherited_call_quarantined=True,failed_attempt_included=True,requests=len(calls),
   real_model_calls=0,formal_service_installed=False))


 async def test_correction_during_real_refresh_disables_old_page_without_waiting_and_latest_refresh_wins(self):
  from memory_guard.maintenance_usage import MaintenanceUsageExtension
  from hindsight_api.tracing import get_span_recorder
  from hindsight_api.operation_runs import timed_operation
  from hindsight_api.schema_context import _current_bank_id
  from hindsight_api.engine.response_models import ReflectResult
  from hindsight_api.engine.memory_engine import MentalModelRefreshError
  from hindsight_api.engine.llm_trace import add_provider_input_tokens
  from memory_guard.hindsight import SourceSpec
  from memory_guard.service_integration import ServicePage
  service=await self.service()
  await self.engine.update_mental_model(self.bank,self.page,max_tokens=8,request_context=self.request)
  encode=self.engine.embeddings.encode_documents
  async def vectors(texts):add_provider_input_tokens(2);return await encode(texts)
  self.engine.embeddings.encode_documents=vectors
  entered,release=asyncio.Event(),asyncio.Event();old=self.spec;draft_count=0
  async def reflect(**kwargs):
   nonlocal draft_count
   draft_count+=1;spec=old if draft_count==1 else self.spec
   if draft_count==1:entered.set();await release.wait()
   token=_current_bank_id.set(self.bank)
   try:
    with timed_operation('reflect',self.bank):
     get_span_recorder().record_llm_call(provider='scripted',model='fixture',scope='reflect',messages=[],response_content=None,
      input_tokens=2,output_tokens=1,cached_tokens=0,thoughts_tokens=0,duration=.001)
   finally:_current_bank_id.reset(token)
   return ReflectResult(text=spec.line,based_on={'world':[{'id':spec.fact_id,'text':spec.line}]})
  self.engine.reflect_async=reflect
  worker=AsyncMaintenance(self.ledger,bank_id=self.bank,daily_limit=100,per_refresh=10,lease=30)
  publish=partial(service.publish_for_maintenance,is_authorized=lambda:True)
  pending=asyncio.create_task(worker.step(publish,name='Progress',is_authorized=lambda:True));await asyncio.wait_for(entered.wait(),5)
  line='driver / version = V7';self.script.lines.append(line)
  [[fact]]=await self.engine.retain_batch_async(self.bank,[dict(content=line,document_id='corrected',
   metadata=dict(client=self.scope.client,project=self.scope.project,revision='r2'))],request_context=self.request)
  newer=SourceSpec(self.scope,self.bank,old.claim,'V7','corrected','r2',fact)
  checked=await self.sources.resolve(newer);self.assertEqual(checked['status'],'verified')
  self.ledger.record(event_id='correction',expected=self.ledger.revision,action='correct',**checked['record'])
  self.assertTrue(self.pages.progress('correction')['old_disabled']);self.assertFalse(self.pages.progress('correction')['pages_verified'])
  release.set()
  with self.assertRaises(MentalModelRefreshError):await asyncio.wait_for(pending,15)
  self.assertEqual((await self.saved())['content'].strip(),'seed pending')
  self.assertEqual(worker.usage(),dict(charged=3,requests=1,uncertain=0))
  await service.replace_manifest(ServicePage(self.page,'Progress',(newer,)));self.spec=newer
  self.assertEqual(await worker.step(publish,name='Progress',is_authorized=lambda:True),'verified')
  self.assertEqual((await self.saved())['content'].strip(),line)
  self.assertEqual(worker.usage(),dict(charged=8,requests=2,uncertain=0))
  self.assertTrue(self.pages.progress('correction')['pages_verified'])
  self.evidence.append(dict(stage='async-real-engine-correction-during-await',old_candidate_rejected=True,
   correction_committed_while_generation_pending=True,latest_verified=True,charged=8,requests=2,
   real_model_calls=0,scripted_provider_events=True,formal_service_installed=False))


 async def test_persisted_generation_cap_rejected_before_reflect_when_above_reservation(self):
  service=await self.service()
  await self.engine.update_mental_model(self.bank,self.page,max_tokens=11,request_context=self.request)
  self.drafts(self.spec.line)
  worker=AsyncMaintenance(self.ledger,bank_id=self.bank,daily_limit=100,per_refresh=10)
  with self.assertRaisesRegex(ValueError,'output cap'):
   await worker.step(partial(service.publish_for_maintenance,is_authorized=lambda:True),name='Progress',is_authorized=lambda:True)
  self.engine.reflect_async.assert_not_awaited()
  self.assertEqual((await self.saved())['content'].strip(),'seed pending')
  self.assertTrue(worker.paused());self.assertEqual(worker.usage()['uncertain'],1)

 async def test_real_engine_write_with_missing_usage_stays_pending_and_reserved(self):
  from memory_guard.maintenance_usage import MaintenanceUsageExtension
  service=await self.service()
  await self.engine.update_mental_model(self.bank,self.page,max_tokens=8,request_context=self.request)
  self.drafts(self.spec.line)
  worker=AsyncMaintenance(self.ledger,bank_id=self.bank,daily_limit=100,per_refresh=10)
  with self.assertRaisesRegex(ValueError,'usage'):
   await worker.step(partial(service.publish_for_maintenance,is_authorized=lambda:True),name='Progress',is_authorized=lambda:True)
  self.assertEqual((await self.saved())['content'].strip(),self.spec.line)
  self.assertFalse(self.pages.progress('driver')['pages_verified'])
  self.assertEqual(worker.usage(),dict(charged=10,requests=1,uncertain=1));self.assertTrue(worker.paused())


def load_tests(loader,tests,pattern):
 import unittest
 return unittest.TestSuite(AsyncMaintenanceService(n) for n in loader.getTestCaseNames(AsyncMaintenanceService) if n in vars(AsyncMaintenanceService))
if __name__=='__main__':
 from .pg_fixture import run_isolated
 run_isolated(AsyncMaintenanceService,__doc__)
