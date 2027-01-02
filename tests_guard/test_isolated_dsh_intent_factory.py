"""Isolated intent factory with existing stores and disclosed scripted decisions."""
import ast,asyncio,json,sys,unittest
from dataclasses import asdict,replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from memory_guard.isolated_dsh_intent_factory import create_worker
from memory_guard.dsh_worker import WorkerBindings
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import turn_key
from tests_guard.test_dsh_storage import DshStorageTests,Writer

class IntentFactory(DshStorageTests):
 def setUp(self):
  super().setUp()
  self.work=self.home/'factory';self.work.mkdir();self.gateway=self.home/'gateway';self.gateway.mkdir()
  self.engine=SimpleNamespace(closed=False)
  async def close():self.engine.closed=True
  self.engine.close=close;self.calls=[]
  async def model(q):
   self.calls.append(q)
   if self.hook:await self.hook(q)
   original=q['original']
   if '?'in original or '？'in original:return dict(intent='question',currentness='current',value_quote=None)
   import re
   value=re.search(r'(?:为|是)([0-9]+)',original)
   return dict(intent='correction'if'记错'in original else'assertion',currentness='current',value_quote=value.group(1))
  self.hook=None
  self.holder=SimpleNamespace(engine=self.engine,model=model,reviewer=None)
  self.builder=self.home/'engine_factory.py';self.builder.write_text('async def create_engine(options):\n import intent_factory_holder\n return intent_factory_holder.engine\n')
  self.reviewfile=self.home/'intent_factory.py';self.reviewfile.write_text("async def create_reviewer(ledger,claim,options,*,reviewer_version,rules_version,is_authorized):\n import intent_factory_holder as h\n from memory_guard.correction_intent import CorrectionIntentReviewer\n h.reviewer=CorrectionIntentReviewer(ledger,claim,h.model,reviewer_version=reviewer_version,rules_version=rules_version,is_authorized=is_authorized)\n return h.reviewer\n")
  self.binding=dict(client='dsh',project=self.scope.project,bank='selected',scope_identity='scope52')
  self.permissions=SimpleNamespace(active=True,admission_current=lambda a:self.authorized,read_current=lambda:self.allowed)
  self.runtime=SimpleNamespace(binding=self.binding,permissions=self.permissions,options=dict(root=str(self.work),gateway_home=str(self.gateway),
   engine_factory=str(self.builder),engine_options={'secret':'UNIT_SECRET'},intent_factory=str(self.reviewfile),intent_options={'credential':'UNIT_SECRET'},
   claim=dict(subject='driver',attribute='version'),reviewer_version='intent-factory-test1',rules_version='intent-factory-rules1',branch=''))
  self.mock=patch.dict(sys.modules,{'memory_guard_worker':SimpleNamespace(WorkerBindings=WorkerBindings),'intent_factory_holder':self.holder});self.mock.start();self.addCleanup(self.mock.stop)
  self.turn=replace(self.turn,text='driver当前版本是6。');self.prepare['source']=asdict(self.turn)
 async def compose(self):
  b=await create_worker(self.runtime);self.addAsyncCleanup(b.close);self.storage=b.storage;self.ledger=b.storage.ledger;self.storage.writer=Writer(self.ledger);return b
 def readerscope(self):return dict(client='dsh',project=self.scope.project,home=str(self.gateway),branch='',zone='')
 async def readpair(self,b):
  reads=b.create_reads(1);v=await reads.request(self.readerscope(),'context','driver 当前版本号是多少？',recheck=lambda:self.allowed)
  await reads.request(self.readerscope(),'revision','',recheck=lambda:self.allowed);return v
 def test_import_performs_no_top_level_io(self):
  t=ast.parse((Path(__file__).parents[1]/'memory_guard/isolated_dsh_intent_factory.py').read_text());self.assertTrue(all(isinstance(n,(ast.Expr,ast.AsyncFunctionDef))for n in t.body))
 async def test_empty_factory_has_no_seed_or_model_call(self):
  b=await self.compose();self.assertEqual(self.ledger.revision,0);self.assertEqual(self.calls,[]);self.assertNotIn('"值"',(await self.readpair(b))['context'])
 async def test_consumed_fact_and_correction_need_no_value_action_manifest(self):
  b=await self.compose();one=await self.dispatch('qualify',await self.observation());self.assertTrue(one['qualified']);self.assertEqual(self.ledger.resolve(self.holder.reviewer.claim)['value'],'6')
  self.turn=replace(self.turn,turn_id=json.dumps(['session52','message53'],separators=(',',':')),text='之前driver版本记错了，正确是7。');self.admission=dict(self.admission,message_id='message53',request_id='request53');self.prepare=dict(self.prepare,source=asdict(self.turn),admission=self.admission)
  # Existing pending returns both descriptors, select this message explicitly.
  await self.dispatch('prepare',self.prepare);items=(await self.dispatch('pending'))['items'];item=next(x for x in items if x['admission']['message_id']=='message53')
  payload=dict(item,state='consumed',text=self.turn.text,durable=True,session_id='session52',publicRead=True,observed_sequence=4,eventCount=5,inheritedEventCount=0)
  two=await self.dispatch('qualify',payload);self.assertTrue(two['qualified']);self.assertIn('"值":"7"',(await self.readpair(b))['context']);self.assertEqual(self.ledger.revision,2)
 async def test_exact_options_reject_per_turn_value_action_and_seed_before_engine(self):
  for k in ['value','action','expected','seed','mappings']:
   self.runtime.options[k]='untrusted'
   with self.assertRaises(ValueError):await create_worker(self.runtime)
   self.runtime.options.pop(k)
  self.assertFalse((self.work/'intent-factory-binding.json').exists());self.assertFalse(self.engine.closed)
 async def test_required_claim_scope_and_branch_rejected_before_local_files(self):
  for changes in [dict(claim={'subject':'driver','attribute':'deployment'}),dict(branch='other')]:
   previous=dict(self.runtime.options);self.runtime.options.update(changes)
   with self.assertRaises(ValueError):await create_worker(self.runtime)
   self.runtime.options=previous
  self.assertFalse((self.work/'intent-factory-binding.json').exists())
 async def test_unconsumed_or_foreign_owner_never_calls_model(self):
  await self.compose();r=await self.dispatch('qualify',{});self.assertFalse(r.get('qualified',False));self.authorized=False;r=await self.dispatch('prepare',self.prepare);self.assertEqual(r['status'],'blocked');self.assertEqual(self.calls,[])
 async def test_startup_files_changed_after_context_prevent_revision_delivery(self):
  b=await self.compose();reads=b.create_reads(1);await reads.request(self.readerscope(),'context','driver 当前版本号是多少？',recheck=lambda:True);self.reviewfile.write_text(self.reviewfile.read_text()+'\n')
  with self.assertRaises((PermissionError,ValueError)):await reads.request(self.readerscope(),'revision','',recheck=lambda:True)
 async def test_revoked_parent_rejects_new_read_and_qualification(self):
  b=await self.compose();payload=await self.observation();self.permissions.active=False
  r=await self.dispatch('qualify',payload);self.assertFalse(r.get('qualified',False));self.assertEqual(self.ledger.revision,0)
  with self.assertRaises((PermissionError,ValueError)):await self.readpair(b)
 async def test_privacy_block_after_qualification_does_not_fall_back_to_old_value(self):
  b=await self.compose();await self.dispatch('qualify',await self.observation());self.assertIn('"值":"6"',(await self.readpair(b))['context'])
  with PrivacyStore(self.storage.policy,'dsh')as p:p.block(turn_key(self.scope.project,self.turn.turn_id))
  self.assertNotIn('"值"',(await self.readpair(b))['context'])
 async def test_permission_loss_during_model_wait_prevents_event(self):
  await self.compose()
  async def revoke(q):self.permissions.active=False
  self.hook=revoke;r=await self.dispatch('qualify',await self.observation());self.assertFalse(r.get('qualified',False));self.assertEqual(self.ledger.revision,0)
 async def test_restart_same_binding_keeps_event_and_restores_no_permission(self):
  b=await self.compose();await self.dispatch('qualify',await self.observation());await b.close();b=await self.compose();self.assertEqual(self.ledger.revision,1);self.assertIn('"值":"6"',(await self.readpair(b))['context']);self.permissions.active=False
  with self.assertRaises(ValueError):await create_worker(self.runtime)
 async def test_restart_claim_options_versions_or_factory_changed_refused(self):
  b=await self.compose();await b.close()
  for field,value in [('claim',dict(subject='other',attribute='version')),('reviewer_version','changed'),('intent_options',{'other':1})]:
   prior=self.runtime.options[field];self.runtime.options[field]=value
   with self.assertRaisesRegex(ValueError,'restart intent binding'):await create_worker(self.runtime)
   self.runtime.options[field]=prior
 async def test_wrong_reviewer_binding_closes_engine(self):
  self.reviewfile.write_text('async def create_reviewer(*a,**k):\n return object()\n')
  with self.assertRaises(ValueError):await create_worker(self.runtime)
  self.assertTrue(self.engine.closed)
 async def test_close_is_idempotent_revokes_reads_and_redacts_options(self):
  b=await self.compose();await b.close();await b.close();self.assertTrue(self.engine.closed);self.assertTrue(self.holder.reviewer.closed)
  for n in ['intent-factory-binding.json','intent-factory-close.json']:
   s=(self.work/n).read_text();self.assertNotIn('UNIT_SECRET',s);self.assertNotIn('credential',s)
  with self.assertRaises((PermissionError,ValueError)):await self.readpair(b)

 async def test_startup_never_requires_current_read_operation(self):
  self.permissions.read_current=lambda:False
  b=await self.compose();r=await self.dispatch('qualify',await self.observation());self.assertTrue(r['qualified'])
  with self.assertRaises((PermissionError,ValueError)):await self.readpair(b)
 async def test_restart_gateway_home_is_pinned(self):
  b=await self.compose();await b.close();other=self.home/'new-gateway';other.mkdir();self.runtime.options['gateway_home']=str(other)
  with self.assertRaisesRegex(ValueError,'restart intent binding'):await create_worker(self.runtime)
 async def test_reviewer_method_replacement_before_revision_refuses_delivery(self):
  b=await self.compose();reads=b.create_reads(1);await reads.request(self.readerscope(),'context','driver 当前版本号是多少？',recheck=lambda:True)
  self.holder.reviewer.check_current=lambda:True
  with self.assertRaises((PermissionError,ValueError)):await reads.request(self.readerscope(),'revision','',recheck=lambda:True)
 async def test_closed_reviewer_still_allows_original_prepare_but_not_qualification(self):
  await self.compose();self.holder.reviewer.close();r=await self.dispatch('prepare',self.prepare);self.assertIn(r['status'],('prepared','duplicate'))
  r=await self.dispatch('qualify',await self.observation());self.assertFalse(r.get('qualified',False));self.assertEqual(self.ledger.revision,0)

def load_tests(loader,tests,pattern):return unittest.TestSuite(IntentFactory(n)for n in vars(IntentFactory)if n.startswith('test_'))
if __name__=='__main__':unittest.main(verbosity=2)
