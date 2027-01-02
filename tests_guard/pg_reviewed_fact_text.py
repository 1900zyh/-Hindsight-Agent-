"""Actual temporary PG source binding. SQL-authored extraction, no model."""
import asyncio
from dataclasses import replace
from datetime import datetime,timezone
import json
from pathlib import Path
import tempfile
from uuid import uuid4
import unittest

class ReviewedExtractionPG(unittest.IsolatedAsyncioTestCase):
    pg_bin=None
    evidence=[]
    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration=15
        import asyncpg
        from tests_guard.pg_refresh import _cluster,_SCHEMA
        from tests_guard.pg_sources import _SOURCE_TABLES
        from hindsight_api.engine.db.postgresql import PostgreSQLBackend
        from hindsight_api.engine.memory_engine import MemoryEngine
        from hindsight_api.engine.sql.postgresql import PostgreSQLDialect
        from hindsight_api.models import RequestContext
        from memory_guard.hindsight import SourceSpec,HindsightSources
        from memory_guard.ledger import Claim,Scope,Ledger
        from memory_guard.pages import Pages
        self.data,settings=self.enterContext(_cluster(self.pg_bin))
        self.sql=await asyncpg.connect(**settings);self.addAsyncCleanup(self.sql.close)
        self.assertTrue(self.data.samefile(await self.sql.fetchval('SHOW data_directory')))
        await self.sql.execute(_SCHEMA+_SOURCE_TABLES)
        backend=PostgreSQLBackend()
        backend._pool=await asyncpg.create_pool(**settings,min_size=1,max_size=2,server_settings={'default_transaction_read_only':'on'})
        self.addAsyncCleanup(backend.shutdown)
        async with backend.acquire()as connection:self.assertEqual(await connection.fetchval('SHOW transaction_read_only'),'on')
        engine=MemoryEngine.__new__(MemoryEngine);engine._initialized=True;engine._backend=backend
        engine._dialect=PostgreSQLDialect();engine._audit_logger=engine._operation_validator=None
        scope=Scope('codex','source-binding-fixture');self.bank=str(uuid4());self.fact=str(uuid4());self.page=str(uuid4())
        self.spec=SourceSpec(scope,self.bank,Claim('driver','version'),'6','document-r1','r1',self.fact,fact_text='The driver version is 6.')
        self.metadata=dict(client=scope.client,project=scope.project,revision='r1')
        await self.sql.execute('INSERT INTO banks(bank_id)VALUES($1)',self.bank)
        await self.sql.execute('INSERT INTO documents(bank_id,id,original_text,retain_params)VALUES($1,$2,$3,$4)',
            self.bank,self.spec.document_id,self.spec.line,json.dumps(dict(metadata=self.metadata)))
        await self.sql.execute('INSERT INTO memory_units(bank_id,id,updated_at,text,document_id,metadata)VALUES($1,$2,$3,$4,$5,$6)',
            self.bank,self.fact,datetime(2025,1,1,tzinfo=timezone.utc),self.spec.fact_text,
            self.spec.document_id,json.dumps(self.metadata))
        refs=dict(based_on=dict(world=[dict(id=self.fact,text='untrusted cached snippet')]))
        await self.sql.execute("INSERT INTO mental_models(bank_id,id,name,content,last_refreshed_at,last_memory_seen_at,reflect_response)VALUES($1,$2,'Status',$3,'2025-01-02','2025-01-02',$4)",
            self.bank,self.page,self.spec.line,json.dumps(refs))
        self.request=RequestContext(internal=True);self.sources=HindsightSources(engine,self.request,scope,self.bank)
        self.ledger=Ledger(self.enterContext(tempfile.TemporaryDirectory()),scope,create=True);self.pages=Pages(self.ledger)
        self.pages.register(self.page,[self.spec.claim])
    async def prepare(self):
        checked=await self.sources.resolve(self.spec);self.assertEqual(checked['status'],'verified')
        self.ledger.record(event_id='reviewed-original',**checked['record'])
        model=await self.sources.engine.get_mental_model(self.bank,self.page,detail='full',request_context=self.request)
        self.written=self.sources.snapshot(model,revision=self.ledger.revision)
        return await self.sources.verify_page(self.pages,self.written,[self.spec])
    async def test_reviewed_distinct_text_resolves_and_actual_page_reads_original_canonical_value(self):
        old=replace(self.spec,fact_text='')
        self.assertEqual((await self.sources.resolve(old))['status'],'wrong_object')
        result=await self.prepare();self.assertEqual((result['status'],result['context']),('verified','driver / version = 6'))
        self.assertNotIn(self.spec.fact_text,result['context'])
        self.evidence.append(dict(stage='reviewed-fact-text-actual-pg',mode='explicit-original-and-extraction',
            real_engine=True,temporary_pg=True,readonly_source_pool=True,original_unique=True,extraction_unique=True,
            source_id_legacy_compatible=True,model_calls=0,extraction='SQL-authored',formal_installation_changed=False))
    async def test_original_removal_and_extraction_mutation_independently_block_live_delivery(self):
        self.assertEqual((await self.prepare())['status'],'verified')
        await self.sql.execute('UPDATE memory_units SET text=$1 WHERE id=$2','The driver version is 7.',self.fact)
        self.assertEqual((await self.sources.verify_page(self.pages,self.written,[self.spec]))['status'],'wrong_object')
        self.assertEqual(self.pages.current(self.written)['context'],'')
        await self.sql.execute('UPDATE memory_units SET text=$1 WHERE id=$2',self.spec.fact_text,self.fact)
        self.assertEqual((await self.sources.verify_page(self.pages,self.written,[self.spec]))['status'],'verified')
        await self.sql.execute('DELETE FROM documents WHERE bank_id=$1 AND id=$2',self.bank,self.spec.document_id)
        self.assertEqual((await self.sources.verify_page(self.pages,self.written,[self.spec]))['status'],'missing_document')
        self.assertEqual(self.pages.current(self.written)['context'],'')
        self.evidence.append(dict(stage='reviewed-fact-text-actual-pg',mode='independent-loss-and-mutation',
            real_engine=True,temporary_pg=True,model_calls=0,old_value_delivered=False,formal_installation_changed=False))
    async def test_explicit_invalidation_cannot_be_overridden_then_unique_renumber_requires_current_page_lineage(self):
        self.assertEqual((await self.prepare())['status'],'verified')
        await self.sql.execute("INSERT INTO invalidated_memory_units SELECT *,now(),'synthetic invalidation'FROM memory_units WHERE id=$1",self.fact)
        await self.sql.execute('DELETE FROM memory_units WHERE id=$1',self.fact)
        replacement=str(uuid4())
        await self.sql.execute("INSERT INTO memory_units(bank_id,id,updated_at,text,document_id,metadata)VALUES($1,$2,'2025-01-01',$3,$4,$5)",
            self.bank,replacement,self.spec.fact_text,self.spec.document_id,json.dumps(self.metadata))
        self.assertEqual((await self.sources.resolve(self.spec))['status'],'invalidated')
        await self.sql.execute('DELETE FROM invalidated_memory_units WHERE id=$1',self.fact)
        resolved=await self.sources.resolve(self.spec)
        self.assertEqual((resolved['status'],resolved['fact_id']),('verified',replacement))
        self.assertEqual(resolved['source'],replace(self.spec,fact_id=replacement).source)
        self.assertNotEqual((await self.sources.verify_page(self.pages,self.written,[self.spec]))['status'],'verified')
        await self.sql.execute('UPDATE mental_models SET reflect_response=$3 WHERE bank_id=$1 AND id=$2',
            self.bank,self.page,json.dumps(dict(based_on=dict(world=[dict(id=replacement)]))))
        fresh=await self.sources.engine.get_mental_model(self.bank,self.page,detail='full',request_context=self.request)
        written=self.sources.snapshot(fresh,revision=self.ledger.revision)
        self.assertEqual((await self.sources.verify_page(self.pages,written,[self.spec]))['status'],'verified')
        self.evidence.append(dict(stage='reviewed-fact-text-actual-pg',mode='invalidation-renumber-lineage',
            real_engine=True,temporary_pg=True,model_calls=0,invalidated_pinned_blocked=True,
            unique_exact_renumber=True,old_page_lineage_blocked=True,formal_installation_changed=False))
    async def test_original_duplicate_extraction_duplicate_and_wrong_revision_stay_unverified(self):
        await self.sql.execute('UPDATE documents SET original_text=$3 WHERE bank_id=$1 AND id=$2',
            self.bank,self.spec.document_id,self.spec.line+chr(10)+self.spec.line)
        self.assertEqual((await self.sources.resolve(self.spec))['status'],'ambiguous_source')
        await self.sql.execute('UPDATE documents SET original_text=$3 WHERE bank_id=$1 AND id=$2',self.bank,self.spec.document_id,self.spec.line)
        duplicate=str(uuid4())
        await self.sql.execute("INSERT INTO memory_units(bank_id,id,updated_at,text,document_id,metadata)VALUES($1,$2,'2025-01-01',$3,$4,$5)",
            self.bank,duplicate,self.spec.fact_text,self.spec.document_id,json.dumps(self.metadata))
        self.assertEqual((await self.sources.resolve(self.spec))['status'],'ambiguous_source')
        await self.sql.execute('DELETE FROM memory_units WHERE id=$1',duplicate)
        await self.sql.execute('UPDATE documents SET retain_params=$3 WHERE bank_id=$1 AND id=$2',
            self.bank,self.spec.document_id,json.dumps(dict(metadata=dict(self.metadata,revision='r2'))))
        self.assertEqual((await self.sources.resolve(self.spec))['status'],'wrong_revision')
        self.evidence.append(dict(stage='reviewed-fact-text-actual-pg',mode='separate-uniqueness-and-revision',
            real_engine=True,temporary_pg=True,model_calls=0,formal_installation_changed=False))

def load_tests(loader,tests,pattern):return unittest.TestSuite(ReviewedExtractionPG(name)for name in loader.getTestCaseNames(ReviewedExtractionPG))

if __name__=='__main__':
    import argparse,sys
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--pg-bin',required=True,type=Path)
    args=parser.parse_args();ReviewedExtractionPG.pg_bin=args.pg_bin.resolve(strict=True)
    # Initialize the existing optional API import before unittest prints a test prefix.
    # Its local-ML configuration warning remains visible in the raw output.
    import hindsight_api.engine.memory_engine
    result=unittest.main(argv=[sys.argv[0]],verbosity=2,exit=False).result
    for value in ReviewedExtractionPG.evidence:print('# guard-evidence '+json.dumps(value))
    if not result.wasSuccessful()or result.skipped:raise SystemExit(1)
