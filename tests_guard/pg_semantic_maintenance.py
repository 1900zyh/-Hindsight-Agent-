"""Existing async maintenance around real semantic hooks, scripted reviewer."""
import asyncio
from functools import partial
import unittest
from .pg_semantic_pages import SemanticPages

class SemanticMaintenance(SemanticPages):
 async def open_engine(self):
  from unittest.mock import patch
  import os
  from hindsight_api.engine import memory_engine
  from memory_guard.maintenance_usage import MaintenanceUsageExtension
  real=memory_engine.MemoryEngine;instances=[]
  def construct(*args,**kwargs):
   setting='memory_guard.maintenance_usage:MaintenanceUsageExtension' if not instances else ''
   with patch.dict(os.environ,{'HINDSIGHT_API_MODEL_CALL_EXTENSION':setting}):engine=real(*args,**kwargs)
   instances.append(engine);return engine
  with patch.object(memory_engine,'MemoryEngine',side_effect=construct):await super().open_engine()
  self.assertIsInstance(self.engine._model_call_extension,MaintenanceUsageExtension)

 async def prepare(self,*,review_usage='zero',review_tokens=3,category='deployment'):
  from memory_guard.async_maintenance import AsyncMaintenance
  from hindsight_api.tracing import get_span_recorder
  from hindsight_api.operation_runs import timed_operation
  from hindsight_api.schema_context import _current_bank_id
  from hindsight_api.engine.response_models import ReflectResult
  from hindsight_api.engine.llm_trace import add_provider_input_tokens
  page=await self.make_page(category);host=self.host([page]);self.generations=0
  if review_usage!='missing':
   host.reviewer_usage=lambda request:dict(input_binding=request['input_binding'],no_calls=review_usage=='zero',
    calls=[] if review_usage=='zero' else [dict(call_id='review-1',bank=self.bank,
     input_tokens=review_tokens-1,output_tokens=1,thoughts_tokens=0,cached_tokens=0)])
  await self.engine.update_mental_model(self.bank,page.page_id,max_tokens=8,request_context=self.request)
  encode=self.engine.embeddings.encode_documents
  async def vectors(texts):add_provider_input_tokens(2);return await encode(texts)
  self.engine.embeddings.encode_documents=vectors
  async def reflect(**kwargs):
   self.generations+=1;token=_current_bank_id.set(self.bank)
   try:
    with timed_operation('reflect',self.bank):
     get_span_recorder().record_llm_call(provider='scripted',model='fixture',scope='reflect',messages=[],response_content=None,
      input_tokens=2,output_tokens=1,cached_tokens=0,thoughts_tokens=0,duration=.001)
   finally:_current_bank_id.reset(token)
   content='alpha已部署于预发布环境。' if category=='deployment' else 'alpha的build-1在第1轮验收中通过。'
   return ReflectResult(text=content,based_on={'world':[dict(id=page.specs[0].fact_id,text=page.specs[0].line)]})
  self.engine.reflect_async=reflect
  worker=AsyncMaintenance(self.ledger,bank_id=self.bank,daily_limit=100,per_refresh=20,lease=30,semantic_host=host)
  publish=partial(host.publish_for_maintenance,engine=self.engine,request_context=self.request,is_authorized=lambda:self.allowed)
  return page,host,worker,publish

 async def test_semantic_maintenance_completes_own_job_without_canonical_verification_and_blocks_unsettled_context(self):
  page,host,worker,publish=await self.prepare();before=[]
  async def checked(*args):
   result=await publish(*args);before.append(await host.current(page.page_id));return result
  self.assertEqual(await worker.step(checked,is_authorized=lambda:self.allowed),'semantic_verified')
  self.assertEqual(before,[dict(status='unavailable',context='')])
  self.assertEqual((await host.current(page.page_id))['status'],'verified')
  self.assertEqual(worker.usage(),dict(charged=5,requests=1,uncertain=0))
  self.assertEqual(await worker.step(publish,is_authorized=lambda:self.allowed),'idle')
  model=await self.reader_engine.get_mental_model(self.bank,page.page_id,detail='full',request_context=self.request)
  self.assertFalse(self.pages.current(self.sources.snapshot(model,revision=self.ledger.revision))['verified'])
  self.assertFalse(self.pages.progress('initial-deployment')['pages_verified'])
  with self.ledger.connect() as db:
   self.assertEqual(db.execute('SELECT state FROM jobs WHERE page=?',(page.page_id,)).fetchone()[0],'semantic_verified')
   self.assertEqual(db.execute('SELECT status FROM semantic_page_maintenance WHERE page=?',(page.page_id,)).fetchone()[0],'verified')
  self.evidence.append(dict(stage='semantic-maintenance-real-engine',real_engine=True,temporary_pg=True,
   official_candidate_hook=True,independent_current=True,unsettled_context_blocked=True,canonical_page_verified=False,
   semantic_job_state='semantic_verified',charged=5,requests=1,uncertain=0,reviewer_usage='explicit-zero',
   semantic_reviewer='scripted',real_model_calls=0,formal_service_installed=False))

 async def test_reported_reviewer_usage_is_added_to_generation_and_vectors_once(self):
  page,host,worker,publish=await self.prepare(review_usage='metered')
  self.assertEqual(await worker.step(publish,is_authorized=lambda:self.allowed),'semantic_verified')
  self.assertEqual(worker.usage(),dict(charged=8,requests=1,uncertain=0))
  self.assertEqual(self.generations,1);self.assertEqual(len(self.requests),1)

 async def test_missing_review_usage_retains_reservation_pauses_and_blocks_existing_semantic_proof(self):
  page,host,worker,publish=await self.prepare(review_usage='missing')
  with self.assertRaises(ValueError):await worker.step(publish,is_authorized=lambda:self.allowed)
  self.assertTrue(worker.paused());self.assertEqual(worker.usage(),dict(charged=20,requests=1,uncertain=1))
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  with self.ledger.connect() as db:self.assertGreater(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)

 async def test_over_budget_review_receipt_is_charged_paused_and_never_delivered(self):
  page,host,worker,publish=await self.prepare(review_usage='metered',review_tokens=25)
  with self.assertRaises(ValueError):await worker.step(publish,is_authorized=lambda:self.allowed)
  self.assertEqual(worker.usage(),dict(charged=30,requests=1,uncertain=0));self.assertTrue(worker.paused())
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')

 async def test_remote_source_removal_is_detected_and_completed_semantic_job_is_rescheduled(self):
  page,host,worker,publish=await self.prepare()
  self.assertEqual(await worker.step(publish,is_authorized=lambda:self.allowed),'semantic_verified')
  await self.engine.delete_document(page.specs[0].document_id,self.bank,request_context=self.request)
  with self.assertRaises(PermissionError):await worker.step(publish,is_authorized=lambda:self.allowed)
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  with self.ledger.connect() as db:
   self.assertEqual(db.execute('SELECT state FROM jobs WHERE page=?',(page.page_id,)).fetchone()[0],'pending')
   self.assertNotEqual(db.execute('SELECT status FROM semantic_page_maintenance WHERE page=?',(page.page_id,)).fetchone()[0],'verified')
  self.assertEqual(self.generations,1)

 async def test_owned_existing_loop_drains_semantic_result_to_idle(self):
  from memory_guard.async_maintenance import AsyncMaintenanceLoop
  page,host,worker,publish=await self.prepare();done=asyncio.Event();results=[]
  def observe(result):
   results.append(result)
   if result=='idle':done.set()
  owner=AsyncMaintenanceLoop(worker,publish,is_authorized=lambda:self.allowed,interval_seconds=60,on_result=observe)
  owner.start()
  try:await asyncio.wait_for(done.wait(),15)
  finally:await owner.close()
  self.assertEqual(results,['semantic_verified','idle']);self.assertTrue(owner.task.done())

 async def test_late_usage_immediately_blocks_context_then_persists_pause_reservation_and_pending_job(self):
  page,host,worker,publish=await self.prepare();captures=[]
  async def checked(*args):captures.append(args[-1]);return await publish(*args)
  self.assertEqual(await worker.step(checked,is_authorized=lambda:self.allowed),'semantic_verified')
  self.assertEqual((await host.current(page.page_id))['status'],'verified')
  captures[0].reject_late()
  self.assertIn(page.page_id,host._quarantined)
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  await asyncio.sleep(0)
  self.assertTrue(worker.paused());self.assertEqual(worker.usage(),dict(charged=20,requests=1,uncertain=1))
  with self.ledger.connect() as db:
   self.assertEqual(db.execute('SELECT state FROM jobs WHERE page=?',(page.page_id,)).fetchone()[0],'pending')
   self.assertEqual(db.execute('SELECT status FROM semantic_page_maintenance WHERE page=?',(page.page_id,)).fetchone()[0],'pending')

 async def test_fresh_host_cannot_restore_unsettled_or_quarantined_semantic_context(self):
  from memory_guard.semantic_pages import SemanticCandidateValidator
  page,host,worker,publish=await self.prepare(review_usage='missing')
  with self.assertRaises(ValueError):await worker.step(publish,is_authorized=lambda:self.allowed)
  host.close();fresh=self.host([page],validator=SemanticCandidateValidator({}))
  self.assertEqual((await fresh.current(page.page_id))['status'],'unavailable')

 async def test_revocation_after_publication_charges_usage_and_preserves_pending_receipt(self):
  page,host,worker,publish=await self.prepare()
  async def revoke(*args):
   result=await publish(*args);self.allowed=False;return result
  self.assertEqual(await worker.step(revoke,is_authorized=lambda:self.allowed),'unauthorized')
  self.assertEqual(worker.usage(),dict(charged=5,requests=1,uncertain=0))
  self.allowed=True
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')

 async def test_active_ticket_removed_after_real_publication_cannot_finish_job(self):
  page,host,worker,publish=await self.prepare()
  async def replace_ticket(*args):
   result=await publish(*args)
   with self.ledger.connect(write=True) as db:db.execute("UPDATE worker SET ticket='replacement' WHERE slot=1")
   return result
  self.assertEqual(await worker.step(replace_ticket,is_authorized=lambda:self.allowed),'expired')
  self.assertEqual(worker.usage(),dict(charged=5,requests=1,uncertain=0))
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')

 async def test_publisher_cannot_finalize_before_shared_usage_is_settled(self):
  page,host,worker,publish=await self.prepare();attempts=[]
  async def prematurely_finalize(*args):
   result=await publish(*args)
   with self.assertRaises(PermissionError):
    await host.finalize_maintenance(args[0],*result[:2],ticket=args[-1].ticket,is_authorized=lambda:self.allowed)
   attempts.append('rejected');return result
  self.assertEqual(await worker.step(prematurely_finalize,is_authorized=lambda:self.allowed),'semantic_verified')
  self.assertEqual(attempts,['rejected']);self.assertEqual(worker.usage(),dict(charged=5,requests=1,uncertain=0))

 async def test_public_current_rechecks_exact_day_and_settlement_of_verified_maintenance_receipt(self):
  page,host,worker,publish=await self.prepare()
  self.assertEqual(await worker.step(publish,is_authorized=lambda:self.allowed),'semantic_verified')
  with self.ledger.connect(write=True) as db:
   row=dict(db.execute('SELECT * FROM semantic_page_maintenance WHERE page=?',(page.page_id,)).fetchone())
   db.execute('UPDATE usage SET settled=0 WHERE day=? AND job=?',(row['day'],row['ticket']))
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  with self.ledger.connect(write=True) as db:
   db.execute('UPDATE usage SET settled=1 WHERE day=? AND job=?',(row['day'],row['ticket']))
   db.execute('UPDATE semantic_page_maintenance SET day=day+1 WHERE page=?',(page.page_id,))
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  with self.ledger.connect(write=True) as db:db.execute('UPDATE semantic_page_maintenance SET day=? WHERE page=?',(row['day'],page.page_id))
  self.assertEqual((await host.current(page.page_id))['status'],'verified')

 async def test_distinct_registered_host_subsets_do_not_requeue_each_others_completed_semantic_jobs(self):
  from memory_guard.semantic_pages import SemanticCandidateValidator
  page_a=await self.make_page();host_a=self.host([page_a])
  self.validator=SemanticCandidateValidator({});self.engine._operation_validator=self.validator
  page_b,host_b,worker_b,publish_b=await self.prepare(category='acceptance')
  self.assertEqual(await worker_b.step(publish_b,is_authorized=lambda:self.allowed),'semantic_verified')
  with self.ledger.connect() as db:
   before=dict(db.execute('SELECT * FROM semantic_page_maintenance WHERE page=?',(page_b.page_id,)).fetchone())
  await host_a.reconcile_maintenance()
  with self.ledger.connect() as db:
   self.assertEqual(dict(db.execute('SELECT * FROM semantic_page_maintenance WHERE page=?',(page_b.page_id,)).fetchone()),before)
   self.assertEqual(db.execute('SELECT state FROM jobs WHERE page=?',(page_b.page_id,)).fetchone()[0],'semantic_verified')
  self.assertEqual((await host_b.current(page_b.page_id))['status'],'verified');self.assertEqual(self.generations,1)

 async def test_failure_before_real_publisher_entry_leaves_persistent_gate_across_fresh_host_and_pause_removal(self):
  from memory_guard.semantic_pages import SemanticCandidateValidator
  page,host,worker,publish=await self.prepare()
  self.assertEqual((await host.refresh(self.engine,page.page_id,request_context=self.request))['status'],'verified')
  async def fail(*args):raise RuntimeError('publisher failed before entry')
  with self.assertRaises(RuntimeError):await worker.step(fail,is_authorized=lambda:self.allowed)
  self.assertEqual(worker.usage(),dict(charged=20,requests=1,uncertain=1));self.assertTrue(worker.paused())
  host.close();fresh=self.host([page],validator=SemanticCandidateValidator({}))
  with self.ledger.connect(write=True) as db:
   self.assertEqual(db.execute('SELECT status FROM semantic_page_maintenance WHERE page=?',(page.page_id,)).fetchone()[0],'pending')
   db.execute('DELETE FROM worker WHERE slot=0')
  count=len(self.requests)
  self.assertEqual((await fresh.current(page.page_id,reaudit=True))['status'],'unavailable')
  self.assertEqual(len(self.requests),count)

 async def test_changed_candidate_cannot_reaudit_outside_maintenance_using_an_old_settlement(self):
  page,host,worker,publish=await self.prepare()
  self.assertEqual(await worker.step(publish,is_authorized=lambda:self.allowed),'semantic_verified')
  await self.engine.update_mental_model(self.bank,page.page_id,content='alpha在预发布环境的部署已完成。',request_context=self.request)
  count=len(self.requests)
  self.assertEqual((await host.current(page.page_id,reaudit=True))['status'],'unavailable')
  self.assertEqual(len(self.requests),count);self.assertEqual(worker.usage(),dict(charged=5,requests=1,uncertain=0))

def load_tests(loader,tests,pattern):
 return unittest.TestSuite(SemanticMaintenance(n) for n in loader.getTestCaseNames(SemanticMaintenance) if n in vars(SemanticMaintenance))

if __name__=='__main__':
 import argparse,sys
 from pathlib import Path
 from .pg_fixture import run_isolated
 parser=argparse.ArgumentParser(add_help=False);parser.add_argument('--package',required=True,type=Path);parser.add_argument('--dsh-sdk-root',required=True,type=Path)
 options,remaining=parser.parse_known_args();SemanticMaintenance.package=options.package.resolve(strict=True);SemanticMaintenance.sdk_root=options.dsh_sdk_root.resolve(strict=True);sys.argv=[sys.argv[0],*remaining]
 run_isolated(SemanticMaintenance,__doc__)
