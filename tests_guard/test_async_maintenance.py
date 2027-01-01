import asyncio
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from memory_guard import Claim,Ledger,Scope
from memory_guard.pages import Pages
from memory_guard.async_maintenance import AsyncMaintenance,AsyncMaintenanceLoop

class AsyncTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.tmp=TemporaryDirectory(prefix='guard-async-');self.addCleanup(self.tmp.cleanup);self.now=0
  self.ledger=Ledger(Path(self.tmp.name),Scope('dsh','fixture'),create=True,clock=lambda:self.now)
  self.pages=Pages(self.ledger);self.claim=Claim('driver','version');self.pages.register('status',[self.claim])
  self.ledger.record(self.claim,event_id='seed',source='original',kind='world',value='6');self.allowed=True;self.calls=[]
 def worker(self,daily=100):return AsyncMaintenance(self.ledger,bank_id='fixed',daily_limit=daily,per_refresh=10,lease=2)
 def charge(self,m,n=3):m.record(call_id='call',bank='fixed',input_tokens=n-1,output_tokens=1)
 async def publish(self,d,cap,key,m):
  self.calls.append(key);await asyncio.sleep(0);self.charge(m);s=replace(d,refreshed=str(self.now));return s,s
 async def step(self,w=None,p=None):return await (w or self.worker()).step(p or self.publish,is_authorized=lambda:self.allowed)
 def correct(self):self.ledger.record(self.claim,event_id='fix',source='corrected',kind='user',action='correct',value='7',expected=self.ledger.revision)
 async def test_refresh_settles_usage_and_then_idle(self):
  w=self.worker();self.assertEqual(await self.step(w),'verified');self.assertEqual(await self.step(w),'idle');self.assertEqual(w.usage(),dict(charged=3,requests=1,uncertain=0))
 async def test_fixed_page_names_are_copied_and_unregistered_pages_stay_pending(self):
  self.pages.register('other',[self.claim])
  names={'status':'版本进度'}
  worker=AsyncMaintenance(self.ledger,bank_id='fixed',daily_limit=100,per_refresh=10,page_names=names)
  names['status']='caller changed';names['other']='unregistered'
  seen=[]
  async def publisher(d,c,k,m):
   seen.append((d.page,d.name));self.charge(m);snap=replace(d,refreshed='done');return snap,snap
  self.assertEqual(await self.step(worker,publisher),'verified')
  self.assertEqual(await self.step(worker,publisher),'idle')
  self.assertEqual(seen,[('status','版本进度')])
  self.assertEqual([j['page'] for j in self.pages.pending()],['other'])
 async def test_named_pages_loop_drains_ready_pages_without_another_wake(self):
  self.pages.register('other',[self.claim]);done=asyncio.Event();seen=[];results=[]
  worker=AsyncMaintenance(self.ledger,bank_id='fixed',daily_limit=100,per_refresh=10,
   page_names={'status':'版本进度','other':'组件配置'})
  async def publisher(d,c,k,m):
   seen.append((d.page,d.name));self.charge(m);snap=replace(d,refreshed='done');return snap,snap
  def observe(result):
   results.append(result)
   if result=='idle':done.set()
  owner=AsyncMaintenanceLoop(worker,publisher,is_authorized=lambda:self.allowed,interval_seconds=60,on_result=observe)
  owner.start()
  try:await asyncio.wait_for(done.wait(),5)
  finally:await owner.close()
  self.assertEqual(set(seen),{('status','版本进度'),('other','组件配置')})
  self.assertEqual(results,['verified','verified','idle'])
  self.assertEqual(worker.usage(),dict(charged=6,requests=2,uncertain=0))
 async def test_named_pages_keep_budget_pause_before_second_publication(self):
  self.pages.register('other',[self.claim]);results=[];done=asyncio.Event()
  worker=AsyncMaintenance(self.ledger,bank_id='fixed',daily_limit=12,per_refresh=10,
   page_names={'status':'版本进度','other':'组件配置'})
  def observe(result):
   results.append(result)
   if result=='deferred':done.set()
  owner=AsyncMaintenanceLoop(worker,self.publish,is_authorized=lambda:True,interval_seconds=60,on_result=observe)
  owner.start()
  try:await asyncio.wait_for(done.wait(),5)
  finally:await owner.close()
  self.assertEqual(results,['verified','deferred']);self.assertEqual(len(self.calls),1)
 def test_page_names_reject_malformed_registration(self):
  for names in ({},[],{'status':''},{'status':None},{'status':'x'*257},{'status':'bad\x00name'},{'':'valid'}):
   with self.subTest(names=names),self.assertRaises((ValueError,TypeError)):
    AsyncMaintenance(self.ledger,bank_id='fixed',daily_limit=100,per_refresh=10,page_names=names)
 async def test_correction_is_writable_during_await_and_late_old_write_is_rejected(self):
  entered,release=asyncio.Event(),asyncio.Event()
  async def slow(d,c,k,m):entered.set();await release.wait();self.charge(m);s=replace(d,refreshed='later');return s,s
  task=asyncio.create_task(self.step(p=slow));await entered.wait();self.correct();self.now=3
  self.assertTrue(self.pages.progress('fix')['old_disabled']);self.assertEqual(await self.step(),'busy')
  release.set();self.assertEqual(await task,'superseded');self.assertEqual(await self.step(),'verified')
 async def test_ordinary_updates_coalesce(self):
  for i in range(3):self.ledger.record(self.claim,event_id='e'+str(i),source='s'+str(i),kind='world',value='6',delay=5)
  self.assertEqual(len(self.pages.pending()),1);self.assertEqual(await self.step(),'idle');self.now=5
  self.assertEqual(await self.step(),'verified');self.assertEqual(len(self.calls),1)
 async def test_cancellation_unknown_usage_keeps_reservation_and_pauses(self):
  entered=asyncio.Event()
  async def stuck(*args):entered.set();await asyncio.Event().wait()
  t=asyncio.create_task(self.step(p=stuck));await entered.wait();t.cancel()
  with self.assertRaises(asyncio.CancelledError):await t
  self.assertEqual(self.worker().usage(),dict(charged=10,requests=1,uncertain=1));self.assertEqual(await self.step(),'paused')
 async def test_failed_attempt_known_usage_is_charged_and_budget_defers(self):
  async def fail(d,c,k,m):self.charge(m,4);raise ValueError('rejected')
  with self.assertRaises(ValueError):await self.step(p=fail)
  self.assertEqual(self.worker().usage(),dict(charged=4,requests=1,uncertain=0));self.assertEqual(await self.step(self.worker(13)),'deferred')
 async def test_overcap_retains_actual_usage_and_stays_unverified(self):
  async def excess(d,c,k,m):self.charge(m,11);s=replace(d,refreshed='done');return s,s
  with self.assertRaises(ValueError):await self.step(p=excess)
  self.assertEqual(self.worker().usage(),dict(charged=11,requests=1,uncertain=0));self.assertTrue(self.worker().paused());self.assertFalse(self.pages.progress('seed')['pages_verified'])
 async def test_revoke_during_await_does_not_verify(self):
  async def revoke(d,c,k,m):self.charge(m);self.allowed=False;s=replace(d,refreshed='done');return s,s
  self.assertEqual(await self.step(p=revoke),'unauthorized');self.assertFalse(self.pages.progress('seed')['pages_verified'])
 async def test_wrong_bank_usage_is_unknown(self):
  async def foreign(d,c,k,m):m.record(call_id='x',bank='foreign',input_tokens=1,output_tokens=1);s=replace(d,refreshed='done');return s,s
  with self.assertRaises(ValueError):await self.step(p=foreign)
  self.assertEqual(self.worker().usage(),dict(charged=10,requests=1,uncertain=1))
 async def test_expired_lease_never_verifies_even_when_job_unchanged(self):
  async def expire(d,c,k,m):self.now=2;self.charge(m);s=replace(d,refreshed='done');return s,s
  self.assertEqual(await self.step(p=expire),'expired');self.assertFalse(self.pages.progress('seed')['pages_verified'])
 async def test_sync_and_async_workers_share_the_same_exclusion_lock(self):
  from memory_guard.maintenance import Maintenance
  entered,release=asyncio.Event(),asyncio.Event()
  async def slow(d,c,k,m):entered.set();await release.wait();self.charge(m);s=replace(d,refreshed='done');return s,s
  task=asyncio.create_task(self.step(p=slow));await entered.wait();self.now=3
  sync=Maintenance(self.ledger,daily_limit=100,per_refresh=10)
  self.assertEqual(sync.step(prepare=lambda *_:self.fail('must not prepare'),commit=lambda *_:self.fail('must not commit')),'busy')
  release.set();self.assertEqual(await task,'expired')
 async def test_mismatched_independent_readback_cannot_verify(self):
  async def mismatch(d,c,k,m):self.charge(m);s=replace(d,refreshed='done');return s,replace(s,content='wrong')
  self.assertEqual(await self.step(p=mismatch),'readback_mismatch');self.assertFalse(self.pages.progress('seed')['pages_verified'])
 async def test_error_after_overcap_retains_over_budget_reason(self):
  async def failure(d,c,k,m):self.charge(m,11);raise RuntimeError('failed after usage')
  with self.assertRaises(RuntimeError):await self.step(p=failure)
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT ticket FROM worker WHERE slot=0').fetchone()[0],'over_budget')
 async def test_duplicate_identical_call_id_is_not_billed_twice(self):
  async def duplicate(d,c,k,m):self.charge(m);self.charge(m);s=replace(d,refreshed='done');return s,s
  self.assertEqual(await self.step(p=duplicate),'verified');self.assertEqual(self.worker().usage()['charged'],3)
 async def test_owned_loop_coalesces_wakes_and_next_correction_without_parallel_refresh(self):
  entered,release,finished=asyncio.Event(),asyncio.Event(),asyncio.Event();results=[];count=0
  async def slow(d,c,k,m):
   nonlocal count
   count+=1
   if count==1:entered.set();await release.wait()
   self.charge(m);snap=replace(d,refreshed='loop');return snap,snap
  def result(value):
   results.append(value)
   if value=='verified':finished.set()
  loop=AsyncMaintenanceLoop(self.worker(),slow,is_authorized=lambda:self.allowed,interval_seconds=60,on_result=result)
  loop.start();await entered.wait()
  for _ in range(100):loop.notify()
  self.correct();release.set();await asyncio.wait_for(finished.wait(),5);await loop.close()
  self.assertEqual(count,2);self.assertEqual(results[:2],['superseded','verified']);self.assertTrue(loop.task.done())
 async def test_owned_loop_close_cancels_and_joins_only_owned_task(self):
  entered=asyncio.Event()
  async def stuck(*args):entered.set();await asyncio.Event().wait()
  loop=AsyncMaintenanceLoop(self.worker(),stuck,is_authorized=lambda:True)
  loop.start();await entered.wait();await loop.close();await loop.close()
  self.assertTrue(loop.task.done());self.assertTrue(self.worker().paused())
 async def test_late_inherited_model_receipt_reopens_usage_and_quarantines_verified_page(self):
  release=asyncio.Event();tasks=[]
  async def publisher(d,c,k,m):
   self.charge(m)
   async def late():
    await release.wait();m.record(call_id='late',bank='fixed',input_tokens=2,output_tokens=1)
   tasks.append(asyncio.create_task(late()));snap=replace(d,refreshed='done');return snap,snap
  self.assertEqual(await self.step(p=publisher),'verified');self.assertTrue(self.pages.progress('seed')['pages_verified'])
  release.set();await tasks[0];await asyncio.sleep(0)
  self.assertEqual(self.worker().usage(),dict(charged=10,requests=1,uncertain=1));self.assertTrue(self.worker().paused())
  self.assertFalse(self.pages.progress('seed')['pages_verified']);self.assertEqual(await self.step(),'paused')
 async def test_foreign_publication_is_not_hidden_by_unknown_usage(self):
  from memory_guard.maintenance import CrossProjectPublication
  async def foreign(d,c,k,m):s=replace(d,project='foreign',refreshed='done');return s,s
  with self.assertRaises(CrossProjectPublication):await self.step(p=foreign)
  with self.ledger.connect() as db:self.assertEqual(db.execute('SELECT ticket FROM worker WHERE slot=0').fetchone()[0],'wrong_scope')
  self.assertEqual(self.worker().usage(),dict(charged=10,requests=1,uncertain=1))
 async def test_every_concurrent_close_joins_the_same_owned_cleanup(self):
  entered,cleaning,release=asyncio.Event(),asyncio.Event(),asyncio.Event()
  async def held(*args):
   entered.set()
   try:await asyncio.Event().wait()
   finally:cleaning.set();await release.wait()
  owner=AsyncMaintenanceLoop(self.worker(),held,is_authorized=lambda:True);owner.start();await entered.wait()
  first=asyncio.create_task(owner.close());await cleaning.wait()
  second=asyncio.create_task(owner.close());await asyncio.sleep(0)
  self.assertFalse(second.done());self.assertFalse(first.done());self.assertFalse(owner.task.done())
  release.set();await asyncio.wait_for(asyncio.gather(first,second),5);self.assertTrue(owner.task.done())
 async def test_fixed_bank_cannot_reopen_as_another(self):
  self.worker()
  with self.assertRaises(ValueError):AsyncMaintenance(self.ledger,bank_id='foreign',daily_limit=100,per_refresh=10)

if __name__=='__main__':unittest.main(verbosity=2)
