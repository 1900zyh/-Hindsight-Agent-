"""Real engine candidate hook and protected semantic reads, synthetic reviewer."""
import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from uuid import uuid4

from .pg_reprocess import Reprocess,FixtureReplies,FixtureVectors

class SemanticPages(Reprocess):
 client="dsh"
 async def open_engine(self):
  global SemanticPage,SemanticPageHost,SemanticCandidateValidator
  from memory_guard.semantic_pages import SemanticPage,SemanticPageHost,SemanticCandidateValidator
  import asyncpg
  from hindsight_api.engine.memory_engine import MemoryEngine
  from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
  from hindsight_api.engine.task_backend import SyncTaskBackend
  from hindsight_api.models import RequestContext
  from memory_guard.hindsight import HindsightSources
  from memory_guard.pages import Pages
  data,settings=self.database
  self.db=await asyncpg.connect(**settings,server_settings={'default_transaction_read_only':'on'})
  self.addAsyncCleanup(self.db.close);self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
  self.validator=SemanticCandidateValidator({})
  dsn='postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings)
  def engine(validator=None):
   return MemoryEngine(db_url=dsn,memory_llm_provider='none',skip_llm_verification=True,operation_validator=validator,
    cross_encoder=RRFPassthroughCrossEncoder(),embeddings=FixtureVectors(),task_backend=SyncTaskBackend(),
    query_analyzer=SimpleNamespace(load=lambda:None),pool_min_size=1,pool_max_size=3)
  self.engine,self.reader_engine=engine(self.validator),engine()
  for item in (self.engine,self.reader_engine):
   self.addAsyncCleanup(item.close);item._llm_config=item._retain_llm_config=item._consolidation_llm_config=FixtureReplies();await item.initialize()
  self.script=self.engine._retain_llm_config;self.request=RequestContext(internal=True)
  self.sources=HindsightSources(self.reader_engine,self.request,self.scope,self.bank)
  self.pages=Pages(self.ledger);self.allowed=True;self.review_mode='supported';self.requests=[];self.decisions=[];self.after_review=None

 async def make_page(self,category='deployment',branch=''):
  from memory_guard import Claim
  from memory_guard.hindsight import SourceSpec
  if category=='initiative':claim,kind,value=Claim('alpha','initiative'),'registration','已立项'
  elif category=='withdrawal':claim,kind,value=Claim('alpha','withdrawal'),'user','已撤回'
  elif category=='acceptance':claim,kind,value=Claim('alpha','acceptance',build='build-1',attempt='1'),'test','通过'
  else:claim,kind,value=Claim('alpha','deployment',environment='staging',build='build-1'),'runtime','已部署'
  claim=replace(claim,branch=branch)
  line=claim.label()+' = '+value;self.script.lines.append(line)
  document='source-'+category
  [[fact]]=await self.engine.retain_batch_async(self.bank,[dict(content=line,document_id=document,
   metadata=dict(client=self.scope.client,project=self.scope.project,revision='r1'))],request_context=self.request)
  spec=SourceSpec(self.scope,self.bank,claim,value,document,'r1',fact,kind=kind)
  checked=await self.sources.resolve(spec);self.assertEqual(checked['status'],'verified')
  self.ledger.record(event_id='initial-'+category,**checked['record'])
  page=str(uuid4());name={'initiative':'立项核验','deployment':'部署核验','withdrawal':'撤回核验','acceptance':'验收核验'}[category]
  await self.engine.create_mental_model(self.bank,name,'当前完整状态','seed pending',mental_model_id=page,request_context=self.request)
  return SemanticPage(page,name,(spec,),branch=branch)

 async def reviewer(self,request):
  self.requests.append(json.loads(json.dumps(request)))
  original=request['evidence'][0]
  row=dict(start=0,end=len(request['text']),text=request['text'],category=original['category'],verdict=self.review_mode,
   evidence=[dict(source=original['source'],version=original['version'],start=0,end=len(original['text']),quote=original['text'])])
  response=dict(format='semantic-page-decision-v1',input_binding=request['input_binding'],
   reviewer_version=request['reviewer_version'],rules_version=request['rules_version'],complete_coverage=True,segments=[row])
  if self.after_review:await self.after_review(request,response)
  self.decisions.append(json.loads(json.dumps(response)))
  return response

 def host(self,pages,validator=None,reviewer=None,reviewer_version='fixture-reviewer-v1',rules_version='semantic-rules-v1'):
  host=SemanticPageHost(ledger=self.ledger,sources=self.sources,validator=validator or self.validator,registrations=tuple(pages),
   reviewer=reviewer or self.reviewer,reviewer_version=reviewer_version,rules_version=rules_version,is_authorized=lambda:self.allowed)
  self.addCleanup(host.close);return host

 def draft(self,content,page):
  from hindsight_api.engine.response_models import ReflectResult
  async def reflect(**kwargs):
   return ReflectResult(text=content,based_on={'world':[dict(id=page.specs[0].fact_id,text=page.specs[0].line)]})
  self.engine.reflect_async=reflect

 async def test_four_categories_paraphrase_reaches_current_without_marking_canonical_pages_verified(self):
  contents={'initiative':'alpha项目已有正式立项记录。','deployment':'alpha已经部署在预发布环境，构建为build-1。',
   'withdrawal':'针对alpha的先前许可已被撤回。','acceptance':'alpha的build-1在第1轮验收中通过。'}
  # Separate fixtures retain one category at a time in the same bank.
  pages=[await self.make_page(category) for category in contents]
  host=self.host(pages)
  for category,page in zip(contents,pages):
   self.draft(contents[category],page)
   result=await host.refresh(self.engine,page.page_id,request_context=self.request)
   self.assertEqual((result['status'],result['context'].strip()),('verified',contents[category]))
   self.assertEqual((await host.current(page.page_id))['status'],'verified')
   model=await self.reader_engine.get_mental_model(self.bank,page.page_id,detail='full',request_context=self.request)
   self.assertFalse(self.pages.current(self.sources.snapshot(model,revision=self.ledger.revision))['verified'])
   self.assertTrue(any(job['page']==page.page_id for job in self.pages.pending()))
  self.assertEqual(len(self.requests),4)
  self.evidence.append(dict(stage='semantic-four-categories-real-engine',categories=list(contents),actual_candidate_hooks=4,
   protected_current_reads=8,reviews=[dict(request=q,response=r) for q,r in zip(self.requests,self.decisions)],
   canonical_page_verified=False,semantic_reviewer='scripted',real_model_calls=0,
   model_accuracy_established=False,formal_service_installed=False))

 async def test_unknown_or_contradicted_reviewer_rejects_actual_engine_write(self):
  from hindsight_api.engine.memory_engine import MentalModelRefreshError
  page=await self.make_page();host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  for verdict in ('unknown','contradicted'):
   self.review_mode=verdict
   with self.assertRaises(MentalModelRefreshError):await host.refresh(self.engine,page.page_id,request_context=self.request)
  self.assertEqual((await self.reader_engine.get_mental_model(self.bank,page.page_id,detail='full',request_context=self.request))['content'].strip(),'seed pending')
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')

 async def test_bad_binding_coverage_and_source_spans_never_create_proof(self):
  page=await self.make_page();host=self.host([page]);content='alpha已部署于预发布环境。'
  async def wrong_binding(q,r):r['input_binding']='0'*64
  async def missing_tail(q,r):r['segments'][0]['end']-=1;r['segments'][0]['text']=q['text'][:-1]
  async def wrong_source(q,r):r['segments'][0]['evidence'][0]['source']='foreign'
  async def wrong_span(q,r):r['segments'][0]['evidence'][0]['quote']='invented'
  async def missing_schema(q,r):r['approved']=True
  for mutation in (wrong_binding,missing_tail,wrong_source,wrong_span,missing_schema):
   self.after_review=mutation
   with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,content)
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)

 async def test_delete_source_or_revoke_after_review_rejects_before_proof(self):
  page=await self.make_page();host=self.host([page])
  async def revoke(q,r):self.allowed=False
  self.after_review=revoke
  with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'alpha已部署于预发布环境。')
  self.allowed=True
  async def remove(q,r):await self.engine.delete_document(page.specs[0].document_id,self.bank,request_context=self.request)
  self.after_review=remove
  with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'alpha已部署于预发布环境。')
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)

 async def test_different_candidate_digests_coexist_and_reviewer_version_change_requires_reaudit(self):
  page=await self.make_page();host=self.host([page])
  one,two=await asyncio.gather(host.audit(page.page_id,page.name,'alpha已经部署在预发布环境。'),
   host.audit(page.page_id,page.name,'预发布环境中alpha部署已完成。'))
  self.assertNotEqual(one['input_binding'],two['input_binding'])
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],2)
  self.draft('alpha已经部署在预发布环境。',page);self.assertEqual((await host.refresh(self.engine,page.page_id,request_context=self.request))['status'],'verified')
  fresh_validator=SemanticCandidateValidator({});fresh=self.host([page],validator=fresh_validator,reviewer_version='fixture-reviewer-v2')
  self.assertEqual((await fresh.current(page.page_id))['status'],'unavailable')
  self.assertEqual((await fresh.current(page.page_id,reaudit=True))['status'],'verified')

 async def test_current_rejects_changed_actual_page_and_missing_or_stale_evidence(self):
  page=await self.make_page();host=self.host([page]);content='alpha已部署于预发布环境。';self.draft(content,page)
  self.assertEqual((await host.refresh(self.engine,page.page_id,request_context=self.request))['status'],'verified')
  await self.engine.update_mental_model(self.bank,page.page_id,content='alpha部署已经进入生产环境。',request_context=self.request)
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  await self.engine.update_mental_model(self.bank,page.page_id,content=content,request_context=self.request)
  await self.engine.delete_document(page.specs[0].document_id,self.bank,request_context=self.request)
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')


 async def test_existing_verified_host_reader_context_revision_consumes_semantic_proof_and_rechecks_actual_page(self):
  from memory_guard.semantic_pages import SemanticPageRequest
  from memory_guard.host_reader import VerifiedHostReader
  from memory_guard.dsh_reads import DshHostReads
  page=await self.make_page();host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  self.assertEqual((await host.refresh(self.engine,page.page_id,request_context=self.request))['status'],'verified')
  def select(query):
   return SemanticPageRequest(self.scope,self.bank,'',page.page_id,host) if query=='页面摘要' else None
  reader=VerifiedHostReader(self.ledger,self.sources,[],semantic_lookup=select)
  context=await reader.request(self.scope.client,self.scope.project,'context','页面摘要')
  self.assertIn('alpha已部署于预发布环境',context['context']);self.assertIn('允许执行',context['context'])
  self.assertEqual((await reader.request(self.scope.client,self.scope.project,'revision'))['revision'],context['revision'])
  await reader.request(self.scope.client,self.scope.project,'context','页面摘要')
  await self.engine.update_mental_model(self.bank,page.page_id,content='alpha已经发布到生产环境。',request_context=self.request)
  with self.assertRaises((PermissionError,RuntimeError)):
   await reader.request(self.scope.client,self.scope.project,'revision')
  self.evidence.append(dict(stage='semantic-existing-reader-context-revision',actual_verified_host_reader=True,
   semantic_context_delivered=True,changed_page_rejected_before_pair_consumption=True,
   semantic_reviewer='scripted',real_model_calls=0,model_accuracy_established=False))

 async def test_ledger_correction_during_review_never_creates_a_stale_proof(self):
  from memory_guard import Claim
  page=await self.make_page('withdrawal');host=self.host([page])
  async def correction(q,r):
   self.ledger.record(page.specs[0].claim,event_id='correction',source='current-user',kind='user',action='correct',
    value='尚未撤回',expected=self.ledger.revision)
  self.after_review=correction
  with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'针对alpha的许可已被撤回。')
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)

 async def test_reader_selection_wrong_scope_and_close_do_not_fall_back_to_old_summary(self):
  from memory_guard import Scope
  from memory_guard.semantic_pages import SemanticPageRequest
  from memory_guard.host_reader import VerifiedHostReader
  page=await self.make_page();host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  await host.refresh(self.engine,page.page_id,request_context=self.request)
  wrong=VerifiedHostReader(self.ledger,self.sources,[],semantic_lookup=lambda _:SemanticPageRequest(Scope('dsh','foreign'),self.bank,'',page.page_id,host))
  with self.assertRaises(PermissionError):await wrong.request(self.scope.client,self.scope.project,'context','页面摘要')
  host.close()
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')

 async def test_restart_same_proof_rechecks_sources_but_new_version_does_not_restore_old_approval(self):
  page=await self.make_page();first=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  await first.refresh(self.engine,page.page_id,request_context=self.request);count=len(self.requests);first.close()
  fresh=self.host([page],validator=SemanticCandidateValidator({}))
  self.assertEqual((await fresh.current(page.page_id))['status'],'verified');self.assertEqual(len(self.requests),count)
  await self.engine.delete_document(page.specs[0].document_id,self.bank,request_context=self.request)
  self.assertEqual((await fresh.current(page.page_id))['status'],'unavailable')


 async def test_actual_dsh_host_reads_uses_semantic_selection_and_independent_pair_recheck(self):
  from memory_guard.semantic_pages import SemanticPageRequest
  from memory_guard.host_reader import VerifiedHostReader
  from memory_guard.dsh_reads import DshHostReads
  page=await self.make_page();host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  await host.refresh(self.engine,page.page_id,request_context=self.request)
  home=self.ledger.directory/'semantic-gateway';home.mkdir()
  selection=SemanticPageRequest(self.scope,self.bank,'',page.page_id,host)
  channel=DshHostReads(self.ledger,self.sources,home=home,is_authorized=lambda:self.allowed,
   reader_factory=lambda:VerifiedHostReader(self.ledger,self.sources,[],semantic_lookup=lambda q:selection if q=='页面摘要' else None))
  self.addCleanup(channel.close)
  scope=dict(client='dsh',project=self.scope.project,home=str(home),branch='',zone='')
  context=await channel.request(scope,'context','页面摘要',recheck=lambda:True)
  self.assertIn('alpha已部署于预发布环境',context['context'])
  self.assertEqual((await channel.request(scope,'revision',recheck=lambda:True))['revision'],context['revision'])
  await channel.request(scope,'context','页面摘要',recheck=lambda:True)
  self.allowed=False
  with self.assertRaises(PermissionError):await channel.request(scope,'revision',recheck=lambda:True)
  self.evidence.append(dict(stage='semantic-dsh-actual-reader-pair',actual_dsh_host_reads=True,
   semantic_context_received=True,revoked_pair_rejected=True,semantic_reviewer='scripted',real_model_calls=0))


 async def test_actual_native_sdk_provider_inputs_receive_semantic_summary_through_existing_reader_gateway(self):
  import os,subprocess,tempfile
  from pathlib import Path
  from memory_guard.semantic_pages import SemanticPageRequest
  from memory_guard.host_reader import VerifiedHostReader
  page=await self.make_page();host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  await host.refresh(self.engine,page.page_id,request_context=self.request)
  selection=SemanticPageRequest(self.scope,self.bank,'',page.page_id,host)
  reader=VerifiedHostReader(self.ledger,self.sources,[],semantic_lookup=lambda q:selection if q=='页面摘要' else None)
  sdk=self.sdk_root
  # Explicit package is captured before pg_fixture isolates HOME.
  package=self.package
  repo=Path(__file__).resolve().parents[1]
  env={k:v for k,v in os.environ.items() if k.upper() in ('PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
  with tempfile.TemporaryDirectory(prefix='guard-semantic-sdk-') as folder:
   child=await asyncio.create_subprocess_exec('node',str(repo/'tests_guard/semantic_page_sdk.mjs'),folder,str(sdk),str(package),self.scope.project,
    cwd=repo,env=env,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,
    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
   receipt=None;reads=[]
   async def interact():
    nonlocal receipt
    while line:=await child.stdout.readline():
     frame=json.loads(line)
     if frame['type']=='done':receipt=frame['receipt'];return
     self.assertEqual(frame['type'],'read');scope=frame['scope']
     self.assertEqual((scope['client'],scope['project']),('dsh',self.scope.project))
     reads.append(frame['operation'])
     try:answer=dict(id=frame['id'],result=await reader.request('dsh',self.scope.project,frame['operation'],frame.get('query') or ''))
     except Exception as error:answer=dict(id=frame['id'],error=str(error))
     child.stdin.write((json.dumps(answer,ensure_ascii=False)+'\n').encode());await child.stdin.drain()
   try:
    await asyncio.wait_for(interact(),30);child.stdin.close();await asyncio.wait_for(child.wait(),10)
    errors=(await child.stderr.read()).decode('utf8');self.assertEqual(child.returncode,0,errors+str(receipt))
   finally:
    if child.returncode is None:child.kill();await child.wait()
   self.assertEqual(receipt['status'],'passed');self.assertEqual(reads,['context','revision','context','revision'])
   self.assertEqual(receipt['realModelCalls'],0)
   self.evidence.append(dict(stage='semantic-native-sdk-inputs',synthetic=True,semantic_reviewer='scripted',
    actual_sdk=True,real_engine=True,protected_reader=True,real_model_calls=0,formal_desktop_installed=False,
    inputs=receipt['inputs'],summary_inputs=receipt['summaryInputs'],read_operations=reads,versions=receipt['versions']))


 async def test_page_replaced_during_post_readback_source_await_is_rejected_at_final_actual_page_check(self):
  page=await self.make_page();host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  await host.refresh(self.engine,page.page_id,request_context=self.request)
  original=host._request;count=0
  async def replaced(*args):
   nonlocal count
   result=await original(*args);count+=1
   if count==2:
    await self.engine.update_mental_model(self.bank,page.page_id,content='alpha已部署在生产环境。',request_context=self.request)
   return result
  host._request=replaced
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')

 async def test_reviewer_synchronously_mutating_source_binding_cannot_create_or_reuse_proof(self):
  page=await self.make_page();host=self.host([page])
  async def change(q,r):self.sources.bank='foreign'
  self.after_review=change
  with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'alpha已部署于预发布环境。')
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)


 async def test_reader_request_branch_cannot_relabel_a_registered_release_page_as_main(self):
  from memory_guard.semantic_pages import SemanticPageRequest
  from memory_guard.host_reader import VerifiedHostReader
  page=await self.make_page(branch='release');host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  await host.refresh(self.engine,page.page_id,request_context=self.request)
  wrong=VerifiedHostReader(self.ledger,self.sources,[],branch='main',semantic_lookup=lambda _:SemanticPageRequest(self.scope,self.bank,'main',page.page_id,host))
  with self.assertRaises(PermissionError):await wrong.request('dsh',self.scope.project,'context','页面摘要','main')
  good=VerifiedHostReader(self.ledger,self.sources,[],branch='release',semantic_lookup=lambda _:SemanticPageRequest(self.scope,self.bank,'release',page.page_id,host))
  result=await good.request('dsh',self.scope.project,'context','页面摘要','release')
  self.assertIn('alpha已部署',result['context'])
  self.assertEqual((await good.request('dsh',self.scope.project,'revision',branch='release'))['revision'],result['revision'])
  with self.assertRaises(ValueError):SemanticPage(page.page_id,page.name,page.specs,branch='main')


 async def test_explicit_contradiction_cannot_bypass_candidate_hook_through_reaudit_current(self):
  page=await self.make_page();host=self.host([page])
  with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'# 尚未部署\n\nalpha已部署。')
  self.assertEqual(self.requests,[])


 async def test_two_independently_retained_originals_support_the_same_current_claim(self):
  from memory_guard.hindsight import SourceSpec
  from hindsight_api.engine.response_models import ReflectResult
  page=await self.make_page();one=page.specs[0];document='second-original'
  [[fact]]=await self.engine.retain_batch_async(self.bank,[dict(content=one.line,document_id=document,
   metadata=dict(client=self.scope.client,project=self.scope.project,revision='r2'))],request_context=self.request)
  two=SourceSpec(self.scope,self.bank,one.claim,one.value,document,'r2',fact,kind=one.kind)
  checked=await self.sources.resolve(two);self.assertEqual(checked['status'],'verified')
  self.ledger.record(event_id='second-retained-evidence',**checked['record'])
  resolved=self.ledger.resolve(one.claim)
  self.assertEqual(resolved['status'],'verified');self.assertEqual(set(resolved['evidence']),{one.source,two.source})
  page=SemanticPage(page.page_id,page.name,(one,two));host=self.host([page])
  async def reflect(**kwargs):return ReflectResult(text='alpha已经部署于预发布环境。',based_on={'world':[dict(id=s.fact_id,text=s.line) for s in (one,two)]})
  self.engine.reflect_async=reflect
  result=await host.refresh(self.engine,page.page_id,request_context=self.request)
  self.assertEqual(result['status'],'verified');self.assertEqual(set(result['sources']),{one.source,two.source})
  self.assertEqual(len(self.requests[-1]['evidence']),2)


 async def test_semantic_short_answer_path_emits_nothing_after_initial_context_or_revocation(self):
  from memory_guard.semantic_pages import SemanticPageRequest
  from memory_guard.host_reader import VerifiedHostReader
  page=await self.make_page();host=self.host([page]);self.draft('alpha已部署于预发布环境。',page)
  await host.refresh(self.engine,page.page_id,request_context=self.request)
  selection=SemanticPageRequest(self.scope,self.bank,'',page.page_id,host)
  for revoke in (False,True):
   self.allowed=True
   reader=VerifiedHostReader(self.ledger,self.sources,[],semantic_lookup=lambda _:selection)
   original=reader.request
   async def request(*args,**kwargs):
    result=await original(*args,**kwargs)
    if revoke:self.allowed=False
    return result
   reader.request=request;writes=[]
   self.assertIs(await reader.send_answer('dsh',self.scope.project,'页面摘要',writes.append),False)
   self.assertEqual(writes,[])


 async def test_reviewer_cannot_replace_exact_ledger_sources_or_pages_ledger_with_same_scope_objects(self):
  from memory_guard import Ledger
  from memory_guard.hindsight import HindsightSources
  page=await self.make_page();host=self.host([page])
  original_ledger,original_sources,original_pages_ledger=host.ledger,host.sources,host.pages.ledger
  # Same database and scope ensure state equality alone cannot detect replacement.
  replacement_ledger=Ledger(self.ledger.directory.parents[1],self.scope)
  self.assertIsNot(replacement_ledger,self.ledger);self.assertEqual(replacement_ledger.path,self.ledger.path)
  replacement_sources=HindsightSources(self.reader_engine,self.request,self.scope,self.bank)
  for field in ('ledger','sources','pages_ledger'):
   with self.subTest(field=field):
    async def change(q,r):
     if field=='ledger':host.ledger=replacement_ledger
     elif field=='sources':host.sources=replacement_sources
     else:host.pages.ledger=replacement_ledger
    self.after_review=change
    try:
     with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'alpha已部署于预发布环境。')
     self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
    finally:
     host.ledger,host.sources,host.pages.ledger=original_ledger,original_sources,original_pages_ledger
    with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)

def load_tests(loader,tests,pattern):
 return unittest.TestSuite(SemanticPages(n) for n in loader.getTestCaseNames(SemanticPages) if n in vars(SemanticPages))
if __name__=='__main__':
 import os
 from pathlib import Path
 from .pg_fixture import run_isolated
 import argparse,sys
 parser=argparse.ArgumentParser(add_help=False)
 parser.add_argument('--package',required=True,type=Path)
 parser.add_argument('--dsh-sdk-root',required=True,type=Path)
 options,remaining=parser.parse_known_args()
 SemanticPages.package=options.package.resolve(strict=True)
 SemanticPages.sdk_root=options.dsh_sdk_root.resolve(strict=True)
 sys.argv=[sys.argv[0],*remaining]
 run_isolated(SemanticPages,__doc__)
