"""Actual candidate hooks with compact scripted decisions and unchanged proof rules."""
import unittest
from .pg_semantic_pages import SemanticPages

class CompactPages(SemanticPages):
 def compact(self,mode='supported'):
  from memory_guard.compact_reviewer import CompactSemanticReviewer
  self.compact_inputs=[];self.compact_outputs=[]
  async def model(request):
   from copy import deepcopy
   self.compact_inputs.append(deepcopy(request))
   response=dict(segments=[dict(verdict=mode,category=request['evidence'][0]['category'],evidence=[0]) for _ in request['segments']])
   self.compact_outputs.append(deepcopy(response));return response
  return CompactSemanticReviewer(model,reviewer_version='fixture-reviewer-v1',rules_version='semantic-rules-v1')

 async def test_complete_four_category_titles_body_original_spans_reach_real_current(self):
  from copy import deepcopy
  contents={'initiative':'alpha项目已有正式立项记录。','deployment':'alpha预发布部署已完成。',
   'withdrawal':'alpha先前的许可已撤回。','acceptance':'alpha的build-1第1轮验收已通过。'}
  pages=[await self.make_page(category) for category in contents];adapter=self.compact();host=self.host(pages,reviewer=adapter)
  decisions=[]
  async def reviewer(request):
   result=await adapter(request);decisions.append(dict(request=deepcopy(request),response=deepcopy(result)));return result
  host.reviewer=reviewer
  for page,content in zip(pages,contents.values(),strict=True):
   self.draft(content,page);result=await host.refresh(self.engine,page.page_id,request_context=self.request)
   self.assertEqual(result['status'],'verified');self.assertEqual(result['context'].strip(),content)
   self.assertEqual((await host.current(page.page_id))['status'],'verified')
  self.assertEqual(len(self.compact_inputs),8)
  self.assertTrue(all(''.join(q['segments'])==q['candidate']['text'] for q in self.compact_inputs))
  self.evidence.append(dict(stage='compact-semantic-four-categories',real_engine=True,official_candidate_hooks=4,
   current_reads=8,review_pass_count=2,reviewer_callback_calls=8,categories=list(contents),compact_inputs=self.compact_inputs,compact_outputs=self.compact_outputs,
   expanded_reviews=decisions,host_fixed_spans=True,existing_strict_validator=True,
   semantic_reviewer='scripted',real_model_calls=0,model_accuracy_established=False,formal_service_installed=False))

 async def test_unknown_or_contradicted_compact_rows_reject_real_write_and_create_no_proof(self):
  from hindsight_api.engine.memory_engine import MentalModelRefreshError
  page=await self.make_page();adapter=self.compact('unknown');host=self.host([page],reviewer=adapter)
  self.draft('alpha预发布部署已完成。',page)
  for mode in ('unknown','contradicted'):
   host.reviewer=self.compact(mode)
   with self.assertRaises(MentalModelRefreshError):await host.refresh(self.engine,page.page_id,request_context=self.request)
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)
  self.assertEqual((await host.current(page.page_id))['status'],'unavailable')
  model=await self.reader_engine.get_mental_model(self.bank,page.page_id,detail='full',request_context=self.request)
  self.assertEqual(model['content'].strip(),'seed pending')

 async def test_truncated_missing_tail_and_extra_model_fields_do_not_create_proof(self):
  from memory_guard.compact_reviewer import CompactSemanticReviewer
  page=await self.make_page();host=self.host([page])
  for mode in ('truncated','omitted','extra','wrong-category'):
   async def model(q):
    if mode=='truncated':return '{"segments":['
    result=dict(segments=[dict(verdict='supported',category='deployment',evidence=[0]) for _ in q['segments']])
    if mode=='omitted':result['segments'].pop()
    elif mode=='extra':result['segments'][0]['end']=999
    else:result['segments'][0]['category']='acceptance'
    return result
   host.reviewer=CompactSemanticReviewer(model,reviewer_version='fixture-reviewer-v1',rules_version='semantic-rules-v1')
   with self.subTest(mode=mode),self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'alpha预发布部署已完成。')
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)

 async def test_original_removed_inside_compact_model_await_is_refused_by_host_reread(self):
  from memory_guard.compact_reviewer import CompactSemanticReviewer
  page=await self.make_page();host=self.host([page])
  removed=False
  async def model(q):
   nonlocal removed
   if not removed:
    await self.engine.delete_document(page.specs[0].document_id,self.bank,request_context=self.request);removed=True
   return dict(segments=[dict(verdict='supported',category='deployment',evidence=[0]) for _ in q['segments']])
  host.reviewer=CompactSemanticReviewer(model,reviewer_version='fixture-reviewer-v1',rules_version='semantic-rules-v1')
  with self.assertRaises(PermissionError):await host.audit(page.page_id,page.name,'alpha预发布部署已完成。')
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT count(*) FROM semantic_page_proofs').fetchone()[0],0)

def load_tests(loader,tests,pattern):
 return unittest.TestSuite(CompactPages(name) for name in loader.getTestCaseNames(CompactPages) if name in vars(CompactPages))

if __name__=='__main__':
 import argparse,sys
 from pathlib import Path
 from .pg_fixture import run_isolated
 parser=argparse.ArgumentParser(add_help=False);parser.add_argument('--package',required=True,type=Path);parser.add_argument('--dsh-sdk-root',required=True,type=Path)
 options,remaining=parser.parse_known_args();CompactPages.package=options.package.resolve(strict=True);CompactPages.sdk_root=options.dsh_sdk_root.resolve(strict=True);sys.argv=[sys.argv[0],*remaining]
 run_isolated(CompactPages,__doc__)
