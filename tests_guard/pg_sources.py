"""Exercise Hindsight 1.4.1 source reads against an ephemeral, synthetic PostgreSQL bank.

Run via the API Python with -B -m tests_guard.pg_sources --pg-bin <PostgreSQL bin>.
Only the temporary cluster is accessible. The engine pool is read-only.
"""
import argparse
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from .pg_refresh import _cluster, _SCHEMA


_SOURCE_TABLES = """
ALTER TABLE banks ADD name text DEFAULT 'synthetic', ADD mission text DEFAULT '',
    ADD disposition jsonb DEFAULT '{"skepticism":3,"literalism":3,"empathy":3}';
ALTER TABLE memory_units
    ADD context text, ADD event_date timestamptz, ADD occurred_start timestamptz,
    ADD occurred_end timestamptz, ADD mentioned_at timestamptz, ADD document_id text,
    ADD chunk_id text, ADD tags text[] DEFAULT '{}', ADD metadata jsonb DEFAULT '{}',
    ADD source_memory_ids uuid[], ADD observation_scopes jsonb, ADD edited_at timestamptz,
    ADD consolidated_at timestamptz, ADD consolidation_failed_at timestamptz,
    ADD proof_count integer DEFAULT 1, ADD created_at timestamptz DEFAULT now();
CREATE TABLE invalidated_memory_units (
    LIKE memory_units INCLUDING ALL, invalidated_at timestamptz, invalidation_reason text);
CREATE TABLE documents (bank_id text, id text, original_text text, content_hash text,
    created_at timestamptz DEFAULT now(), updated_at timestamptz DEFAULT now(),
    tags text[] DEFAULT '{}', retain_params jsonb, PRIMARY KEY(bank_id,id));
CREATE TABLE unit_entities (unit_id uuid, entity_id uuid);
CREATE TABLE entities (id uuid PRIMARY KEY, canonical_name text);
"""


class SourceRoundtrip(unittest.IsolatedAsyncioTestCase):
    database = None
    evidence = []

    async def check_stream_generation(self, fixture, resolver, spec):
        """Commit between source checks, then between the last check and dispatch."""
        import asyncpg
        from memory_guard.bank_generation import bind_generation, install_test_generation
        from memory_guard.ledger import Ledger
        from memory_guard.reader import read_verified, send_verified, stream_verified

        data, settings = self.database
        other = replace(spec, document_id='second', fact_id=str(uuid4()))
        await fixture.execute('''INSERT INTO documents(bank_id,id,original_text,retain_params)
            SELECT bank_id,$3,original_text,retain_params FROM documents WHERE bank_id=$1 AND id=$2''',
                              resolver.bank, spec.document_id, other.document_id)
        await fixture.execute('''INSERT INTO memory_units(bank_id,id,updated_at,text,document_id)
            VALUES($1,$2,'2025-01-01',$3,$4)''', resolver.bank, other.fact_id, other.line, other.document_id)
        # Keep both originals in a separate ledger so the page test still has only its own evidence.
        ledger = Ledger(self.enterContext(tempfile.TemporaryDirectory()), spec.scope, create=True)
        specs = [spec, other]
        for item in specs:
            result = await resolver.resolve(item)
            self.assertEqual(result['status'], 'verified')
            ledger.record(event_id=item.document_id, **result['record'])
        snapshot = await read_verified(ledger, resolver, specs, 'synthetic 当前版本号是多少？')
        self.assertCountEqual(snapshot['live_sources'], [spec.source, other.source])
        installation = await install_test_generation(fixture, data)
        pool = await asyncpg.create_pool(**settings, min_size=1, max_size=2)
        self.addAsyncCleanup(pool.close)
        generation = await bind_generation(pool, installation, resolver.bank)
        observed, handoffs = [], []

        async def update(text):
            await fixture.execute('UPDATE documents SET original_text=$1 WHERE bank_id=$2 AND id=$3',
                                  text, resolver.bank, other.document_id)

        async def during_check():
            if len(observed) == 3:
                await update('')
            value = await generation()
            observed.append(value)
            return value

        class BeforeLock:
            bank = generation.bank

            async def __call__(self):
                return await generation()

            @asynccontextmanager
            async def hold(self, expected):
                handoffs.append(expected)
                if len(handoffs) == 2:
                    await update('')
                async with generation.hold(expected):
                    yield

        async def answer():
            yield '版本'
            yield '7'
            self.fail('stream continued past loss of evidence')

        try:
            resolver.bank_generation = generation
            delivered = []
            self.assertTrue(await send_verified(ledger, snapshot, ['版本', '7'], resolver, specs, delivered.append))
            self.assertEqual(delivered, ['版本', '7'])
            resolver.bank_generation = during_check
            sent = [part async for part in stream_verified(ledger, snapshot, answer(), resolver, specs)]
            self.assertEqual(observed, [0, 0, 0, 1])
            self.assertEqual(sent[0], '版本')
            self.assertEqual(len(sent), 2)
            self.assertIn('无法重新核验', sent[1])
            self.assertNotIn('7', sent[1])
            await update(other.line)
            resolver.bank_generation = BeforeLock()
            blocked = []
            self.assertFalse(await send_verified(ledger, snapshot, answer(), resolver, specs, blocked.append))
            self.assertEqual(handoffs, [2, 2])
            self.assertEqual(await generation(), 3)
            self.assertEqual(blocked, sent)
            self.evidence.append(dict(scenario='M084', liveSources=len(snapshot['live_sources']),
                                      normalDispatch=True, checked=observed, holds=handoffs,
                                      changedBeforeLockBlocked=True))
        finally:
            resolver.bank_generation = None
            await fixture.execute('DELETE FROM memory_units WHERE bank_id=$1 AND id=$2', resolver.bank, other.fact_id)
            await fixture.execute('DELETE FROM documents WHERE bank_id=$1 AND id=$2', resolver.bank, other.document_id)

    async def test_M081_M082_sources_and_renumbering(self):
        if self.database is None:
            self.skipTest('Run via python -B -m tests_guard.pg_sources --pg-bin <directory>')
        asyncio.get_running_loop().slow_callback_duration = 15
        import asyncpg
        from hindsight_api.engine.db.postgresql import PostgreSQLBackend
        from hindsight_api.engine.memory_engine import MemoryEngine
        from hindsight_api.engine.sql.postgresql import PostgreSQLDialect
        from hindsight_api.models import RequestContext
        from memory_guard.hindsight import HindsightSources, SourceSpec
        from memory_guard.ledger import Claim, Ledger, Scope
        from memory_guard.pages import Pages

        data, settings = self.database
        fixture = await asyncpg.connect(**settings)
        self.addAsyncCleanup(fixture.close)
        self.assertTrue(data.samefile(await fixture.fetchval('SHOW data_directory')))
        await fixture.execute(_SCHEMA + _SOURCE_TABLES)
        backend = PostgreSQLBackend()
        backend._pool = await asyncpg.create_pool(**settings, min_size=1, max_size=2,
                                server_settings={'default_transaction_read_only': 'on'})
        self.addAsyncCleanup(backend.shutdown)
        async with backend.acquire() as conn:
            self.assertEqual(await conn.fetchval('SHOW transaction_read_only'), 'on')
        engine = MemoryEngine.__new__(MemoryEngine)
        engine._initialized = True
        engine._backend = backend
        engine._dialect = PostgreSQLDialect()
        engine._audit_logger = None
        engine._operation_validator = None
        scope = Scope('codex', 'synthetic')
        bank, fact, observation, page = (str(uuid4()) for _ in range(4))
        spec = SourceSpec(scope, bank, Claim('synthetic', 'version'), '7', 'doc', 'r1', fact)
        metadata = dict(client=scope.client, project=scope.project, revision=spec.revision)
        await fixture.execute('INSERT INTO banks(bank_id) VALUES($1)', bank)
        await fixture.execute('''INSERT INTO documents(bank_id,id,original_text,retain_params)
            VALUES ($1,'doc',$2,$3)''', bank, spec.line, json.dumps({'metadata': metadata}))
        await fixture.execute('''INSERT INTO memory_units(bank_id,id,updated_at,text,document_id)
            VALUES($1,$2,'2025-01-01',$3,'doc')''', bank, fact, spec.line)
        await fixture.execute('''INSERT INTO memory_units(bank_id,id,updated_at,text,fact_type,source_memory_ids)
            VALUES ($1,$2,'2025-01-01','untrusted answer','observation',$3)''', bank, observation, [fact])
        reflection = {'based_on': {'observation': [{'id': observation, 'text': 'never inject this'}]}}
        await fixture.execute('''INSERT INTO mental_models(bank_id,id,name,content,last_refreshed_at,
            last_memory_seen_at,reflect_response) VALUES ($1,$2,'Status',$3,'2025-01-02','2025-01-02',$4)''',
                              bank, page, spec.line, json.dumps(reflection))
        request = RequestContext(internal=True)
        resolver = HindsightSources(engine, request, scope, bank)
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        ledger = Ledger(home.name, scope, create=True)
        pages = Pages(ledger)
        pages.register(page, [spec.claim])
        result = await resolver.resolve(spec, observation)
        self.assertEqual(result['status'], 'verified')
        rev = ledger.record(event_id='received', **result['record'])
        initial = await engine.get_mental_model(bank, page, request_context=request)
        written = resolver.snapshot(initial, revision=rev)

        async def verify():
            return await resolver.verify_page(pages, written, [spec])

        self.assertEqual((await verify())['context'], spec.line)
        self.assertTrue(pages.current(written)['verified'])
        await self.check_stream_generation(fixture, resolver, spec)
        await fixture.execute('''INSERT INTO invalidated_memory_units
            SELECT *,now(),'synthetic retraction' FROM memory_units WHERE id=$1''', fact)
        await fixture.execute('DELETE FROM memory_units WHERE id=$1', fact)
        self.assertEqual((await verify())['status'], 'invalidated')
        self.assertEqual(pages.current(written)['context'], '')
        self.assertEqual(ledger.resolve(spec.claim)['status'], 'unverified')
        replacement = str(uuid4())
        await fixture.execute('''INSERT INTO memory_units(bank_id,id,updated_at,text,document_id)
            VALUES($1,$2,'2025-01-01',$3,'doc')''', bank, replacement, spec.line)
        # A duplicate must not override an explicit invalidation.
        self.assertEqual((await verify())['status'], 'invalidated')
        await fixture.execute('DELETE FROM invalidated_memory_units WHERE id=$1', fact)
        await fixture.execute('UPDATE memory_units SET source_memory_ids=$2 WHERE id=$1', observation, [replacement])
        result = await resolver.resolve(spec, observation)
        self.assertEqual((result['status'], result['fact_id']), ('verified', replacement))
        self.assertEqual(result['source'], replace(spec, fact_id=replacement).source)
        self.assertEqual((await verify())['context'], spec.line)
        self.assertEqual(ledger.resolve(spec.claim)['value'], '7')
        await fixture.execute('''INSERT INTO memory_units(bank_id,id,updated_at,text,document_id)
            VALUES($1,$2,'2025-01-01',$3,'doc')''', bank, str(uuid4()), spec.line)
        self.assertEqual((await verify())['status'], 'ambiguous_source')
        self.assertEqual(pages.current(written)['context'], '')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    options = parser.parse_args()
    keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'TEMP', 'TMP', 'LANG', 'LC_ALL', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    environment.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf')
    with patch.dict(os.environ, environment, clear=True), _cluster(options.pg_bin.resolve()) as database:
        SourceRoundtrip.database = database

        def offline(event, args):
            if event == 'socket.connect' and args[1][:2] != ('127.0.0.1', database[1]['port']):
                if sys._getframe(1).f_code is getattr(socket.socketpair, '__code__', None):
                    return
                raise PermissionError('Only the isolated PostgreSQL port is allowed')
            if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
                raise PermissionError('DNS disabled for this test')

        sys.addaudithook(offline)
        program = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
        if not program.result.wasSuccessful() or program.result.skipped:
            sys.exit(1)
    for record in SourceRoundtrip.evidence:
        print('# guard-evidence ' + json.dumps(record))
