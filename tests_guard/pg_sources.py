"""Exercise Hindsight 1.4.1 source reads against an ephemeral, synthetic PostgreSQL bank.

Run via the API Python with -B -m tests_guard.pg_sources --pg-bin <PostgreSQL bin>.
Only the temporary cluster is accessible. The engine pool is read-only.
"""
import argparse
import asyncio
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
    keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'TEMP', 'TMP', 'LANG', 'LC_ALL'}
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
        unittest.main(argv=[sys.argv[0]], verbosity=2)
