"""Synthetic protocol fixtures, without engine, reviewer or provider calls."""
from copy import deepcopy
from tempfile import TemporaryDirectory
from types import MappingProxyType
import unittest
from unittest.mock import AsyncMock

from memory_guard import Ledger,Scope,Claim
from memory_guard.hindsight import HindsightSources,SourceSpec
from memory_guard.pages import Pages
from memory_guard.semantic_pages import SemanticPage,SemanticPageHost
from memory_guard.semantic_correction import SemanticCorrectionReader

class SemanticCorrectionProtocol(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.root=self.enterContext(TemporaryDirectory());self.scope=Scope('codex','fixture')
  self.ledger=Ledger(self.root,self.scope,create=True);self.sources=HindsightSources(object(),object(),self.scope,'fixture-bank')
  self.claim=Claim('alpha','deployment',environment='staging',build='fixture-build')
  self.ledger.record(self.claim,event_id='old',source='old',kind='runtime',value='之前部署')
  self.ledger.record(self.claim,event_id='new',source='hs-current',kind='runtime',value='部署已完成',action='correct',expected=self.ledger.revision)
  spec=SourceSpec(self.scope,'fixture-bank',self.claim,'部署已完成','fixture-doc','r2','00000000-0000-4000-8000-000000000001',kind='runtime')
  self.page=SemanticPage('fixture-page','部署进度',(spec,));Pages(self.ledger).register(self.page.page_id,[self.claim])
  self.host=SemanticPageHost.__new__(SemanticPageHost);self.host.ledger=self.ledger;self.host.sources=self.sources
  self.host.registrations=MappingProxyType({self.page.page_id:self.page})
  self.host._ledger=self.ledger;self.host._sources=self.sources;self.host.pages=Pages(self.ledger)
  self.host.closed=False;self.host._quarantined=set();self.host._scope=self.scope;self.host._bank=self.sources.bank
  self.host._engine=self.sources.engine;self.host._request_context=self.sources.request;self.host.authorize=lambda:True
  self.host.reviewer_version='fixture-review';self.host.rules_version='fixture-rules'
  with self.ledger.connect(write=True) as db:
   db.execute('CREATE TABLE semantic_page_proofs(page,binding,decision)')
   db.execute('CREATE TABLE semantic_page_reads(page,binding,snapshot)')
   db.execute('CREATE TABLE semantic_page_maintenance(page,revision,ticket,status,binding,state,day)')
   db.execute('INSERT INTO semantic_page_proofs VALUES(?,?,?)',(self.page.page_id,'a'*64,'d'*64))
   db.execute('INSERT INTO semantic_page_reads VALUES(?,?,?)',(self.page.page_id,'a'*64,'c'*64))
  self.current=dict(status='verified',branch='',revision=self.ledger.revision,semantic_binding='a'*64,candidate_digest='b'*64,snapshot_digest='c'*64,
   reviewer_version='fixture-review',rules_version='fixture-rules')
  self.host.current=AsyncMock(side_effect=lambda *a,**k:deepcopy(self.current))
 def channel(self):return SemanticCorrectionReader(self.ledger,self.sources,(self.host,))
 async def test_fresh_semantic_count_preserves_canonical_count_and_redacts_private_inventory(self):
  value=await self.channel().read('new');progress=value['progress']
  self.assertEqual((progress['verified_pages'],progress['canonical_verified_pages'],progress['semantic_verified_pages'],progress['current_verified_pages']),(0,0,1,1))
  self.assertEqual(progress['reasons'],[]);self.assertEqual(self.host.current.await_count,2)
  for token in ('fixture-page','hs-current','alpha'):
   self.assertNotIn(token,str(progress))
 async def test_unknown_current_leaves_per_page_external_and_pending_reasons(self):
  self.current=dict(status='unavailable',context='')
  progress=(await self.channel().read('new'))['progress']
  self.assertEqual(progress['current_verified_pages'],0)
  self.assertEqual(progress['reasons'],['live_readback_required','readback_pending','semantic_readback_pending'])
 async def test_unregistered_page_does_not_acquire_another_pages_verified_result(self):
  Pages(self.ledger).register('another-page',[self.claim])
  progress=(await self.channel().read('new'))['progress']
  self.assertEqual((progress['semantic_verified_pages'],progress['affected_pages']),(1,2))
  self.assertIn('live_readback_required',progress['reasons'])
 async def test_second_current_change_and_same_revision_are_detected(self):
  self.host.current.side_effect=[deepcopy(self.current),dict(self.current,candidate_digest='d'*64)]
  with self.assertRaises(RuntimeError):await self.channel().read('new')
 async def test_unknown_or_wrong_event_does_not_read_a_semantic_page(self):
  self.assertIsNone(await self.channel().read('missing'));self.assertIsNone(await self.channel().read('old'))
  self.host.current.assert_not_awaited()
 def test_duplicate_wrong_branch_and_same_scope_sources_replacement_are_rejected(self):
  with self.assertRaises(ValueError):SemanticCorrectionReader(self.ledger,self.sources,(self.host,self.host))
  with self.assertRaises(ValueError):SemanticCorrectionReader(self.ledger,self.sources,(self.host,),branch='foreign')
  sources=HindsightSources(self.sources.engine,self.sources.request,self.scope,'fixture-bank')
  with self.assertRaises(ValueError):SemanticCorrectionReader(self.ledger,sources,(self.host,))
 async def test_registration_mapping_replacement_does_not_rebind_existing_reader(self):
  channel=self.channel();self.host.registrations=MappingProxyType(dict(self.host.registrations))
  with self.assertRaises(PermissionError):await channel.read('new')
 async def test_current_proof_digest_changes_binding_even_when_every_public_count_is_identical(self):
  before=await self.channel().read('new');self.current['snapshot_digest']='e'*64
  after=await self.channel().read('new')
  self.assertEqual(before['progress'],after['progress']);self.assertEqual(before['revision'],after['revision'])
  self.assertNotEqual(before['binding'],after['binding'])
 async def test_final_authorization_callback_cannot_replace_objects_close_host_or_change_registration(self):
  for change in ('engine','request','close','registrations','quarantine'):
   with self.subTest(change=change):
    channel=self.channel();result=await channel.read('new')
    engine,request,pages=self.sources.engine,self.sources.request,self.host.registrations
    def mutate():
     if change=='engine':self.sources.engine=object()
     elif change=='request':self.sources.request=object()
     elif change=='close':self.host.closed=True
     elif change=='registrations':self.host.registrations=MappingProxyType(dict(pages))
     else:self.host._quarantined.add(self.page.page_id)
     return True
    self.host.authorize=mutate
    try:
     with self.assertRaises((RuntimeError,PermissionError)):channel.confirm(result)
    finally:
     self.sources.engine,self.sources.request=engine,request;self.host.registrations=pages
     self.host.closed=False;self.host._quarantined.clear();self.host.authorize=lambda:True

if __name__=='__main__':unittest.main(verbosity=2)
