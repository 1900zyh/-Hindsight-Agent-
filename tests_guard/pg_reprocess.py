"""Hindsight 1.4.1 retain and invalidation in a disposable PostgreSQL cluster.

Use the API Python with -B -m tests_guard.pg_reprocess --pg-bin <bin>.
The in-process engine migrates its own schema and executes its own retain jobs
with SyncTaskBackend. Only language and vector responses are scripted. The
independent SQL connection is read-only and checks the committed side effects.
"""
import asyncio
from dataclasses import replace
import json
import re
from types import SimpleNamespace
import unittest
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.reader import read_verified
from memory_guard.retrieval import RecallGate


class FixtureVectors:
    provider_name = 'scripted'
    dimension = 8

    async def initialize(self):
        pass

    async def encode_documents(self, texts):
        return [[1.0] + [0.0] * (self.dimension - 1) for _ in texts]

    encode_query = encode_documents


class FixtureReplies:
    provider = model = 'scripted'

    def __init__(self):
        self.lines = []
        self.calls = []

    def with_config(self, *args, **kwargs):
        return self

    async def cleanup(self):
        pass

    async def call(self, *, scope, messages, **kwargs):
        from hindsight_api.engine.response_models import LLMCallResult
        self.calls.append(scope)
        prompt = messages[-1]['content']
        if scope == 'consolidation':
            # Respond only to the current batch, using Hindsight's own short aliases.
            # One observation joins its two independently supported sentences.
            refs = re.findall(r'\[(F[0-9]+)\] ([a-z]+ / version = [A-Z0-9]+)', prompt)
            first = refs[0][0]
            body = ' '.join(line + '.' for _, line in refs)
            answers = [dict(fact_id=ref, kind='lasting', about='release', existing=[],
                            new=[body] if ref == first else [], adds='yes' if ref == first else 'no',
                            same_as_fact=None if ref == first else first) for ref, _ in refs]
            return LLMCallResult(content={'facts': answers, 'deletes': []})
        if scope != 'retain_extract_facts':
            raise AssertionError(scope)
        line, = [text for text in self.lines if text in prompt]
        fact = dict(what=line, when='N/A', where='N/A', who='N/A', why='N/A', fact_type='world', entities=[])
        return LLMCallResult(content={'facts': [fact]})


class Reprocess(unittest.IsolatedAsyncioTestCase):
    database = None
    evidence = []
    client = 'codex'

    def generation_reader(self, bank):
        # Only for tiny disposable banks. One MVCC snapshot covers all three
        # tables. Count changes in committed row versions, including removals.
        db = self.db
        previous, serial = None, 0

        async def generation():
            nonlocal previous, serial
            rows = await db.fetch('''SELECT tableoid, id::text, xmin::text FROM documents WHERE bank_id=$1
                UNION ALL SELECT tableoid, id::text, xmin::text FROM memory_units WHERE bank_id=$1
                UNION ALL SELECT tableoid, id::text, xmin::text FROM invalidated_memory_units WHERE bank_id=$1
                ORDER BY 1,2,3''', bank)
            if rows != previous:
                previous = rows
                serial += 1
            return serial

        return generation

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('Run via python -B -m tests_guard.pg_reprocess --pg-bin <directory>')
        asyncio.get_running_loop().slow_callback_duration = 30
        self.bank = str(uuid4())
        self.scope = Scope(self.client, self.bank)
        self.ledger = Ledger(self.database[0].parent / 'guard', self.scope, create=True)
        await self.open_engine()

    async def open_engine(self):
        """Attach a fresh engine and an independent reader to this test's cluster."""
        import asyncpg
        from hindsight_api import __version__
        from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
        from hindsight_api.engine.memory_engine import MemoryEngine
        from hindsight_api.engine.task_backend import SyncTaskBackend
        from hindsight_api.models import RequestContext

        self.assertEqual(__version__, '1.4.1')
        data, settings = self.database
        self.db = await asyncpg.connect(**settings, server_settings={'default_transaction_read_only': 'on'})
        self.addAsyncCleanup(self.db.close)
        self.assertTrue(data.samefile(await self.db.fetchval('SHOW data_directory')))
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
        dsn = 'postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings)
        self.engine = MemoryEngine(db_url=dsn, memory_llm_provider='none', skip_llm_verification=True,
                                   cross_encoder=RRFPassthroughCrossEncoder(), embeddings=FixtureVectors(),
                                   task_backend=SyncTaskBackend(), query_analyzer=SimpleNamespace(load=lambda: None),
                                   pool_min_size=1, pool_max_size=6)
        self.addAsyncCleanup(self.engine.close)
        self.script = FixtureReplies()
        self.engine._llm_config = self.engine._retain_llm_config = self.script
        self.engine._consolidation_llm_config = self.script
        await self.engine.initialize()
        self.request = RequestContext(internal=True)
        self.sources = HindsightSources(self.engine, self.request, self.scope, self.bank)

    async def retain(self, name, value, *, turn_ref=None):
        line = f'{name} / version = {value}'
        self.script.lines.append(line)
        metadata = dict(client=self.scope.client, project=self.scope.project, revision='r1')
        document = dict(content=line, document_id=name, metadata=metadata)
        [[fact]] = await self.engine.retain_batch_async(self.bank, [document], request_context=self.request)
        spec = SourceSpec(self.scope, self.bank, Claim(name, 'version'), value, name, 'r1', fact)
        checked = await self.sources.resolve(spec)
        self.assertEqual(checked['status'], 'verified')
        self.ledger.record(event_id=name, turn_ref=turn_ref, **checked['record'])
        return spec

    async def observe(self, *specs, manifest=None):
        # Engine 1.4.1 exposes 'processed' while its job counts 'memories_processed'.
        # Check the actual committed source stamps instead of this summary counter.
        pending = """SELECT id::text FROM memory_units WHERE bank_id=$1 AND fact_type='world'
                     AND consolidated_at IS NULL"""
        self.assertCountEqual([r[0] for r in await self.db.fetch(pending, self.bank)],
                              [spec.fact_id for spec in specs])
        await self.engine.run_consolidation(self.bank, request_context=self.request)
        self.assertFalse(await self.db.fetch(pending, self.bank))
        observations = await self.engine.list_memory_units(self.bank, fact_type='observation', state='valid',
                                                            request_context=self.request)
        self.assertEqual(observations['total'], 1)
        key = observations['items'][0]['id']
        row = await self.engine.get_memory_unit(self.bank, key, request_context=self.request)
        self.assertCountEqual(row['source_memory_ids'], [spec.fact_id for spec in specs])
        self.assertCountEqual(row['text'].removesuffix('.').split('. '), [spec.line for spec in specs])
        result = await RecallGate(self.ledger, self.sources, manifest or specs).recall('version')
        self.assertEqual(result['status'], 'ok')
        self.assertCountEqual(result['injected'], [spec.source for spec in specs])
        self.assertEqual(result['lineage'], {spec.source: [key] for spec in specs})
        self.assertFalse(result['source_failures'])
        for spec in specs:
            self.assertIn(spec.value, result['context'])
        return row, result

    async def test_M080_M082_retain_and_invalidate(self):
        spec = await self.retain('driver', 'V82')
        independent = await self.retain('panel', 'V77')
        first, _ = await self.observe(spec, independent)
        before = len(self.script.calls)
        result = await self.engine.reprocess_document(self.bank, spec.document_id, request_context=self.request)
        self.assertEqual(result['items_count'], 1)
        parent, = await self.db.fetch('''SELECT p.status AS parent, c.status AS child,
            (c.result_metadata->>'unit_ids_count')::int AS written,
            c.task_payload->'contents'->0 AS payload FROM async_operations p
            JOIN async_operations c ON c.result_metadata->>'parent_operation_id'=p.operation_id::text
            AND p.bank_id=c.bank_id WHERE p.operation_id=$1 AND p.bank_id=$2''', result['operation_id'], self.bank)
        self.assertEqual((parent['parent'], parent['child'], parent['written']), ('completed', 'completed', 1))
        replay = json.loads(parent['payload'])
        self.assertTrue(replay['force_reextract'])
        self.assertEqual((replay['content'], replay['document_id'], replay['update_mode']),
                         (spec.line, spec.document_id, 'replace'))
        self.assertEqual(self.script.calls[before:], ['retain_extract_facts'])
        self.assertIsNone(await self.engine.get_memory_unit(self.bank, spec.fact_id, request_context=self.request))
        self.assertIsNone(await self.engine.get_memory_unit(self.bank, first['id'], request_context=self.request))
        updated = await self.sources.resolve(spec)
        self.assertEqual(updated['status'], 'verified')
        self.assertNotEqual(updated['fact_id'], spec.fact_id)
        self.assertEqual(updated['source'], spec.source)
        current = replace(spec, fact_id=updated['fact_id'])
        self.assertEqual((await self.sources.resolve(replace(spec, revision='r2')))['status'], 'wrong_revision')
        self.assertEqual((await self.sources.resolve(replace(spec, value='V81')))['status'], 'missing_fragment')
        # The host still has the original lookup hint. Only a unique match to the
        # pinned document, revision and reviewed line can restore its projection.
        second, _ = await self.observe(current, independent, manifest=[spec, independent])
        self.assertNotEqual(first['id'], second['id'])
        results = await self.engine.invalidate_memory_units(self.bank, [updated['fact_id']], reason='fixture',
                                                            request_context=self.request)
        self.assertEqual(results[0].status, 'invalidated')
        self.assertIsNone(await self.engine.get_memory_unit(self.bank, second['id'], request_context=self.request))
        pending = await read_verified(self.ledger, self.sources, [current, independent], 'version')
        self.assertEqual(pending['source_failures'], {current.source: 'invalidated'})
        self.assertEqual(pending['injected'], [independent.source])
        self.assertNotIn(spec.value, pending['context'])
        self.assertIn(independent.value, pending['context'])
        last, projection = await self.observe(independent)
        self.assertNotEqual(second['id'], last['id'])
        self.assertNotIn(spec.value, projection['context'])
        self.assertNotIn(spec.source, projection['context'])
        self.assertEqual(self.script.calls, ['retain_extract_facts', 'retain_extract_facts', 'consolidation',
                                             'retain_extract_facts', 'consolidation', 'consolidation'])
        self.evidence.append(dict(scenario='M080', factReplaced=True, sourceStable=True,
                                  parent=parent['parent'], child=parent['child'], written=parent['written'],
                                  providers='scripted', forceReextract=replay['force_reextract'],
                                  oldObservationRemoved=True, reprocessed=second['text']))
        self.evidence.append(dict(scenario='M082', previous=second['text'], remaining=last['text'],
                                  archived=results[0].status, reconstructed=True, providers='scripted',
                                  consolidations=self.script.calls.count('consolidation'),
                                  injected=projection['injected'], context=projection['context']))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(Reprocess, __doc__)
