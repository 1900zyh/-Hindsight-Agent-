"""Real temporary engine and source readbacks, synthetic extraction/vectors."""
import unittest
from memory_guard import Claim
from memory_guard.lexical_candidates import LocalLexicalIndex,LexicalEntry
from memory_guard.retrieval import RecallGate
from memory_guard.host_reader import VerifiedHostReader
from .pg_reprocess import Reprocess

class LexicalSourceIntegration(Reprocess):
 async def test_real_engine_lexical_ranking_preserves_current_source_deletion_and_read_pair(self):
  spec=await self.retain('driver','V7')
  index=LocalLexicalIndex(self.scope,self.bank,(LexicalEntry(spec.fact_id,'world','driver firmware version'),))
  gate=RecallGate(self.ledger,self.sources,[spec],lexical_index=index)
  first=await gate.recall('driver version',mixed=True)
  self.assertEqual(first['status'],'ok');self.assertIn(spec.fact_id,first['lexical_candidate_ids'])
  self.assertIn(spec.source,first['injected']);self.assertIn('V7',first['context'])
  reader=VerifiedHostReader(self.ledger,self.sources,[spec],allow_mixed_recall=lambda _:True,lexical_index=index)
  current=await reader.request(self.scope.client,self.scope.project,'context','driver version','')
  self.assertIn('V7',current['context'])
  self.assertEqual((await reader.request(self.scope.client,self.scope.project,'revision','',''))['revision'],current['revision'])
  await self.engine.delete_document(spec.document_id,self.bank,request_context=self.request)
  self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1',self.bank),0)
  after=await gate.recall('driver version',mixed=True)
  self.assertEqual(after['lexical_candidate_ids'],[spec.fact_id]);self.assertEqual(after['injected'],[])
  self.assertNotIn('V7',after['context']);self.assertNotIn('firmware',after['context'])
  self.evidence.append(dict(stage='local-lexical-real-engine',synthetic=True,real_engine=True,independent_source_readback=True,
      stale_index_after_delete=True,stale_source_injected=False,host_revision_pair=True,real_model_calls=0,formal_deployment=False))
 async def test_local_ledger_correction_cannot_be_replaced_by_stale_index(self):
  spec=await self.retain('driver','V6')
  index=LocalLexicalIndex(self.scope,self.bank,(LexicalEntry(spec.fact_id,'world','driver version V6'),))
  self.ledger.record(Claim('driver','version'),event_id='correction',source='current-live-user',value='V7',kind='user',action='correct',expected=self.ledger.revision)
  result=await RecallGate(self.ledger,self.sources,[spec],lexical_index=index).recall('driver version',mixed=True)
  self.assertNotIn(spec.source,result['injected']);self.assertIn('current-live-user',result['injected'])
  self.assertNotIn('V6',result['context']);self.assertIn('V7',result['context'])

def load_tests(loader,tests,pattern):
 return unittest.TestSuite(LexicalSourceIntegration(n)for n in loader.getTestCaseNames(LexicalSourceIntegration)if n in vars(LexicalSourceIntegration))
if __name__=='__main__':
 from .pg_fixture import run_isolated
 run_isolated(LexicalSourceIntegration,__doc__)
