"""Latest fixed-Claim correction progress uses only existing local read pairs."""
from dataclasses import replace
from pathlib import Path
import json,sqlite3,unittest
from contextlib import closing
from memory_guard import Claim
from memory_guard.pages import Pages
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import turn_key
from tests_guard.test_isolated_dsh_intent_factory import IntentFactory

class LatestProgress(IntentFactory):
 def setUp(self):
  super().setUp();self.runtime.options['progress_query']='查看当前更正进度'
 async def pair(self,b,query='查看当前更正进度'):
  reads=b.create_reads(1);value=await reads.request(self.readerscope(),'context',query,recheck=lambda:self.allowed)
  revision=await reads.request(self.readerscope(),'revision','',recheck=lambda:self.allowed)
  self.assertEqual(value['revision'],revision['revision'])
  try:row=json.loads(value['context'])
  except ValueError:row={'ordinary_context':value['context']}
  return row,value
 def record(self,value='7',*,event='correction1',source='source1',action='correct',claim=None,ref=None):
  kw=dict(event_id=event,source=source,kind='user',value=None if action=='withdraw'else value,action=action,expected=self.ledger.revision)
  if ref is not None:kw['turn_ref']=ref
  return self.ledger.record(claim or self.holder.reviewer.claim,**kw)
 def snapshot(self):
  state={}
  for path in self.work.rglob('*.sqlite3'):
   with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True))as db:
    tables=[n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    state[path.relative_to(self.work).as_posix()]={n:db.execute('SELECT * FROM "'+n.replace('"','""')+'"').fetchall()for n in tables}
  return state
 async def test_no_event_alias_returns_unknown_and_never_falls_back_to_current_value(self):
  b=await self.compose();self.ledger.record(self.holder.reviewer.claim,event_id='fact',source='fact',kind='user',value='6')
  row,_=await self.pair(b);self.assertEqual(row,{'更正进度':'待核验','允许执行':False});self.assertEqual(self.calls,[])
 async def test_latest_correction_three_steps_pending_local_page_and_no_model_or_writes(self):
  b=await self.compose();Pages(self.ledger).register('localpage',[self.holder.reviewer.claim]);self.record()
  before=self.snapshot();row,_=await self.pair(b);after=self.snapshot()
  self.assertEqual(before,after);self.assertEqual(self.calls,[]);self.assertTrue(row['更正已保存']);self.assertTrue(row['旧结论已停用']);self.assertEqual((row['本地回读通过'],row['关联页面']),(0,1));self.assertFalse(row['允许执行'])
 async def test_newest_correction_selected_without_event_or_turnref_user_argument(self):
  b=await self.compose();self.record();self.record('8',event='correction2',source='source2')
  with self.ledger.connect()as db:db.execute("SELECT 1")
  row,value=await self.pair(b);self.assertTrue(row['更正已保存']);self.assertEqual(self.ledger.revision,2)
  self.assertNotIn('correction1',value['context']);self.assertNotIn('correction2',value['context'])
 async def test_newest_private_original_unknown_does_not_reveal_earlier_correction(self):
  b=await self.compose();self.record();key=turn_key(self.scope.project,'latest-original')
  with PrivacyStore(self.storage.policy,'dsh')as p:ref=p.turn_ref(key)
  self.record('8',event='private-latest',source='private-source',ref=ref)
  with PrivacyStore(self.storage.policy,'dsh')as p:p.block(key)
  row,_=await self.pair(b);self.assertEqual(row,{'更正进度':'待核验','允许执行':False})
 async def test_latest_source_hold_unknown_never_falls_back(self):
  b=await self.compose();self.record();self.record('8',event='held',source='held-source')
  with self.ledger.connect(write=True)as db:db.execute('INSERT INTO source_holds VALUES(?,?)',('held-source','unconfirmed'))
  row,_=await self.pair(b);self.assertEqual(row,{'更正进度':'待核验','允许执行':False})
 async def test_latest_source_removed_unknown_never_falls_back(self):
  b=await self.compose();self.record();self.record('8',event='latest',source='latest-source')
  self.ledger.record(self.holder.reviewer.claim,event_id='removed',source='latest-source',kind='user',action='remove_source')
  row,_=await self.pair(b);self.assertEqual(row,{'更正进度':'待核验','允许执行':False})
 async def test_explicit_ledger_withdrawal_preserves_existing_saved_withdrawn_semantics(self):
  b=await self.compose();self.record();self.record(event='withdraw',source='withdraw-source',action='withdraw')
  row,_=await self.pair(b);self.assertTrue(row['更正已保存']);self.assertIn('当前记录已撤回',row['原因']);self.assertFalse(row['允许执行'])
 async def test_foreign_claim_and_branch_corrections_never_select(self):
  b=await self.compose();self.record(claim=Claim('other-driver','version'));self.record(event='foreignbranch',source='branch',claim=Claim('driver','version',branch='other'))
  row,_=await self.pair(b);self.assertEqual(row,{'更正进度':'待核验','允许执行':False})
 async def test_newer_correction_between_context_revision_rejects_pair(self):
  b=await self.compose();self.record();reads=b.create_reads(1);await reads.request(self.readerscope(),'context','查看当前更正进度',recheck=lambda:True);self.record('8',event='next',source='next')
  with self.assertRaises((PermissionError,RuntimeError,ValueError)):await reads.request(self.readerscope(),'revision','',recheck=lambda:True)
 async def test_privacy_change_between_pair_prevents_delivery(self):
  b=await self.compose();key=turn_key(self.scope.project,'private')
  with PrivacyStore(self.storage.policy,'dsh')as p:ref=p.turn_ref(key)
  self.record(ref=ref);reads=b.create_reads(1);await reads.request(self.readerscope(),'context','查看当前更正进度',recheck=lambda:True)
  with PrivacyStore(self.storage.policy,'dsh')as p:p.block(key)
  with self.assertRaises((PermissionError,RuntimeError,ValueError)):await reads.request(self.readerscope(),'revision','',recheck=lambda:True)
 async def test_revoked_owner_or_replaced_reviewer_method_prevents_progress(self):
  b=await self.compose();self.record();self.holder.reviewer.check_current=lambda:True
  with self.assertRaises((PermissionError,RuntimeError,ValueError)):await self.pair(b)
 async def test_optional_alias_missing_keeps_prior_factory_contract(self):
  self.runtime.options.pop('progress_query');b=await self.compose();self.record();row,_=await self.pair(b)
  self.assertNotIn('更正已保存',row)
 async def test_progress_query_pinned_on_restart_and_bounded_startup_only(self):
  from memory_guard.isolated_dsh_intent_factory import create_worker
  b=await self.compose();await b.close();self.runtime.options['progress_query']='其他固定查询'
  with self.assertRaisesRegex(ValueError,'restart intent binding'):await create_worker(self.runtime)
 async def test_invalid_progress_query_rejected_before_identity_and_engine(self):
  from memory_guard.isolated_dsh_intent_factory import create_worker
  for value in [None,True,'','x'*257]:
   self.runtime.options['progress_query']=value
   with self.assertRaises((ValueError,TypeError)):await create_worker(self.runtime)
  self.assertFalse((self.work/'intent-factory-binding.json').exists())
 async def test_alias_extension_cannot_supply_event_path_or_different_scope(self):
  b=await self.compose();self.record()
  for query in ['查看当前更正进度 correction1','查看当前更正进度 C:/other','其他项目查看当前更正进度']:
   row,_=await self.pair(b,query);self.assertNotIn('更正已保存',row)
 async def test_absent_marker_collision_fails_closed_without_foreign_event_receipt(self):
  from memory_guard.ledger import fingerprint
  b=await self.compose();event='unavailable-progress-'+fingerprint([self.binding,self.holder.reviewer.claim.key]);self.record(event=event,claim=Claim('other','version'))
  with self.assertRaises((ValueError,PermissionError)):await self.pair(b)

def load_tests(loader,tests,pattern):return unittest.TestSuite(LatestProgress(n)for n in vars(LatestProgress)if n.startswith('test_'))
if __name__=='__main__':unittest.main(verbosity=2)
