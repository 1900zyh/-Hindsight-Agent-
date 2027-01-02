"""Real corrected originals, semantic maintenance and protected progress reads."""
import asyncio
from functools import partial
import json
import unittest
from .pg_semantic_maintenance import SemanticMaintenance

class SemanticCorrection(SemanticMaintenance):
 async def corrected(self):
  from memory_guard.async_maintenance import AsyncMaintenance
  from memory_guard.hindsight import SourceSpec
  from memory_guard.semantic_pages import SemanticPage,SemanticCandidateValidator
  from hindsight_api.engine.response_models import ReflectResult
  page,old,_,_=await self.prepare();one=page.specs[0]
  line=one.claim.label()+' = 部署已完成';self.script.lines.append(line)
  [[fact]]=await self.engine.retain_batch_async(self.bank,[dict(content=line,document_id='corrected-source',
   metadata=dict(client=self.scope.client,project=self.scope.project,revision='r2'))],request_context=self.request)
  spec=SourceSpec(self.scope,self.bank,one.claim,'部署已完成','corrected-source','r2',fact,kind=one.kind)
  checked=await self.sources.resolve(spec);self.assertEqual(checked['status'],'verified')
  self.ledger.record(event_id='semantic-correction',expected=self.ledger.revision,action='correct',**checked['record'])
  old.close();self.validator=SemanticCandidateValidator({});self.engine._operation_validator=self.validator
  page=SemanticPage(page.page_id,page.name,(spec,));host=self.host([page]);host.reviewer_usage=lambda q:dict(input_binding=q['input_binding'],no_calls=True,calls=[])
  reflect=self.engine.reflect_async
  async def new_reflect(**kwargs):
   await reflect(**kwargs)
   return ReflectResult(text='alpha的预发布部署已完成复核。',based_on={'world':[dict(id=spec.fact_id,text=spec.line)]})
  self.engine.reflect_async=new_reflect
  worker=AsyncMaintenance(self.ledger,bank_id=self.bank,daily_limit=100,per_refresh=20,lease=30,semantic_host=host)
  publish=partial(host.publish_for_maintenance,engine=self.engine,request_context=self.request,is_authorized=lambda:self.allowed)
  return page,host,worker,publish

 def reader(self,host,event='semantic-correction'):
  from memory_guard.host_reader import VerifiedHostReader,CorrectionProgressRequest
  return VerifiedHostReader(self.ledger,self.sources,[],correction_semantic_hosts=(host,),
   correction_lookup=lambda query:CorrectionProgressRequest(self.scope,'',event) if query=='更正进度' else None)

 async def progress(self,host):
  from memory_guard.semantic_correction import SemanticCorrectionReader
  return await SemanticCorrectionReader(self.ledger,self.sources,(host,)).read('semantic-correction')

 async def test_corrected_manifest_maintenance_and_real_current_are_counted_separately_from_canonical(self):
  from memory_guard.correction_progress import correction_progress
  page,host,worker,publish=await self.corrected()
  initial=await self.progress(host);self.assertEqual(initial['progress']['semantic_verified_pages'],0)
  self.assertEqual(await worker.step(publish,is_authorized=lambda:self.allowed),'semantic_verified')
  current=await self.progress(host)
  self.assertEqual([current['progress'][k] for k in ('verified_pages','canonical_verified_pages','semantic_verified_pages','current_verified_pages','affected_pages')],[0,0,1,1,1])
  self.assertEqual(current['progress']['reasons'],[])
  self.assertEqual(correction_progress(self.ledger,'semantic-correction')['verified_pages'],0)
  reader=self.reader(host);result=await reader.request('dsh',self.scope.project,'context','更正进度')
  row=json.loads(result['context']);self.assertEqual(row['语义页面实时通过'],1);self.assertEqual(row['本地回读通过'],0)
  self.assertIs(row['允许执行'],False);self.assertNotIn(page.page_id,result['context']);self.assertNotIn('hs-',result['context'])
  self.assertEqual(await reader.request('dsh',self.scope.project,'revision'),dict(revision=result['revision'],context=''))
  writes=[];self.assertIs(await reader.send_answer('dsh',self.scope.project,'更正进度',writes.append),False);self.assertEqual(writes,[])
  self.evidence.append(dict(stage='semantic-correction-live-progress',real_engine=True,temporary_pg=True,
   actual_corrected_original=True,fixed_new_manifest=True,semantic_maintenance=True,protected_current=True,
   canonical_local_verified=0,semantic_current_verified=1,current_verified=1,affected_pages=1,
   context_revision_pair=True,short_answer_emitted=False,real_model_calls=0,semantic_reviewer='scripted',formal_service_installed=False))

 async def test_source_removed_after_context_rejects_old_pair_and_new_progress_is_zero(self):
  page,host,worker,publish=await self.corrected();await worker.step(publish,is_authorized=lambda:self.allowed)
  reader=self.reader(host);await reader.request('dsh',self.scope.project,'context','更正进度')
  await self.engine.delete_document(page.specs[0].document_id,self.bank,request_context=self.request)
  with self.assertRaises(RuntimeError):await reader.request('dsh',self.scope.project,'revision')
  current=await self.progress(host);self.assertEqual(current['progress']['semantic_verified_pages'],0)

 async def test_revocation_pending_gate_and_unknown_settlement_reject_old_pairs_without_revision_change(self):
  from memory_guard.reader import _state
  page,host,worker,publish=await self.corrected();await worker.step(publish,is_authorized=lambda:self.allowed)
  for change in ('revocation','pending','settlement','proof'):
   with self.subTest(change=change):
    reader=self.reader(host);await reader.request('dsh',self.scope.project,'context','更正进度');state=_state(self.ledger)
    with self.ledger.connect() as db:
     gate=dict(db.execute('SELECT * FROM semantic_page_maintenance WHERE page=?',(page.page_id,)).fetchone())
     proofs=[tuple(row) for row in db.execute('SELECT * FROM semantic_page_proofs')]
    if change=='revocation':self.allowed=False
    else:
     with self.ledger.connect(write=True) as db:
      if change=='pending':db.execute("UPDATE semantic_page_maintenance SET status='pending' WHERE page=?",(page.page_id,))
      elif change=='settlement':db.execute('UPDATE usage SET settled=0 WHERE job=?',(gate['ticket'],))
      else:db.execute('DELETE FROM semantic_page_proofs')
    self.assertEqual(_state(self.ledger),state)
    with self.assertRaises(RuntimeError):await reader.request('dsh',self.scope.project,'revision')
    self.assertEqual((await self.progress(host))['progress']['semantic_verified_pages'],0)
    self.allowed=True
    with self.ledger.connect(write=True) as db:
     db.execute("UPDATE semantic_page_maintenance SET status='verified' WHERE page=?",(page.page_id,))
     db.execute('UPDATE usage SET settled=1 WHERE job=?',(gate['ticket'],))
     db.executemany('INSERT OR REPLACE INTO semantic_page_proofs VALUES(?,?,?)',proofs)

 async def test_late_usage_rejects_old_pair_and_keeps_progress_zero(self):
  page,host,worker,publish=await self.corrected();captures=[]
  async def save(*args):captures.append(args[-1]);return await publish(*args)
  await worker.step(save,is_authorized=lambda:self.allowed)
  reader=self.reader(host);await reader.request('dsh',self.scope.project,'context','更正进度')
  captures[0].reject_late()
  with self.assertRaises(RuntimeError):await reader.request('dsh',self.scope.project,'revision')
  await asyncio.sleep(0)
  self.assertEqual((await self.progress(host))['progress']['semantic_verified_pages'],0)
  self.assertTrue(worker.paused())

 async def test_successful_current_refresh_counts_even_with_canonical_pending_job(self):
  page,host,worker,publish=await self.corrected()
  self.assertEqual((await host.refresh(self.engine,page.page_id,request_context=self.request))['status'],'verified')
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT state FROM jobs WHERE page=? ORDER BY rev DESC',(page.page_id,)).fetchone()[0],'pending')
  self.assertEqual((await self.progress(host))['progress']['semantic_verified_pages'],1)

 async def test_page_change_between_awaits_refuses_mixed_progress_snapshot(self):
  page,host,worker,publish=await self.corrected();await worker.step(publish,is_authorized=lambda:self.allowed)
  current=host.current;calls=0
  async def changed(*args,**kwargs):
   nonlocal calls
   result=await current(*args,**kwargs);calls+=1
   if calls==1:await self.engine.update_mental_model(self.bank,page.page_id,content='未审核的新版正文。',request_context=self.request)
   return result
  host.current=changed
  with self.assertRaises(RuntimeError):await self.progress(host)

 async def test_partial_semantic_registry_keeps_unchecked_external_page_pending(self):
  from memory_guard.pages import Pages
  page,host,worker,publish=await self.corrected()
  Pages(self.ledger).register('unregistered-progress-page',[page.specs[0].claim])
  await worker.step(publish,is_authorized=lambda:self.allowed)
  progress=(await self.progress(host))['progress']
  self.assertEqual((progress['semantic_verified_pages'],progress['current_verified_pages'],progress['affected_pages']),(1,1,2))
  self.assertIn('live_readback_required',progress['reasons']);self.assertIn('readback_pending',progress['reasons'])

 async def test_unrelated_pure_local_canonical_page_keeps_its_original_count(self):
  from dataclasses import replace
  from memory_guard import Claim
  from memory_guard.pages import Pages
  page,host,worker,publish=await self.corrected();claim=Claim('beta','version')
  pages=Pages(self.ledger);pages.register('local-progress',[claim])
  self.ledger.record(claim,event_id='local-old',source='local-old',kind='user',value='6')
  self.ledger.record(claim,event_id='local-new',source='local-new',kind='user',value='7',action='correct',expected=self.ledger.revision)
  draft=replace(pages.draft('local-progress','本地进度'),refreshed='fixture-stamp');self.assertEqual(pages.verify(draft,draft),'verified')
  reader=self.reader(host,event='local-new');response=await reader.request('dsh',self.scope.project,'context','更正进度')
  row=json.loads(response['context'])
  self.assertEqual((row['本地回读通过'],row['规范页面本地通过'],row['语义页面实时通过'],row['当前核验通过']),(1,1,0,1))
  await reader.request('dsh',self.scope.project,'revision')

 async def test_registry_same_scope_replacement_wrong_branch_and_duplicate_host_are_rejected(self):
  from memory_guard import Ledger
  from memory_guard.semantic_correction import SemanticCorrectionReader
  from memory_guard.hindsight import HindsightSources
  page,host,worker,publish=await self.corrected()
  for hosts,branch in (((host,host),''),((host,),'main')):
   with self.subTest(branch=branch),self.assertRaises(ValueError):SemanticCorrectionReader(self.ledger,self.sources,hosts,branch=branch)
  replacement=HindsightSources(self.reader_engine,self.request,self.scope,self.bank)
  with self.assertRaises(ValueError):SemanticCorrectionReader(self.ledger,replacement,(host,))
  channel=SemanticCorrectionReader(self.ledger,self.sources,(host,));original=host.ledger
  host.ledger=Ledger(self.ledger.directory.parents[1],self.scope)
  try:
   with self.assertRaises(PermissionError):await channel.read('semantic-correction')
  finally:host.ledger=original

 async def test_private_or_superseded_correction_is_omitted_without_semantic_read(self):
  from memory_guard import Claim
  from memory_guard.privacy import PrivacyStore
  from memory_guard.semantic_correction import SemanticCorrectionReader
  page,host,worker,publish=await self.corrected();calls=[];current=host.current
  async def counted(*args,**kwargs):calls.append(args);return await current(*args,**kwargs)
  host.current=counted
  claim=Claim('private-beta','version')
  with PrivacyStore(self.ledger.directory.parent/'privacy.sqlite3','dsh') as policy:
   self.ledger.record(claim,event_id='private-correction',source='private-source',kind='user',value='7',action='correct',expected=self.ledger.revision,turn_ref=policy.turn_ref('private-turn'))
   policy.block('private-turn')
  channel=SemanticCorrectionReader(self.ledger,self.sources,(host,))
  self.assertIsNone(await channel.read('private-correction'));self.assertEqual(calls,[])
  spec=page.specs[0]
  self.ledger.record(spec.claim,event_id='newer-correction',source='newer-source',kind=spec.kind,value='另行核验',action='correct',expected=self.ledger.revision)
  self.assertIsNone(await channel.read('semantic-correction'));self.assertEqual(calls,[])

 async def test_new_current_binding_with_same_count_and_ledger_state_rejects_old_pair(self):
  from memory_guard.reader import _state
  page,host,worker,publish=await self.corrected()
  await host.refresh(self.engine,page.page_id,request_context=self.request)
  reader=self.reader(host);first=await reader.request('dsh',self.scope.project,'context','更正进度');state=_state(self.ledger)
  await self.engine.update_mental_model(self.bank,page.page_id,content='alpha预发布部署的复核已完成。',request_context=self.request)
  model=await self.reader_engine.get_mental_model(self.bank,page.page_id,detail='full',request_context=self.request)
  await host.audit(page.page_id,model['name'],model['content'])
  self.assertEqual(_state(self.ledger),state)
  self.assertEqual((await self.progress(host))['progress']['semantic_verified_pages'],1)
  with self.assertRaises(RuntimeError):await reader.request('dsh',self.scope.project,'revision')
  after=await reader.request('dsh',self.scope.project,'context','更正进度')
  self.assertEqual(json.loads(after['context'])['语义页面实时通过'],1)
  self.assertEqual(after['context'],first['context'])
  await reader.request('dsh',self.scope.project,'revision')

 async def test_later_page_await_cannot_leave_earlier_gate_proof_or_read_receipt_counted(self):
  from uuid import uuid4
  from memory_guard.semantic_pages import SemanticPage,SemanticCandidateValidator
  from memory_guard.semantic_correction import SemanticCorrectionReader
  page,old,_,_=await self.corrected();second_id=str(uuid4())
  await self.engine.create_mental_model(self.bank,page.name,'当前完整状态','seed pending',mental_model_id=second_id,request_context=self.request)
  second=SemanticPage(second_id,page.name,page.specs)
  old.close();self.validator=SemanticCandidateValidator({});self.engine._operation_validator=self.validator
  host=self.host([page,second])
  for target in (page,second):await host.refresh(self.engine,target.page_id,request_context=self.request)
  with self.ledger.connect() as db:
   order=[r[0] for r in db.execute('SELECT page FROM bindings WHERE claim=?',(page.specs[0].claim.key,))]
   proofs=[tuple(row) for row in db.execute('SELECT * FROM semantic_page_proofs')]
   reads=[tuple(row) for row in db.execute('SELECT * FROM semantic_page_reads')]
  earlier,later=order;original=host.current
  for change in ('quarantine','proof','read','version','close'):
   with self.subTest(change=change):
    seen=[]
    async def changed(page_id,**kwargs):
     result=await original(page_id,**kwargs);seen.append(page_id)
     if len(seen)==4:
      self.assertEqual(page_id,later)
      if change=='quarantine':host.quarantine_maintenance(earlier)
      elif change=='version':host.rules_version='changed-rules'
      elif change=='close':host.closed=True
      else:
       with self.ledger.connect(write=True) as db:
        if change=='proof':db.execute('DELETE FROM semantic_page_proofs WHERE page=?',(earlier,))
        else:db.execute("UPDATE semantic_page_reads SET snapshot=? WHERE page=?",('f'*64,earlier))
     return result
    host.current=changed
    try:
     with self.assertRaises((PermissionError,RuntimeError)):
      await SemanticCorrectionReader(self.ledger,self.sources,(host,)).read('semantic-correction')
    finally:
     host.current=original;host._quarantined.clear();host.closed=False;host.rules_version='semantic-rules-v1'
     with self.ledger.connect(write=True) as db:
      db.executemany('INSERT OR REPLACE INTO semantic_page_proofs VALUES(?,?,?)',proofs)
      db.executemany('INSERT OR REPLACE INTO semantic_page_reads VALUES(?,?,?)',reads)

 async def test_last_selection_callback_cannot_replace_source_engine_or_invalidate_gate(self):
  from memory_guard.host_reader import VerifiedHostReader,CorrectionProgressRequest
  page,host,worker,publish=await self.corrected();await worker.step(publish,is_authorized=lambda:self.allowed)
  selected=CorrectionProgressRequest(self.scope,'','semantic-correction')
  for change in ('engine','request','bank','quarantine','proof'):
   with self.subTest(change=change):
    calls=0;engine,request,bank=self.sources.engine,self.sources.request,self.sources.bank
    with self.ledger.connect() as db:proofs=[tuple(row) for row in db.execute('SELECT * FROM semantic_page_proofs')]
    def lookup(query):
     nonlocal calls
     calls+=1
     if calls==4:
      if change=='engine':self.sources.engine=object()
      elif change=='request':self.sources.request=object()
      elif change=='bank':self.sources.bank='foreign'
      elif change=='quarantine':host.quarantine_maintenance(page.page_id)
      else:
       with self.ledger.connect(write=True) as db:db.execute('DELETE FROM semantic_page_proofs')
     return selected
    reader=VerifiedHostReader(self.ledger,self.sources,[],correction_semantic_hosts=(host,),correction_lookup=lookup)
    await reader.request('dsh',self.scope.project,'context','更正进度')
    try:
     with self.assertRaises((PermissionError,RuntimeError)):await reader.request('dsh',self.scope.project,'revision')
    finally:
     self.sources.engine,self.sources.request,self.sources.bank=engine,request,bank;host._quarantined.clear()
     with self.ledger.connect(write=True) as db:db.executemany('INSERT OR REPLACE INTO semantic_page_proofs VALUES(?,?,?)',proofs)

 async def test_last_selection_callback_cannot_change_local_canonical_page_job_or_affected_inventory(self):
  from dataclasses import replace
  from memory_guard import Claim
  from memory_guard.pages import Pages
  from memory_guard.reader import _state
  from memory_guard.host_reader import VerifiedHostReader,CorrectionProgressRequest
  page,host,_,_=await self.corrected();claim=Claim('local-beta','version');pages=Pages(self.ledger)
  pages.register('canonical-progress',[claim])
  self.ledger.record(claim,event_id='canonical-old',source='canonical-old',kind='user',value='6')
  self.ledger.record(claim,event_id='canonical-new',source='canonical-new',kind='user',value='7',action='correct',expected=self.ledger.revision)
  draft=replace(pages.draft('canonical-progress','进度'),refreshed='fixture-stamp')
  self.assertEqual(pages.verify(draft,draft),'verified');selected=CorrectionProgressRequest(self.scope,'','canonical-new')
  for change in ('page','job','inventory'):
   with self.subTest(change=change):
    calls=0;state=_state(self.ledger)
    def lookup(query):
     nonlocal calls
     calls+=1
     if calls==4:
      if change=='inventory':pages.register('late-affected-page',[claim])
      else:
       with self.ledger.connect(write=True) as db:
        if change=='page':db.execute("UPDATE pages SET status='stale' WHERE page='canonical-progress'")
        else:db.execute("UPDATE jobs SET state='pending' WHERE page='canonical-progress'")
     return selected
    reader=VerifiedHostReader(self.ledger,self.sources,[],correction_semantic_hosts=(host,),correction_lookup=lookup)
    response=await reader.request('dsh',self.scope.project,'context','更正进度');self.assertEqual(json.loads(response['context'])['规范页面本地通过'],1)
    try:
     with self.assertRaises(RuntimeError):await reader.request('dsh',self.scope.project,'revision')
     self.assertEqual(_state(self.ledger),state)
    finally:
     with self.ledger.connect(write=True) as db:
      db.execute("UPDATE pages SET status='verified' WHERE page='canonical-progress'")
      db.execute("UPDATE jobs SET state='verified' WHERE page='canonical-progress'")
      db.execute("DELETE FROM bindings WHERE page='late-affected-page'");db.execute("DELETE FROM jobs WHERE page='late-affected-page'")

def load_tests(loader,tests,pattern):
 return unittest.TestSuite(SemanticCorrection(name) for name in loader.getTestCaseNames(SemanticCorrection) if name in vars(SemanticCorrection))

if __name__=='__main__':
 import argparse,sys
 from pathlib import Path
 from .pg_fixture import run_isolated
 parser=argparse.ArgumentParser(add_help=False);parser.add_argument('--package',required=True,type=Path);parser.add_argument('--dsh-sdk-root',required=True,type=Path)
 options,remaining=parser.parse_known_args();SemanticCorrection.package=options.package.resolve(strict=True);SemanticCorrection.sdk_root=options.dsh_sdk_root.resolve(strict=True);sys.argv=[sys.argv[0],*remaining]
 run_isolated(SemanticCorrection,__doc__)
