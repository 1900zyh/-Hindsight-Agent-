"""Fixed progress lookup inside the existing read guard, no model or engine."""
import asyncio,json,sqlite3,unittest
from contextlib import closing
from tests_guard import test_isolated_dsh_factory as helpers
from memory_guard import Claim
from memory_guard.pages import Pages
from memory_guard.dsh_reads import DshHostReads


class ProgressEntry(unittest.IsolatedAsyncioTestCase):
    write_manifest=helpers.FactoryTests.write_manifest
    scope=helpers.FactoryTests.scope
    compose=helpers.FactoryTests.compose
    async def asyncSetUp(self):
        await helpers.FactoryTests.asyncSetUp(self)
        self.runtime.options['progress_binding']=dict(event_id='fixed-correction',query='查看本次更正进度',branch='')
    async def seed(self,pages=True):
        b=await self.compose();ledger=b.storage.ledger
        if pages:Pages(ledger).register('associated-page',[Claim('driver','version')])
        ledger.record(Claim('driver','version'),event_id='fixed-correction',source='host-reviewed-correction',
                      kind='world',value='7',action='correct',expected=0,turn_ref=self.turn_ref)
        return b
    async def pair(self,b,query='查看本次更正进度'):
        reads=b.create_reads(1)
        value=await reads.request(self.scope(),'context',query,recheck=lambda:self.allowed)
        revision=await reads.request(self.scope(),'revision','',recheck=lambda:self.allowed)
        self.assertEqual(value['revision'],revision['revision'])
        self.assertTrue(reads.check_delivery(self.scope(),revision,recheck=lambda:self.allowed))
        return value
    def logical(self):
        result={}
        for p in self.work.rglob('*.sqlite3'):
            with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True))as db:
                names=[x[0]for x in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
                result[str(p)]={n:db.execute('SELECT * FROM "'+n+'" ORDER BY rowid').fetchall()for n in names}
        return result
    async def test_fixed_progress_is_chinese_readonly_and_does_not_refresh(self):
        b=await self.seed();before=self.logical();value=await self.pair(b);row=json.loads(value['context'])
        self.assertTrue(row['更正已保存']and row['旧结论已停用'])
        self.assertEqual((row['本地回读通过'],row['关联页面']),(0,1))
        self.assertFalse(row['允许执行']);self.assertTrue(row['原因']and row['下一步'])
        self.assertEqual(self.calls,[]);self.assertEqual(self.logical(),before)
    async def test_no_associated_page_not_success_zero_of_zero(self):
        b=await self.seed(pages=False);row=json.loads((await self.pair(b))['context'])
        self.assertEqual(row['关联页面'],0);self.assertIn('未查到关联页面',row['原因'])
    async def test_missing_fixed_event_never_falls_back_to_other_event(self):
        b=await self.compose()
        b.storage.ledger.record(Claim('driver','version'),event_id='different-event',source='host-reviewed',
                                value='7',kind='world',action='correct',expected=0)
        row=json.loads((await self.pair(b))['context'])
        self.assertEqual(row,{'更正进度':'待核验','允许执行':False});self.assertEqual(self.calls,[])
    async def test_superseded_event_returns_unknown_without_old_progress(self):
        b=await self.seed()
        b.storage.ledger.record(Claim('driver','version'),event_id='newer-event',source='newer-host-reviewed',
                                value='8',kind='world',action='correct',expected=1)
        row=json.loads((await self.pair(b))['context'])
        self.assertEqual(row['更正进度'],'待核验');self.assertEqual(self.calls,[])
    async def test_private_source_blocks_progress_existence(self):
        from memory_guard.privacy import PrivacyStore
        from memory_guard.turns import turn_key
        b=await self.seed()
        with PrivacyStore(b.storage.outbox.policy,'dsh')as policy:
            policy.block(turn_key(self.binding['project'],'unit-original'))
        row=json.loads((await self.pair(b))['context'])
        self.assertEqual(row['更正进度'],'待核验');self.assertEqual(self.calls,[])
    async def test_revision_change_between_pair_rejects_delivery(self):
        b=await self.seed();reads=b.create_reads(1)
        await reads.request(self.scope(),'context','查看本次更正进度',recheck=lambda:True)
        b.storage.ledger.record(Claim('driver','version'),event_id='newer',source='newer-source',
                               kind='world',value='8',action='correct',expected=1)
        with self.assertRaises((RuntimeError,PermissionError)):
            await reads.request(self.scope(),'revision','',recheck=lambda:True)
    async def test_revocation_before_read_and_final_delivery_reject(self):
        b=await self.seed();reads=b.create_reads(1)
        self.allowed=False
        with self.assertRaises(PermissionError):
            await reads.request(self.scope(),'context','查看本次更正进度',recheck=lambda:True)
        self.assertEqual(self.calls,[])
        self.allowed=True;reads=b.create_reads(2)
        value=await reads.request(self.scope(),'context','查看本次更正进度',recheck=lambda:True)
        self.allowed=False
        with self.assertRaises(PermissionError):reads.check_delivery(self.scope(),value,recheck=lambda:True)
    async def test_exact_alias_is_not_event_bank_or_path_selection(self):
        b=await self.seed()
        self.runtime.options['progress_binding']['event_id']='different'
        self.assertTrue(json.loads((await self.pair(b))['context'])['更正已保存'])
        # Options were copied at startup, changing the caller object cannot select another event.
        reads=b.create_reads(2)
        with self.assertRaises(PermissionError):
            await reads.request(dict(self.scope(),project='other'),'context','查看本次更正进度',recheck=lambda:True)
        self.assertEqual(self.calls,[])
    async def test_prepare_query_callback_requires_exclusive_async_none_contract(self):
        b=await self.seed()
        good=b.create_reads(1)
        with self.assertRaises(ValueError):
            DshHostReads(good.ledger,good.sources,home=self.home,reader_factory=lambda:None,
                is_authorized=lambda:True,prepare_context=lambda **kw:None,prepare_query_context=lambda *a,**k:None)
        captured=[]
        async def prepare(query,*,recheck):captured.append((query,recheck()));return False
        good._prepare_query_context=prepare
        with self.assertRaises(ValueError):
            await good.request(self.scope(),'context','查看本次更正进度',recheck=lambda:True)
        self.assertEqual(captured,[('查看本次更正进度',True)]);self.assertIsNone(good._reader)


if __name__=='__main__':unittest.main(verbosity=2)
