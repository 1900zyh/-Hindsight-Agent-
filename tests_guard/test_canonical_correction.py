"""Protocol tests use synthetic external receipts and real local page state."""
from copy import deepcopy
from dataclasses import replace
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from memory_guard import Claim,Ledger,Scope
from memory_guard.canonical_correction import CanonicalCorrectionReader
from memory_guard.hindsight import HindsightSources,SourceSpec
from memory_guard.pages import Pages
from memory_guard.service_integration import ServicePage


class CanonicalCorrectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home=self.enterContext(TemporaryDirectory(prefix='guard-canonical-current-'))
        self.scope=Scope('dsh','canonical-fixture')
        self.ledger=Ledger(self.home,self.scope,create=True)
        self.claim=Claim('driver','version')
        self.spec=SourceSpec(self.scope,'fixture-bank',self.claim,'7','original','r2','00000000-0000-4000-8000-000000000001')
        self.ledger.record(self.claim,event_id='old',source='old-source',kind='world',value='6')
        self.ledger.record(self.claim,event_id='new',source=self.spec.source,kind='world',value='7',action='correct',expected=self.ledger.revision)
        self.pages=Pages(self.ledger);self.page=ServicePage('fixture-page','版本进度',(self.spec,))
        self.pages.register(self.page.page_id,[self.claim])
        self.draft=replace(self.pages.draft(self.page.page_id,self.page.name),refreshed='2027-01-02T00:00:01Z')
        self.assertEqual(self.pages.verify(self.draft,self.draft),'verified')
        self.model=dict(bank_id='fixture-bank',id=self.page.page_id,name=self.page.name,content=self.draft.content,
            last_refreshed_at=self.draft.refreshed,is_stale=False,last_refresh_failed_at=None,
            reflect_response={'based_on':{'world':[{'id':self.spec.fact_id}]}})
        self.engine=SimpleNamespace(get_mental_model=AsyncMock(side_effect=lambda *a,**k:deepcopy(self.model)),
            get_document=AsyncMock(),get_memory_unit=AsyncMock(),list_memory_units=AsyncMock())
        self.sources=HindsightSources(self.engine,object(),self.scope,'fixture-bank')
        async def receipt(written,specs,*,recheck):
            self.assertIs(recheck(),True)
            self.assertEqual(specs,(self.spec,))
            value=replace(written,references=(self.spec.source,))
            return value,value,(self.spec.source,)
        self.sources.publication_receipt=AsyncMock(side_effect=receipt)

    def channel(self):return CanonicalCorrectionReader(self.ledger,self.sources,(self.page,))

    def local_rows(self):
        with self.ledger.connect()as db:
            return {name:[tuple(row)for row in db.execute('SELECT * FROM '+name)]for name in('pages','jobs','usage','worker','events')}

    async def test_current_external_receipt_counts_only_after_two_fresh_observations_without_writes(self):
        before=self.local_rows();value=await self.channel().read('new');progress=value['progress']
        self.assertEqual((progress['verified_pages'],progress['canonical_current_verified_pages'],progress['current_verified_pages']),(0,1,1))
        self.assertEqual(progress['reasons'],[])
        self.assertEqual(self.sources.publication_receipt.await_count,2)
        self.assertEqual(self.local_rows(),before)
        for private in('driver','fixture-page',self.spec.source,self.spec.fact_id):self.assertNotIn(private,str(progress))

    async def test_unknown_or_superseded_correction_never_reads_external_page(self):
        channel=self.channel()
        self.assertIsNone(await channel.read('missing'));self.assertIsNone(await channel.read('old'))
        self.engine.get_mental_model.assert_not_awaited()

    async def test_failed_source_receipt_leaves_current_count_zero_and_local_receipt_unchanged(self):
        self.sources.publication_receipt.side_effect=ValueError('source_changed')
        before=self.local_rows();progress=(await self.channel().read('new'))['progress']
        self.assertEqual(progress['current_verified_pages'],0);self.assertIn('live_readback_required',progress['reasons'])
        self.assertEqual(self.local_rows(),before)

    async def test_remote_content_change_cannot_use_old_verified_local_digest(self):
        self.model['content']='driver / version = 6'
        progress=(await self.channel().read('new'))['progress']
        self.assertEqual(progress['current_verified_pages'],0)

    async def test_remote_name_stale_missing_or_wrong_bank_cannot_count_current(self):
        for field,value in(('name','别的页面'),('is_stale',True),('bank_id','foreign')):
            with self.subTest(field=field):
                prior=self.model[field];self.model[field]=value
                try:self.assertEqual((await self.channel().read('new'))['progress']['current_verified_pages'],0)
                finally:self.model[field]=prior
        self.engine.get_mental_model.side_effect=lambda *a,**k:None
        self.assertEqual((await self.channel().read('new'))['progress']['current_verified_pages'],0)

    async def test_unsettled_usage_or_pause_prevents_external_calls_and_current_count(self):
        for paused in(False,True,'active'):
            with self.subTest(paused=paused):
                with self.ledger.connect(write=True)as db:
                    if paused=='active':db.execute("INSERT INTO worker VALUES(1,'pending',0)")
                    elif paused:db.execute("INSERT INTO worker VALUES(0,'unknown_usage',0)")
                    else:db.execute("INSERT INTO usage VALUES(0,'uncertain',10,0)")
                progress=(await self.channel().read('new'))['progress']
                self.assertEqual(progress['current_verified_pages'],0)
                with self.ledger.connect(write=True)as db:db.execute('DELETE FROM usage');db.execute('DELETE FROM worker')
        self.engine.get_mental_model.assert_not_awaited()

    async def test_unregistered_affected_page_remains_pending(self):
        self.pages.register('unregistered-page',[self.claim])
        progress=(await self.channel().read('new'))['progress']
        self.assertEqual((progress['affected_pages'],progress['current_verified_pages']),(2,1))
        self.assertIn('live_readback_required',progress['reasons'])

    async def test_second_external_observation_change_refuses_aggregate(self):
        count=0
        async def read(*a,**k):
            nonlocal count
            count+=1
            return dict(self.model,content='driver / version = 6')if count==2 else deepcopy(self.model)
        self.engine.get_mental_model.side_effect=read
        with self.assertRaises(RuntimeError):await self.channel().read('new')

    async def test_same_object_registration_mutation_and_callback_replacement_refuse(self):
        channel=self.channel();object.__setattr__(self.spec,'value','8')
        with self.assertRaises(PermissionError):await channel.read('new')
        object.__setattr__(self.spec,'value','7')
        channel=self.channel();self.sources.engine.get_mental_model=AsyncMock(return_value=self.model)
        with self.assertRaises(PermissionError):await channel.read('new')

    async def test_replacing_check_does_not_bypass_current_object_pin(self):
        channel=self.channel();channel.check=lambda:True;self.sources.bank='foreign'
        with self.assertRaises(PermissionError):await channel.read('new')

    async def test_local_usage_change_after_read_refuses_confirmation(self):
        channel=self.channel();value=await channel.read('new')
        with self.ledger.connect(write=True)as db:db.execute("INSERT INTO usage VALUES(0,'late',1,1)")
        with self.assertRaises(RuntimeError):channel.confirm(value)

    async def test_current_source_removed_during_read_never_restores_previous_value(self):
        original=self.sources.publication_receipt.side_effect
        async def changed(*args,**kwargs):
            value=await original(*args,**kwargs)
            self.ledger.record(self.claim,event_id='remove',source=self.spec.source,kind='user',action='remove_source')
            return value
        self.sources.publication_receipt.side_effect=changed
        with self.assertRaises(RuntimeError):await self.channel().read('new')
        self.assertNotEqual(self.ledger.resolve(self.claim).get('value'),'6')

    def test_fixed_registration_rejects_wrong_bank_duplicate_and_wrong_branch(self):
        with self.assertRaises(ValueError):CanonicalCorrectionReader(self.ledger,self.sources,(self.page,self.page))
        other=replace(self.spec,bank_id='foreign')
        with self.assertRaises(ValueError):CanonicalCorrectionReader(self.ledger,self.sources,(ServicePage('other','其他',(other,)),))

if __name__=='__main__':unittest.main(verbosity=2)
