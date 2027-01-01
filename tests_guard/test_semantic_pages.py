"""Protocol bounds only. These do not measure reviewer semantic accuracy."""
from copy import deepcopy
import unittest
from memory_guard.semantic_pages import SemanticPageHost

class SemanticProtocol(unittest.TestCase):
 def setUp(self):
  self.host=SemanticPageHost.__new__(SemanticPageHost);self.host.reviewer_version='review-v1';self.host.rules_version='rules-v1'
  self.request=dict(input_binding='binding',text='部署核验\nalpha已部署。',evidence=[dict(source='original',version='r1',category='deployment',text='alpha部署原始回执')])
  original=self.request['evidence'][0]
  self.review=dict(format='semantic-page-decision-v1',input_binding='binding',reviewer_version='review-v1',rules_version='rules-v1',complete_coverage=True,
   segments=[dict(start=0,end=len(self.request['text']),text=self.request['text'],category='deployment',verdict='supported',
    evidence=[dict(source='original',version='r1',start=0,end=len(original['text']),quote=original['text'])])])
 def test_strict_positive_has_deterministic_decision_digest(self):
  self.assertEqual(self.host.validate_review(self.request,self.review),self.host.validate_review(self.request,deepcopy(self.review)))
 def test_missing_full_title_body_coverage_or_forged_span_never_accepted(self):
  mutations=[lambda r:r.update(complete_coverage=False),lambda r:r.update(complete_coverage=1),
   lambda r:r.update(input_binding='wrong'),lambda r:r.update(reviewer_version='other'),lambda r:r.update(rules_version='other'),
   lambda r:r['segments'][0].update(start=1),lambda r:r['segments'][0].update(start=False),
   lambda r:r['segments'][0].update(end=len(self.request['text'])-1),lambda r:r['segments'][0].update(text='short'),
   lambda r:r['segments'][0].update(category='acceptance'),lambda r:r['segments'][0].update(verdict='unknown'),
   lambda r:r['segments'][0].update(verdict='contradicted'),lambda r:r['segments'][0].update(evidence=[]),
   lambda r:r['segments'][0]['evidence'][0].update(source='unregistered'),lambda r:r['segments'][0]['evidence'][0].update(version='r0'),
   lambda r:r['segments'][0]['evidence'][0].update(quote='invented'),lambda r:r['segments'][0]['evidence'][0].update(start=True),
   lambda r:r.update(approved=True)]
  for mutate in mutations:
   r=deepcopy(self.review);mutate(r)
   with self.subTest(review=r),self.assertRaises(PermissionError):self.host.validate_review(self.request,r)
 def test_overlapping_or_gapped_segments_rejected(self):
  for start in (0,2):
   r=deepcopy(self.review);r['segments'][0].update(end=1,text=self.request['text'][:1]);other=deepcopy(r['segments'][0]);other.update(start=start,end=len(self.request['text']),text=self.request['text'][start:]);r['segments'].append(other)
   with self.assertRaises(PermissionError):self.host.validate_review(self.request,r)
 def test_contiguous_segments_can_share_a_verified_original(self):
  r=deepcopy(self.review);a=deepcopy(r['segments'][0]);b=deepcopy(a)
  a.update(end=5,text=self.request['text'][:5]);b.update(start=5,text=self.request['text'][5:]);r['segments']=[a,b]
  self.assertEqual(len(self.host.validate_review(self.request,r)),64)

class SemanticRegistration(unittest.TestCase):
 def spec(self,branch='release',kind='runtime',attribute='deployment'):
  from memory_guard import Scope,Claim
  from memory_guard.hindsight import SourceSpec
  return SourceSpec(Scope('dsh','fixture'),'bank',Claim('alpha',attribute,environment='staging',branch=branch,build='build-1',attempt='1'),
   '已部署','document','r1','00000000-0000-4000-8000-000000000001',kind=kind)
 def test_page_branch_is_independent_of_reader_supplied_label(self):
  from memory_guard.semantic_pages import SemanticPage
  spec=self.spec()
  self.assertEqual(SemanticPage('page','部署核验',(spec,),branch='release').branch,'release')
  for branch in ('','main'):
   with self.subTest(branch=branch),self.assertRaises(ValueError):SemanticPage('page','部署核验',(spec,),branch=branch)
 def test_public_sources_can_be_explicitly_registered_in_one_branch_without_cross_branch_sources(self):
  from memory_guard.semantic_pages import SemanticPage
  spec=self.spec(branch='')
  self.assertEqual(SemanticPage('page','部署核验',(spec,),branch='main').specs,(spec,))
 def test_general_claims_do_not_acquire_special_semantic_source_permissions(self):
  from memory_guard import Scope,Claim
  from memory_guard.hindsight import SourceSpec
  from memory_guard.semantic_pages import SemanticPage
  spec=SourceSpec(Scope('dsh','fixture'),'bank',Claim('alpha','version'),'7','document','r1','00000000-0000-4000-8000-000000000001')
  with self.assertRaises(ValueError):SemanticPage('page','版本核验',(spec,))

class SemanticObjectBinding(unittest.TestCase):
 def test_same_scope_replacements_before_or_inside_authorization_are_rejected(self):
  from types import SimpleNamespace
  scope=object();engine=object();request=object()
  for field in ('ledger','sources','pages_ledger'):
   for during_authorization in (False,True):
    with self.subTest(field=field,during_authorization=during_authorization):
     ledger=SimpleNamespace(scope=scope)
     sources=SimpleNamespace(scope=scope,bank='bank',engine=engine,request=request)
     host=SemanticPageHost.__new__(SemanticPageHost)
     host.ledger=host._ledger=ledger;host.sources=host._sources=sources;host.pages=SimpleNamespace(ledger=ledger)
     host._scope=scope;host._bank='bank';host._engine=engine;host._request_context=request;host.closed=False
     def replace():
      if field=='ledger':host.ledger=SimpleNamespace(scope=scope)
      elif field=='sources':host.sources=SimpleNamespace(scope=scope,bank='bank',engine=engine,request=request)
      else:host.pages.ledger=SimpleNamespace(scope=scope)
      return True
     host.authorize=replace if during_authorization else lambda:True
     if not during_authorization:replace()
     with self.assertRaises(PermissionError):host.check()

if __name__=='__main__':unittest.main(verbosity=2)
