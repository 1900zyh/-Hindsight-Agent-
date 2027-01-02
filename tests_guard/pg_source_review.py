"""Real temporary engine/PG reads with scripted source-mapping verdicts."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import unittest
from . import pg_reviewed_fact_text as existing
from memory_guard.source_review import SourceMappingReviewer

class SourceReviewPG(existing.ReviewedExtractionPG):
 async def asyncSetUp(self):
  await super().asyncSetUp();self.allowed=True;self.requests=[];self.seed=replace(self.spec,fact_text='')
 async def supported(self,q):self.requests.append(deepcopy(q));return {'verdict':'supported'}
 def reviewer(self,callback=None):return SourceMappingReviewer(self.sources,callback or self.supported,
   reviewer_version='source-fixture-v1',rules_version='source-rules-v1',is_authorized=lambda:self.allowed)
 async def test_actual_original_and_extraction_supported_then_current_resolver_reads_mapping(self):
  result=await self.reviewer().review(self.seed,self.spec.fact_text)
  self.assertEqual(result['status'],'verified');self.assertEqual(result['spec'],self.spec)
  self.assertEqual((await self.sources.resolve(result['spec']))['status'],'verified')
  q,=self.requests;self.assertEqual(q['candidate']['text'],self.spec.fact_text);self.assertEqual(q['original']['text'],self.spec.line)
  self.assertEqual(q['candidate']['revision'],'r1');self.assertEqual(q['original']['metadata'],self.metadata)
  self.assertEqual(self.ledger.revision,0)
  self.evidence.append(dict(stage='source-review-real-pg',mode='supported-current-original-and-extraction',
   real_engine=True,temporary_pg=True,readonly_source_pool=True,model_calls=0,reviewer='scripted',
   actual_fact_exact=True,existing_resolve_verified=True,ledger_written=False,formal_installation_changed=False))
 async def test_delete_actual_original_during_model_await_returns_no_mapping(self):
  async def model(q):
   await self.sql.execute('DELETE FROM documents WHERE bank_id=$1 AND id=$2',self.bank,self.spec.document_id)
   return {'verdict':'supported'}
  result=await self.reviewer(model).review(self.seed,self.spec.fact_text)
  self.assertEqual(result,{'status':'missing_document'})
  self.evidence.append(dict(stage='source-review-real-pg',mode='original-deleted-during-review',real_engine=True,
   temporary_pg=True,model_calls=0,mapping_returned=False,formal_installation_changed=False))
 async def test_change_actual_fact_during_model_await_returns_no_mapping(self):
  async def model(q):
   await self.sql.execute('UPDATE memory_units SET text=$1 WHERE id=$2','The driver version is 7.',self.fact)
   return {'verdict':'supported'}
  result=await self.reviewer(model).review(self.seed,self.spec.fact_text)
  self.assertIn(result['status'],('candidate_changed','wrong_object'));self.assertNotIn('spec',result)
  self.evidence.append(dict(stage='source-review-real-pg',mode='fact-changed-during-review',real_engine=True,
   temporary_pg=True,model_calls=0,mapping_returned=False,formal_installation_changed=False))
 async def test_revoke_actual_review_and_later_source_mutation_keep_original_rules(self):
  async def model(q):self.allowed=False;return {'verdict':'supported'}
  self.assertEqual(await self.reviewer(model).review(self.seed,self.spec.fact_text),{'status':'denied'})
  self.allowed=True;result=await self.reviewer().review(self.seed,self.spec.fact_text);self.assertEqual(result['status'],'verified')
  await self.sql.execute('UPDATE documents SET retain_params=$3 WHERE bank_id=$1 AND id=$2',self.bank,self.spec.document_id,
    __import__('json').dumps({'metadata':dict(self.metadata,revision='r2')}))
  self.assertEqual((await self.sources.resolve(result['spec']))['status'],'wrong_revision')
  self.evidence.append(dict(stage='source-review-real-pg',mode='revocation-and-later-revision-change',real_engine=True,
   temporary_pg=True,model_calls=0,revoked_mapping_returned=False,later_old_mapping_verified=False,formal_installation_changed=False))

def load_tests(loader,tests,pattern):return unittest.TestSuite(SourceReviewPG(name)for name in loader.getTestCaseNames(SourceReviewPG)if name in vars(SourceReviewPG))
if __name__=='__main__':
 import argparse,sys,json
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--pg-bin',required=True,type=Path);a=p.parse_args();SourceReviewPG.pg_bin=a.pg_bin.resolve(strict=True)
 import hindsight_api.engine.memory_engine
 r=unittest.main(argv=[sys.argv[0]],verbosity=2,exit=False).result
 for row in SourceReviewPG.evidence:print('# guard-evidence '+json.dumps(row))
 if not r.wasSuccessful()or r.skipped:raise SystemExit(1)
