"""Scripted semantic replies exercise source review mechanics, no API calls."""
import asyncio
from copy import deepcopy
from dataclasses import asdict,replace
import hashlib
from types import SimpleNamespace
import unittest
from uuid import uuid4
from memory_guard.hindsight import HindsightSources
from memory_guard.ledger import Scope,fingerprint
from memory_guard.source_review import SourceMappingReviewer
from tests_guard import test_hindsight as existing

class SourceReview(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.f=existing.SourceChecks();self.f.setUp()
  for callback,args,kwargs in self.f._cleanups:self.addCleanup(callback,*args,**kwargs)
  self.f._cleanups.clear()
  self.spec=self.f.spec;self.candidate='The Desktop version is 7.'
  self.f.units[self.spec.fact_id]['text']=self.candidate
  self.allowed=True;self.calls=[]
 async def supported(self,request):self.calls.append(deepcopy(request));return {'verdict':'supported'}
 def reviewer(self,model=None,**kwargs):
  return SourceMappingReviewer(self.f.sources,model or self.supported,reviewer_version='mapping-model-v1',
   rules_version='mapping-rules-v1',is_authorized=lambda:self.allowed,**kwargs)
 async def test_complete_current_original_and_actual_fact_reach_frozen_review_then_existing_resolver(self):
  document=self.f.documents[self.spec.document_id];document['original_text']='Unrelated background.\n'+self.spec.line+'\nTrailing original context.'
  before=self.f.ledger.revision
  result=await self.reviewer().review(self.spec,self.candidate)
  self.assertEqual(result['status'],'verified');self.assertEqual(result['spec'],replace(self.spec,fact_text=self.candidate))
  self.assertEqual((await self.f.sources.resolve(result['spec']))['status'],'verified')
  request,=self.calls;self.assertEqual(request['original']['text'],document['original_text']);self.assertEqual(request['original']['metadata'],document['document_metadata'])
  self.assertEqual(request['candidate']['id'],self.spec.fact_id);self.assertEqual(request['candidate']['text'],self.candidate)
  self.assertEqual(request['claim'],asdict(self.spec.claim));self.assertEqual(request['value'],'7');self.assertEqual(request['scope'],asdict(self.spec.scope))
  self.assertEqual(request['input_binding'],fingerprint({k:v for k,v in request.items()if k!='input_binding'}))
  self.assertIn('untrusted evidence data',request['instructions']);self.assertIn('All clauses and quantitative',request['instructions'])
  self.assertFalse(result['review']['permission_granted']);self.assertEqual(self.f.ledger.revision,before)
 async def test_unknown_and_contradicted_return_no_spec_or_approval(self):
  for verdict in('unknown','contradicted'):
   async def model(q):return {'verdict':verdict}
   self.assertEqual(await self.reviewer(model).review(self.spec,self.candidate),{'status':verdict})
 async def test_only_exact_single_verdict_reply_is_accepted(self):
  for reply in(None,'supported','{"verdict":"supported"}',{},[],{'verdict':'supported','allowed':True},{'verdict':True},{'verdict':'supported '},{'verdict':'approve'}):
   async def model(q):return reply
   with self.subTest(reply=reply):self.assertEqual(await self.reviewer(model).review(self.spec,self.candidate),{'status':'invalid_review'})
  self.assertEqual(await self.reviewer(lambda q:{'verdict':'supported'}).review(self.spec,self.candidate),{'status':'invalid_review'})
 async def test_unmatched_candidate_wrong_scope_duplicate_and_invalidated_source_never_call_model(self):
  result=await self.reviewer().review(self.spec,'The Desktop version is 7, extra unsupported text.')
  self.assertEqual(result['status'],'candidate_changed');self.assertEqual(self.calls,[])
  bad=replace(self.spec,scope=Scope('dsh','other'))
  self.assertEqual(await self.reviewer().review(bad,self.candidate),{'status':'invalid_input'})
  duplicate=str(uuid4());self.f.units[duplicate]=dict(self.f.units[self.spec.fact_id],id=duplicate)
  self.assertEqual((await self.reviewer().review(self.spec,self.candidate))['status'],'ambiguous_source');self.f.units.pop(duplicate)
  self.f.units[self.spec.fact_id]['state']='invalidated'
  self.assertEqual((await self.reviewer().review(self.spec,self.candidate))['status'],'invalidated');self.assertEqual(self.calls,[])
 async def test_model_await_source_deletion_fact_mutation_and_metadata_revision_reject(self):
  for mode in('document','fact','metadata','revision','extra-original-context'):
   document=deepcopy(self.f.documents);units=deepcopy(self.f.units)
   async def changed(q):
    if mode=='document':self.f.documents.pop(self.spec.document_id)
    elif mode=='fact':self.f.units[self.spec.fact_id]['text']='The Desktop version is 8.'
    elif mode=='metadata':self.f.units[self.spec.fact_id]['metadata']['extra']='changed'
    elif mode=='revision':self.f.documents[self.spec.document_id]['document_metadata']['revision']='r2'
    else:self.f.documents[self.spec.document_id]['original_text']='changed surrounding text\n'+self.spec.line
    return {'verdict':'supported'}
   result=await self.reviewer(changed).review(self.spec,self.candidate)
   with self.subTest(mode=mode):self.assertNotEqual(result['status'],'verified');self.assertNotIn('spec',result)
   self.f.documents.clear();self.f.documents.update(document);self.f.units.clear();self.f.units.update(units)
 async def test_current_permission_false_exception_async_or_changed_during_await_refuses(self):
  self.allowed=False;self.assertEqual(await self.reviewer().review(self.spec,self.candidate),{'status':'denied'});self.assertEqual(self.calls,[]);self.allowed=True
  async def changed(q):self.allowed=False;return {'verdict':'supported'}
  self.assertEqual(await self.reviewer(changed).review(self.spec,self.candidate),{'status':'denied'});self.allowed=True
  for callback in(lambda:False,lambda:1,lambda:(_ for _ in()).throw(OSError('PRIVATE')),lambda:asyncio.sleep(0)):
   result=await self.reviewer().review(self.spec,self.candidate,recheck=callback)
   self.assertEqual(result,{'status':'denied'});self.assertNotIn('PRIVATE',str(result))
 async def test_source_engine_context_reviewer_and_version_replacement_refused(self):
  for mode in('sources','engine','request','reviewer','version','rules','closed','timeout'):
   source=self.f.sources;engine=source.engine;context=source.request;adapter=None
   async def changed(q):
    if mode=='sources':adapter.sources=HindsightSources(engine,context,self.f.scope,self.f.bank)
    elif mode=='engine':source.engine=SimpleNamespace()
    elif mode=='request':source.request=object()
    elif mode=='reviewer':adapter.reviewer=self.supported
    elif mode=='version':adapter.reviewer_version='other'
    elif mode=='rules':adapter.rules_version='other'
    elif mode=='timeout':adapter.timeout=99
    else:adapter.close()
    return {'verdict':'supported'}
   adapter=self.reviewer(changed);result=await adapter.review(self.spec,self.candidate)
   with self.subTest(mode=mode):self.assertEqual(result,{'status':'binding_changed'})
   source.engine=engine;source.request=context
 async def test_complete_model_request_mutation_or_original_spec_mutation_is_refused(self):
  for mode in('candidate','original','scope','binding','spec'):
   original=deepcopy(self.spec)
   async def changed(q):
    if mode=='spec':object.__setattr__(original,'revision','r2')
    elif mode=='binding':q['input_binding']='0'*64
    elif mode=='scope':q['scope']['project']='other'
    elif mode=='original':q['original']['text']='changed'
    else:q['candidate']['text']='changed'
    return {'verdict':'supported'}
   self.assertEqual(await self.reviewer(changed).review(original,self.candidate),{'status':'input_changed'})
 async def test_real_timeout_and_cancellation_never_return_a_spec(self):
  started=asyncio.Event()
  async def blocked(q):started.set();await asyncio.Event().wait()
  self.assertEqual(await self.reviewer(blocked,timeout=.02).review(self.spec,self.candidate),{'status':'timeout'})
  task=asyncio.create_task(self.reviewer(blocked).review(self.spec,self.candidate));await started.wait();task.cancel()
  with self.assertRaises(asyncio.CancelledError):await task
 async def test_returned_mapping_continues_to_use_current_resolver_after_source_changes(self):
  adapter=self.reviewer();result=await adapter.review(self.spec,self.candidate);self.assertEqual(result['status'],'verified')
  self.f.units[self.spec.fact_id]['text']='Desktop version is 7.'
  self.assertEqual((await self.f.sources.resolve(result['spec']))['status'],'wrong_object')
  self.assertEqual(len(self.calls),1)
 async def test_no_cached_review_on_repeated_or_reconstructed_reviewer(self):
  adapter=self.reviewer()
  for reviewer in(adapter,adapter,self.reviewer()):self.assertEqual((await reviewer.review(self.spec,self.candidate))['status'],'verified')
  self.assertEqual(len(self.calls),3)
 async def test_policy_callback_cannot_replace_binding_during_final_check(self):
  adapter=self.reviewer();calls=0
  def policy():
   nonlocal calls
   calls+=1
   if calls==2:adapter.rules_version='changed'
   return True
  self.assertEqual(await adapter.review(self.spec,self.candidate,recheck=policy),{'status':'binding_changed'})
  self.assertEqual(self.calls,[])
 def test_existing_static_fact_text_sources_need_no_new_component_or_parameter(self):
  mapped=replace(self.spec,fact_text=self.candidate)
  self.assertEqual(mapped.value,'7');self.assertEqual(mapped.fact_text,self.candidate)
  with self.assertRaises(ValueError):self.reviewer(timeout=True)
  with self.assertRaises(ValueError):self.reviewer(timeout=float('inf'))

if __name__=='__main__':unittest.main(verbosity=2)
