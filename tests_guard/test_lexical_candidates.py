"""Synthetic local ranking and existing source gates. No network or model."""
from copy import deepcopy
from types import SimpleNamespace
from pathlib import Path
import json,os,subprocess,sys
import unittest
from memory_guard import Claim,Scope
from memory_guard.lexical_candidates import LocalLexicalIndex,LexicalEntry,reciprocal_rank_fusion
from memory_guard.retrieval import RecallGate,Hit
from tests_guard import test_retrieval as existing

class LexicalRankTests(unittest.TestCase):
 def index(self,entries):return LocalLexicalIndex(Scope('codex','fixture'),'fixture',tuple(entries))
 def test_fixed_index_returns_only_ranked_ids_and_kinds(self):
  index=self.index([LexicalEntry('a','world','alpha release'),LexicalEntry('b','experience','beta release')])
  self.assertEqual(index.rank('alpha',kinds=('world',)),(('a','world'),))
  self.assertEqual(index.rank('absent',kinds=('world','experience')),())
  self.assertFalse(hasattr(index,'text'))
  with self.assertRaises(AttributeError):index._bank='other'
 def test_scope_identity_is_explicit(self):
  index=self.index([])
  self.assertTrue(index.bound_to(Scope('codex','fixture'),'fixture'))
  self.assertFalse(index.bound_to(Scope('dsh','fixture'),'fixture'))
  self.assertFalse(index.bound_to(Scope('codex','fixture'),'other'))
 def test_bounds_duplicates_and_invalid_types_reject(self):
  for entries in ([LexicalEntry('a','world','x')]*2,[LexicalEntry('a','invalid','x')],[LexicalEntry('a','world','')]):
   with self.subTest(entries=entries),self.assertRaises(ValueError):self.index(entries)
  index=self.index([])
  for limit in (True,0,21):
   with self.assertRaises(ValueError):index.rank('query',kinds=('world',),limit=limit)
 def test_equal_weight_rrf60_deduplicates_each_arm_and_uses_fixed_ties(self):
  e=(('e','world'),('both','world'),('e','world'));l=(('l','world'),('both','world'))
  self.assertEqual(reciprocal_rank_fusion(e,l),(('both','world'),('l','world'),('e','world')))
  self.assertEqual(reciprocal_rank_fusion(e,l),reciprocal_rank_fusion(e[:-1],l))
 def test_conflicting_types_and_unbounded_iterables_reject(self):
  with self.assertRaises(ValueError):reciprocal_rank_fusion((('a','world'),),(('a','experience'),))
  with self.assertRaises(ValueError):reciprocal_rank_fusion(iter(()),())
  with self.assertRaises(ValueError):reciprocal_rank_fusion((),(),maximum=True)
 def test_hash_seeds_preserve_order_for_multi_term_accumulation(self):
  code="from memory_guard import Scope;from memory_guard.lexical_candidates import LocalLexicalIndex,LexicalEntry;import json;terms=[str(i) for i in range(80)];rows=tuple(LexicalEntry(str(i),'world',' '.join(terms[i%4:]+terms[:i%4])) for i in range(8));print(json.dumps(LocalLexicalIndex(Scope('codex','fixture'),'fixture',rows).rank(' '.join(terms),kinds=('world',))))"
  outputs=[]
  for seed in ('1','2','42','999'):
   env=dict(os.environ,PYTHONHASHSEED=seed,PYTHONDONTWRITEBYTECODE='1')
   result=subprocess.run([sys.executable,'-B','-X','utf8','-c',code],cwd=Path(__file__).resolve().parents[1],env=env,
       capture_output=True,text=True,check=True,timeout=10,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
   outputs.append(json.loads(result.stdout))
  self.assertTrue(all(value==outputs[0]for value in outputs));self.assertEqual([r[0]for r in outputs[0]],['0','1','2','3','4'])

class LexicalGateTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.f=existing.RetrievalTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
 def index(self,*specs,text=None):
  return LocalLexicalIndex(self.f.scope,self.f.sources.bank,tuple(LexicalEntry(s.fact_id,s.fact_type,text or s.line)for s in specs))
 def gate(self,index):return RecallGate(self.f.ledger,self.f.sources,self.f.specs,lexical_index=index)
 async def test_local_missed_id_reaches_existing_verified_projection(self):
  spec=self.f.add('target',subject='alpha',value='7')
  self.f.engine.recall_async.return_value=SimpleNamespace(results=[])
  result=await self.gate(self.index(spec,text='alpha special keyword')).recall('alpha',mixed=True)
  self.assertEqual(result['raw_top5_ids'],[]);self.assertEqual(result['lexical_candidate_ids'],[spec.fact_id])
  self.assertEqual(result['fused_top5_ids'],[spec.fact_id]);self.assertEqual(result['injected'],[spec.source])
  self.assertEqual(result['ranking_mode'],'rrf60-local-lexical');self.assertIn('7',result['context'])
  self.assertNotIn('special keyword',result['context'])
 async def test_source_failure_never_injects_lexical_index_text(self):
  spec=self.f.add('target',subject='alpha');self.f.sources.resolve.return_value={'status':'missing_document'}
  self.f.engine.recall_async.return_value=SimpleNamespace(results=[])
  result=await self.gate(self.index(spec,text='alpha SECRET INDEX TEXT')).recall('alpha',mixed=True)
  self.assertEqual(result['injected'],[]);self.assertNotIn('SECRET',result['context'])
 async def test_withdrawn_source_and_branch_remain_excluded(self):
  spec=self.f.add('target',subject='alpha');self.f.block('target')
  self.f.engine.recall_async.return_value=SimpleNamespace(results=[])
  result=await self.gate(self.index(spec)).recall('alpha',mixed=True)
  self.assertEqual(result['injected'],[]);self.f.sources.resolve.assert_not_awaited()
 async def test_engine_failure_does_not_silently_invoke_lexical_fallback(self):
  spec=self.f.add('target',subject='alpha');self.f.engine.recall_async.side_effect=TimeoutError()
  result=await self.gate(self.index(spec)).recall('alpha',mixed=True)
  self.assertEqual(result['status'],'timeout');self.assertEqual(result['lexical_candidate_ids'],[])
 async def test_wrong_scope_or_replacement_is_refused(self):
  wrong=LocalLexicalIndex(Scope('dsh','fixture'),'fixture',())
  with self.assertRaises(ValueError):self.gate(wrong)
  gate=self.gate(self.index());gate._lexical_index=self.index()
  self.f.engine.recall_async.return_value=SimpleNamespace(results=[])
  result=await gate.recall('alpha',mixed=True)
  self.assertEqual(result['status'],'unavailable')
 async def test_default_rank_and_raw_diagnostics_unchanged(self):
  spec=self.f.add('target',subject='alpha');self.f.engine.recall_async.return_value=SimpleNamespace(results=[Hit(spec.fact_id,spec.fact_type)])
  result=await self.gate(None).recall('alpha',mixed=True)
  self.assertEqual(result['ranking_mode'],'engine');self.assertEqual(result['raw_top5_ids'],[spec.fact_id])
  self.assertEqual(result['lexical_candidate_ids'],[]);self.assertEqual(result['fused_top5_ids'],[])
 async def test_changed_source_binding_blocks_before_foreign_query(self):
  gate=self.gate(self.index());self.f.sources.bank='foreign'
  result=await gate.recall('alpha',mixed=True)
  self.assertEqual(result['status'],'unavailable');self.f.engine.recall_async.assert_not_awaited()
 async def test_source_replacement_after_engine_await_cannot_deliver(self):
  spec=self.f.add('target',subject='alpha');gate=self.gate(self.index(spec))
  async def changed(*a,**k):
   self.f.sources.scope=Scope('dsh','foreign');return SimpleNamespace(results=[])
  self.f.engine.recall_async.side_effect=changed
  result=await gate.recall('alpha',mixed=True)
  self.assertEqual(result['status'],'unavailable');self.assertEqual(result['lexical_candidate_ids'],[])
 async def test_branch_change_before_or_during_recall_keeps_original_fallback_scope(self):
  for branch,value in (('main','PUBLIC_VALUE'),('private','PRIVATE_VALUE')):
   self.f.ledger.record(Claim('alpha','limit',branch=branch),event_id=branch+'-event',
       source=branch+'-owner',value=value,kind='user',expected=self.f.ledger.revision)
  for stage in ('before','engine','projection'):
   with self.subTest(stage=stage):
    gate=RecallGate(self.f.ledger,self.f.sources,self.f.specs,branch='main',lexical_index=self.index())
    async def recalled(*args,**kwargs):
     if stage=='engine':gate.branch='private'
     return SimpleNamespace(results=[])
    self.f.engine.recall_async.side_effect=recalled
    if stage=='before':gate.branch='private'
    if stage=='projection':
     original=gate.project
     async def projected(*args,**kwargs):
      result=await original(*args,**kwargs);gate.branch='private';return result
     gate.project=projected
    result=await gate.recall('alpha',mixed=True)
    self.assertEqual(result['status'],'unavailable')
    self.assertIn('PUBLIC_VALUE',result['context']);self.assertIn('main-owner',result['injected'])
    self.assertNotIn('PRIVATE_VALUE',result['context']);self.assertNotIn('private-owner',result['injected'])
 async def test_verified_document_limit_remains_five(self):
  specs=[self.f.add('doc-'+str(i),subject='alpha',value='7')for i in range(7)]
  self.f.engine.recall_async.return_value=SimpleNamespace(results=[Hit(s.fact_id,s.fact_type)for s in specs])
  result=await self.gate(self.index(*specs)).recall('alpha',mixed=True)
  self.assertEqual(len(result['dedup_source_ids']),5);self.assertLessEqual(len(result['injected']),5)

if __name__=='__main__':unittest.main(verbosity=2)
