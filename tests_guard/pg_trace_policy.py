"""M099. Protect first writes by a full-detail 1.4.1 recorder in a disposable database.

Only pg_fixture can supply the cluster. The fixture owns every synthetic document,
approval and archive. Direct engine calls exercise a writer outside GuardedRetain.
No real installation, provider, existing database or user file is an input.
"""
from dataclasses import asdict, replace
import hashlib
import json
import os
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from memory_guard import Claim
from memory_guard.guarded_retain import trace_mode
from memory_guard.hindsight import SourceSpec
from memory_guard.ledger import fingerprint
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read_verified, stream_verified
from memory_guard.trace_policy import install_policy, review_policy, verify_policy
from memory_guard.turns import turn_key
from . import pg_reprocess
from .pg_delete import DeleteRestore


class MeteredVectors(pg_reprocess.FixtureVectors):
    async def encode_documents(self, texts):
        # Synthetic usage lets the real recorder and stats API prove a nonzero
        # total, independently of how a specific provider tokenizes these texts.
        from hindsight_api.engine.llm_trace import add_provider_input_tokens
        add_provider_input_tokens(7 * len(texts))
        return await super().encode_documents(texts)

    encode_query = encode_documents


class TracePolicy(DeleteRestore):
    evidence = []
    marker = 'DISCARD099'
    probe = 'FRESHQUERY099'

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('use pg_fixture to provide a new cluster')
        from hindsight_api.config import clear_config_cache
        self.linked = self._testMethodName.endswith('_linked')
        self.enterContext(patch.dict(os.environ, {
            'HINDSIGHT_API_LLM_TRACE_ENABLED': 'true',
            'HINDSIGHT_API_LLM_TRACE_DETAIL': 'full',
            'HINDSIGHT_API_LLM_TRACE_DELETE_WITH_DOCUMENT': str(self.linked).lower()}))
        clear_config_cache()
        self.addCleanup(clear_config_cache)
        self.enterContext(patch.object(pg_reprocess, 'FixtureVectors', MeteredVectors))
        await self.blank()
        await pg_reprocess.Reprocess.asyncSetUp(self)
        self.root = self.database[0].parent / self.bank
        self.root.mkdir()
        self.dump = self.root / 'before.dump'
        self.auth = self.enterContext(PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', self.scope.client))
        await self.engine.update_bank(self.bank, name='test', request_context=self.request)
        self.assertEqual(await self.traces(), {})
        plan = await review_policy(self.db, self.bank, offline=True)
        writer = await self.connection()
        await install_policy(writer, plan, approved=fingerprint(asdict(plan)), offline=True)
        await writer.close()
        await verify_policy(self.db, self.bank)

    async def open_engine(self):
        from hindsight_api.config import get_config
        await super().open_engine()
        await self.engine._maintenance_loop.stop()
        recorder = self.engine._llm_recorder
        self.assertEqual(get_config().llm_trace_detail, 'full')
        self.assertIs(get_config().llm_trace_delete_with_document, self.linked)
        self.assertTrue(recorder._enabled)
        self.assertFalse(recorder._metadata_only)
        self.assertIsNone(trace_mode(self.engine))
        self.submitted, self.raw, self.probes = {}, set(), set()
        serialize = recorder._row

        def observe(record):
            # Observe the real 1.4.1 INSERT parameters and pass them through intact.
            # A swallowed error or a dropped batch must not count as a clean trace.
            row = serialize(record)
            self.submitted[row[0]] = (record.bank_id, record.status, *row[12:18], record.llm_info.get('input_count'))
            if self.marker in (row[18] or ''):
                self.raw.add(row[0])
            if self.probe in (row[18] or ''):
                self.probes.add(row[0])
            return row

        self.enterContext(patch.object(recorder, '_row', observe))

    async def drain(self):
        recorder = self.engine._llm_recorder
        await recorder.flush()
        # A separate task patches the memory IDs after the INSERT batch.
        await recorder._writes.drain('memory_ids')
        self.assertFalse(recorder._writes.in_flight())
        self.assertFalse(recorder._buffer)

    async def protected_rows(self, existing=()):
        rows = await self.traces()
        self.assertEqual(set(rows), set(existing) | self.submitted.keys())
        for key, row in rows.items():
            self.assertIn(row['bank_id'], (None, self.bank))
            self.assertEqual((row['input'], row['output'], row['error']), (None, None, None))
            self.assertNotIn(self.marker, str(row))
            self.assertNotIn('PRESERVE099', str(row))
            self.assertNotIn(self.probe, str(row))
            if key in self.submitted:
                usage = (row['bank_id'], row['status'], row['duration_ms'], row['input_tokens'], row['output_tokens'],
                         row['cached_tokens'], row['thoughts_tokens'], row['total_tokens'], row['llm_info'].get('input_count'))
                self.assertEqual(self.submitted[key], usage)
        return rows

    async def original(self, name, value):
        turn = self.turn(name, value)
        key = turn_key(self.bank, name)
        self.assertEqual(self.auth.guard(key, turn.text), turn.text)
        ref = self.auth.turn_ref(key)
        document = 'turn-' + ref
        self.script.lines.append(turn.text)
        metadata = dict(client=self.scope.client, project=self.bank, revision=turn.version)
        doc = dict(document_id=document, content=turn.text, metadata=metadata)
        [[fact]] = await self.engine.retain_batch_async(self.bank, [doc], request_context=self.request)
        spec = SourceSpec(self.scope, self.bank, Claim(name, 'version'), value, document, turn.version, fact)
        resolved = await self.sources.resolve(spec)
        self.assertEqual(resolved['status'], 'verified')
        self.ledger.record(event_id=name, turn_ref=ref, **resolved['record'])
        return spec

    async def seed(self):
        target = await self.original('driver', self.marker)
        await self.drain()
        self.assertEqual(len(self.raw), 1)
        await self.protected_rows()
        self.keep = await self.original('panel', 'PRESERVE099')
        ctx = dict(request_context=self.request)
        job = await self.engine.reprocess_document(self.bank, target.document_id, **ctx)
        self.parent = str(job['operation_id'])
        history = await self.engine.get_document_history(self.bank, target.document_id, **ctx)
        child, = history.items
        self.assertEqual(child.kind, 'reprocess')
        self.child = child.operation_id
        current = await self.sources.resolve(target)
        self.assertEqual(current['status'], 'verified')
        self.assertNotEqual(current['fact_id'], target.fact_id)
        self.target = replace(target, fact_id=current['fact_id'])
        self.observation, self.cached = await self.observe(self.target, self.keep)
        self.page = await self.make_page(self.target)
        self.peer = await self.make_page(self.keep)
        self.auth.guard(turn_key(self.bank, self.page['id']), target.line, sources=[turn_key(self.bank, 'driver')])
        await self.drain()
        self.original_traces = await self.protected_rows()
        self.raw_count = len(self.raw)
        self.unassigned = {k for k, row in self.original_traces.items() if row['bank_id'] is None}
        # Two document writes, two page writes, two unassigned consolidation calls.
        self.assertEqual(self.raw_count, 6)
        self.assertEqual(len(self.unassigned), 2)
        self.assertTrue(self.unassigned <= self.raw)
        self.assertCountEqual([self.original_traces[k]['scope'] for k in self.unassigned],
                              ['embedding_document', 'embedding_query'])
        self.assertTrue(all(self.original_traces[k]['llm_info']['input_count'] > 0 for k in self.raw))
        self.count, self.before = await self.marker_counts(self.marker)
        self.assertEqual(self.count, 33)
        self.assertEqual(self.before, dict(documents=1, chunks=1, memory_units=2, mental_models=1,
                                           mental_model_history=1, async_operations=1))
        await self.engine.close()
        await self.db.close()
        self.digest = await self.backup_tool()

    async def direct_writes(self):
        # A different writer can supply fields the scripted vector backend never
        # emits. Read back each mutation inside its own disposable transaction.
        writer = await self.connection()
        marker = 'DIRECT099'
        provider, model = 'provider ' + marker, 'model ' + marker
        trace, span = str(uuid4()), str(uuid4())
        links = dict(document_id=self.target.document_id, operation_id=self.child,
                     memory_ids=[self.target.fact_id], source_memory_ids=[self.keep.fact_id])
        dirty = dict(links, prompt=marker, project_id=marker, memory_ids=[marker, self.target.fact_id, None],
                     source_memory_ids=[self.keep.fact_id, dict(value=marker)])
        info = dict(input_count=2, request=dict(secret=marker), finish_reason=marker, tool_calls=[marker])
        payload = json.dumps(dict(texts=[marker], preview=marker))

        def pseudonym(text):
            return 'sha256:' + hashlib.sha256(text.encode('utf-8')).hexdigest()

        def check(body, bank, *, updated):
            self.assertNotIn(marker, body)
            row = json.loads(body)
            self.assertEqual(row['bank_id'], bank)
            self.assertEqual((row['input'], row['output'], row['error']), (None, None, None))
            self.assertEqual(row['provider'], pseudonym(provider))
            self.assertEqual(row['model'], pseudonym(model + '2' if updated else model))
            self.assertEqual((row['trace_id'], row['span_id'], row['parent_span_id']), (trace, span, None))
            self.assertEqual((row['status'], row['operation'], row['scope']),
                             ('success', 'retain', 'embedding_document') if updated else ('error', None, None))
            self.assertEqual(row['metadata'], dict(links, memory_ids=[self.keep.fact_id]) if updated else links)
            self.assertEqual(row['llm_info'], {} if updated else dict(input_count=2))
            self.assertEqual((row['duration_ms'], row['input_tokens'], row['output_tokens'], row['cached_tokens'],
                              row['thoughts_tokens'], row['total_tokens']), (41, 11, 7, 3, 2, 18))
            return UUID(row['id'])

        for bank in (self.bank, None):
            tx = writer.transaction()
            await tx.start()
            try:
                inserted = await writer.fetchval('''INSERT INTO public.llm_requests AS r
                    (bank_id, input, output, error, provider, model, operation, scope, status,
                     trace_id, span_id, parent_span_id, metadata, llm_info, duration_ms,
                     input_tokens, output_tokens, cached_tokens, thoughts_tokens, total_tokens)
                    VALUES ($1, $2::jsonb, $2::jsonb, $3, $4, $5, $3, $3, 'error', $6, $7, $3,
                            $8::jsonb, $9::jsonb, 41, 11, 7, 3, 2, 18) RETURNING to_jsonb(r)::text''',
                    bank, payload, marker, provider, model, trace, span, json.dumps(dirty), json.dumps(info))
                key = check(inserted, bank, updated=False)
                patch_data = dict(memory_ids=[self.keep.fact_id, marker], hidden=marker)
                updated = await writer.fetchval('''UPDATE public.llm_requests AS r
                    SET input=$2::jsonb, output=$2::jsonb, error=$3, status='success', model=$4,
                        operation='retain', scope='embedding_document', parent_span_id=$3,
                        metadata=metadata || $5::jsonb, llm_info=$6::jsonb
                    WHERE id=$1 RETURNING to_jsonb(r)::text''', key, payload, marker, model + '2',
                    json.dumps(patch_data), json.dumps(dict(input_count=marker, extra=marker)))
                self.assertEqual(check(updated, bank, updated=True), key)
                self.assertEqual(await writer.fetchval('''SELECT to_jsonb(r)::text
                    FROM public.llm_requests AS r WHERE id=$1''', key), updated)
                # An identifier-shaped label still needs hashing on a fresh
                # assignment. Arbitrary document names and span IDs may quote text.
                malformed = dict(document_id=marker, operation_id=marker, memory_ids=marker)
                disguised = pseudonym(marker)
                raw = await writer.fetchval('''UPDATE public.llm_requests AS r
                    SET provider=$2, metadata=$3::jsonb, llm_info=$4::jsonb, trace_id=$5, span_id=$5, status=$5
                    WHERE id=$1 RETURNING to_jsonb(r)::text''', key, disguised, json.dumps(malformed),
                    json.dumps([marker]), marker)
                self.assertNotIn(marker, raw)
                clean = json.loads(raw)
                self.assertEqual(clean['provider'], pseudonym(disguised))
                self.assertEqual((clean['metadata'], clean['llm_info'], clean['trace_id'], clean['span_id'],
                                  clean['status']), ({}, {}, None, None, 'error'))
            finally:
                await tx.rollback()
        await writer.close()
        self.assertEqual(await self.traces(), self.original_traces)

    async def remove(self, restored):
        # Inspect the committed copy before engine initialization can run any
        # maintenance or migrations. The restored database gets no reinstall.
        self.db = await self.connection()
        await self.db.execute('SET default_transaction_read_only = on')
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
        await verify_policy(self.db, self.bank)
        self.assertEqual(await self.traces(), self.original_traces)
        self.assertEqual(await self.marker_counts(self.marker), (self.count, self.before))
        await self.direct_writes()
        await self.db.close()
        await self.open_engine()
        await verify_policy(self.db, self.bank)
        api, bank, target = self.engine, self.bank, self.target
        ctx = dict(request_context=self.request)
        # A new full-detail request must be sanitized even after pg_restore.
        await api.recall_async(bank, self.probe, fact_type=['world'], max_tokens=2000, **ctx)
        await self.drain()
        self.assertTrue(self.probes)
        rows = await self.protected_rows(self.original_traces)
        assigned = [r for r in rows.values() if r['bank_id'] == bank]
        billed = sum(r['input_tokens'] or 0 for r in assigned)
        self.assertGreater(billed, 0)
        stats = await api.llm_request_stats(bank, **ctx)
        self.assertEqual(sum(bucket.total for bucket in stats.buckets), len(assigned))
        self.assertEqual(sum(bucket.tokens.input for bucket in stats.buckets), billed)
        for key in self.probes:
            entry = await api.get_llm_request(bank, str(key), **ctx)
            self.assertIsNone(entry.input)
            self.assertNotIn(self.probe, entry.model_dump_json())
        by_document = await api.list_llm_requests(bank, document_id=target.document_id, group=False, **ctx)
        self.assertEqual(by_document.total, 2)
        related = {k for k, row in rows.items() if row['bank_id'] == bank and (
            row['metadata'].get('document_id') == target.document_id or
            any(target.fact_id in row['metadata'].get(field, []) for field in ('memory_ids', 'source_memory_ids')))}
        self.assertEqual({str(k) for k in related}, {item.id for item in by_document.items})
        expected = related if self.linked else set()
        key = turn_key(bank, 'driver')
        if not restored:
            self.auth.erase(key, authorized=True)
        self.assertFalse(self.auth.allowed(key))
        self.assertFalse(self.auth.allowed(turn_key(bank, self.page['id'])))
        self.assertTrue(self.auth.allowed(turn_key(bank, 'panel')))
        self.assertTrue(await api.delete_page_node(bank, self.page['id'], **ctx))
        for operation in (self.parent, self.child):
            self.assertTrue((await api.delete_operation(bank, operation, **ctx))['success'])
        removed = await api.delete_document(target.document_id, bank, **ctx)
        self.assertEqual((removed['document_deleted'], removed['memory_units_deleted']), (1, 1))
        at_commit = await self.marker_counts(self.marker)
        self.assertEqual(at_commit, (self.count, {}))
        await self.drain()
        after_api = await self.marker_counts(self.marker)
        self.assertEqual(after_api, (self.count, {}))
        self.assertIsNone(await api.get_document(target.document_id, bank, **ctx))
        self.assertIsNone(await api.get_page(bank, self.page['id'], **ctx))
        for ref in (target.fact_id, self.observation['id']):
            self.assertIsNone(await api.get_memory_unit(bank, ref, **ctx))
        self.assertEqual((await api.get_document(self.keep.document_id, bank, **ctx))['original_text'], self.keep.line)
        self.assertEqual((await api.get_page(bank, self.peer['id'], **ctx))['content'].strip(), self.keep.line)
        remaining, _ = await self.observe(self.keep)
        self.assertEqual(remaining['source_memory_ids'], [self.keep.fact_id])
        output = await read_verified(self.ledger, self.sources, [target, self.keep], 'version')
        self.assertEqual(output['injected'], [self.keep.source])
        warning, = [s async for s in stream_verified(self.ledger, self.cached, [target.line],
                                                     self.sources, [target, self.keep])]
        self.assertNotIn(self.marker, warning)
        self.assertIn('核验', warning)
        await self.drain()
        await api.close()
        final = await self.protected_rows(self.original_traces.keys() - expected)
        self.assertEqual(rows.keys() - final.keys(), expected)
        for key in rows.keys() - expected:
            self.assertEqual(final[key], rows[key])
        after = await self.marker_counts(self.marker)
        self.assertEqual(after, (self.count, {}))
        await verify_policy(self.db, self.bank)
        await self.db.close()
        return dict(restored=restored, tablesScanned=self.count, before=self.before, afterDocumentCommit=at_commit[1],
                    afterAPI=after_api[1], after=after[1], traceRows=len(self.original_traces),
                    unassignedRows=len(self.unassigned), rawMarkerRows=self.raw_count, freshProbeRows=len(self.probes),
                    traceDeleteWithDocument=self.linked, removedByEngine=len(expected), cascadeIdsVerified=True,
                    directInsertVerified=True, directUpdateVerified=True, usageVerified=True,
                    policyVerified=True, queuedWritesFlushed=True, retainedIndependent=True, observationRebuilt=True,
                    cachedDeliveryBlocked=True, terminalJobsRemoved=2)

    async def exercise_policy(self):
        await self.seed()
        initial = await self.remove(False)
        previous = self.database[1]['database']
        await self.blank()
        self.assertNotEqual(previous, self.database[1]['database'])
        self.assertEqual(await self.backup_tool(restore=True), self.digest)
        restored = await self.remove(True)
        self.evidence.append(dict(scenario='M099', engine='1.4.1', providers='scripted',
            policy='db_linked' if self.linked else 'db_default', traceDetail='full',
            traceDeleteWithDocument=self.linked, stop=False, initial=initial, restored=restored,
            pgBackup=dict(format='pg_dump custom', beforeDeletion=True, digest=self.digest,
                          restoreIntoNewDatabase=True, retained='temporary test only')))

    async def test_M099_db_default(self):
        await self.exercise_policy()

    async def test_M099_db_linked(self):
        await self.exercise_policy()


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(TracePolicy(name) for name in ('test_M099_db_default', 'test_M099_db_linked'))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(TracePolicy, __doc__)
