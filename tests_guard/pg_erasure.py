"""M099. Exercise public Hindsight 1.4.1 deletion on a synthetic PostgreSQL bank.

A single disposable cluster, scripted provider responses and a read-only SQL
observer. Run with python -B -m tests_guard.pg_erasure --pg-bin <directory>.
The caller supplies neither an existing database nor deletion targets.
"""
from dataclasses import replace
import json
import os
import re
import unittest
from unittest.mock import AsyncMock, patch

from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read_verified, stream_verified
from memory_guard.turns import turn_key
from . import pg_flow, pg_reprocess


class OnlineErasure(pg_reprocess.Reprocess):
    evidence = []
    expected_exclusions = 2

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('Run this module with --pg-bin and a temporary cluster')
        # A fresh engine and bank for each policy. No installation is edited.
        self.profile = self._testMethodName.removeprefix('test_M099_')
        self.metadata = self.profile == 'metadata_from_ingestion'
        self.linked = self.profile != 'full_trace_default'
        self.enterContext(patch.dict(os.environ, {
            'HINDSIGHT_API_LLM_TRACE_ENABLED': 'true',
            'HINDSIGHT_API_LLM_TRACE_DETAIL': 'metadata' if self.metadata else 'full',
            'HINDSIGHT_API_LLM_TRACE_DELETE_WITH_DOCUMENT': str(self.linked).lower(),
        }))
        from hindsight_api.config import clear_config_cache, get_config
        clear_config_cache()
        self.addCleanup(clear_config_cache)
        config = get_config()
        self.assertTrue(config.llm_trace_enabled)
        self.assertEqual(config.llm_trace_detail, 'metadata' if self.metadata else 'full')
        self.assertEqual(config.llm_trace_delete_with_document, self.linked)
        await super().asyncSetUp()

    async def make_page(self, spec):
        page = await self.engine.create_page(self.bank, spec.document_id, 'version', 'Previous ' + spec.line,
                                            trigger={'refresh_after_consolidation': False, 'fact_types': ['world']},
                                            request_context=self.request)
        self.assertIsNotNone(page)
        model = page['mental_model_id']
        candidate = pg_flow.SourceFlow.candidate(spec.fact_id, spec.line)
        with patch.object(self.engine, 'reflect_async', AsyncMock(return_value=candidate)):
            refreshed = await self.engine.refresh_mental_model(self.bank, model, mode='full',
                                                               request_context=self.request)
        self.assertEqual(self.sources.snapshot(refreshed, revision=self.ledger.revision).references, (spec.fact_id,))
        body = await self.engine.get_page(self.bank, page['id'], request_context=self.request)
        self.assertEqual(body['content'].strip(), spec.line)
        history = await self.engine.get_mental_model_history(self.bank, model, request_context=self.request)
        self.assertTrue(any(spec.line in (v.get('previous_content') or '') for v in history))
        return page

    async def marker_counts(self, marker):
        # Every user table in this *fresh, isolated* schema, including operation
        # payloads. A miss in recall alone is insufficient evidence of erasure.
        tables = await self.db.fetch("""SELECT tablename FROM pg_tables
                                     WHERE schemaname = current_schema() ORDER BY tablename""")
        self.assertTrue(tables)
        hits = {}
        for table, in tables:
            self.assertRegex(table, r'^[a-z0-9_]+$')
            count = await self.db.fetchval(f'''SELECT count(*) FROM "{table}" AS fixture
                                               WHERE strpos(to_jsonb(fixture)::text, $1) > 0''', marker)
            if count:
                hits[table] = count
        return len(tables), hits

    async def search(self, query):
        recall = await self.engine.recall_async(self.bank, query, fact_type=['world', 'observation'],
                                                max_tokens=2000, request_context=self.request)
        pages = await self.engine.search_pages(self.bank, query, request_context=self.request)
        return {hit.id: hit.text for hit in recall.results}, {p['id']: p['snippet'] for p in pages}

    async def test_M099_full_trace_default(self):
        await self.exercise('CUT9917A')

    async def test_M099_full_trace_delete_linked(self):
        await self.exercise('CUT9917B')

    async def test_M099_metadata_from_ingestion(self):
        await self.exercise('CUT9917C')

    async def before_removal(self, authority, target, keep):
        """An optional offline remediation suite pins its review before exclusion."""

    async def exercise(self, marker):
        target = await self.retain('driver', marker)
        keep = await self.retain('panel', 'KEEP0259')
        api, bank = self.engine, self.bank
        ctx = {'request_context': self.request}
        # Reprocessing also creates a terminal child job containing the original
        # text. It is easily missed if only live memories are checked.
        job = await api.reprocess_document(bank, target.document_id, **ctx)
        checked = await self.sources.resolve(target)
        self.assertEqual(checked['status'], 'verified')
        self.assertNotEqual(target.fact_id, checked['fact_id'])
        target = replace(target, fact_id=checked['fact_id'])
        observation, cached = await self.observe(target, keep)
        page = await self.make_page(target)
        peer = await self.make_page(keep)
        before, pages = await self.search('version')
        self.assertIn(target.fact_id, before)
        self.assertIn(observation['id'], before)
        self.assertIn(target.value, pages[page['id']])
        self.assertIn(keep.value, pages[peer['id']])
        self.assertEqual((await api.get_bank_stats(bank, **ctx))['total_documents'], 2)
        self.assertGreater((await api.list_document_chunks(bank, target.document_id, **ctx))['total'], 0)
        await api._llm_recorder.flush()
        table_count, initial = await self.marker_counts(target.value)
        self.assertTrue({'documents', 'mental_models', 'memory_units', 'mental_model_history',
                         'chunks', 'async_operations'} <= initial.keys(), initial)
        self.assertEqual('llm_requests' in initial, not self.metadata)
        jobs = await self.db.fetch('''SELECT operation_id::text, status, task_payload->'contents' AS contents
            FROM async_operations WHERE bank_id=$1 AND result_metadata->>'parent_operation_id'=$2''',
                                   bank, str(job['operation_id']))
        child, = jobs
        self.assertEqual(child['status'], 'completed')
        document, = json.loads(child['contents'])
        self.assertEqual((document['document_id'], document['content']), (target.document_id, target.line))

        authority = self.enterContext(PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', 'codex'))
        turn = turn_key(self.scope.project, target.document_id)
        related = turn_key(self.scope.project, page['id'])
        authority.guard(turn, target.line)
        authority.guard(related, target.line, sources=[turn])
        await self.before_removal(authority, target, keep)
        with self.assertRaises(PermissionError):
            authority.erase(turn, authorized=False)
        self.assertEqual((await self.marker_counts(target.value))[1], initial)
        exclusion = authority.erase(turn, authorized=True)
        self.assertEqual(exclusion['affected'], self.expected_exclusions)
        self.assertFalse(exclusion['online_complete'])
        self.assertFalse(authority.allowed(turn))
        self.assertFalse(authority.allowed(related))
        self.assertTrue(authority.allowed(turn_key(self.scope.project, keep.document_id)))
        # The fixture owns one leaf and one document. Removing the document
        # alone does not entitle the caller to assume that the page is gone.
        self.assertTrue(await api.delete_page_node(bank, page['id'], **ctx))
        result = await api.delete_document(target.document_id, bank, **ctx)
        self.assertEqual((result['document_deleted'], result['memory_units_deleted']), (1, 1))
        self.assertEqual((await api.get_bank_stats(bank, **ctx))['total_documents'], 1)
        self.assertIsNone(await api.get_document(target.document_id, bank, **ctx))
        self.assertIsNone(await api.list_document_chunks(bank, target.document_id, **ctx))
        self.assertEqual(await self.db.fetchval('''SELECT count(*) FROM chunks
                             WHERE bank_id=$1 AND document_id=$2''', bank, target.document_id), 0)
        for key in (target.fact_id, observation['id']):
            self.assertIsNone(await api.get_memory_unit(bank, key, **ctx))
        self.assertIsNone(await api.get_page(bank, page['id'], **ctx))
        self.assertIsNone(await api.get_mental_model(bank, page['mental_model_id'], **ctx))
        self.assertIsNone(await api.get_mental_model_history(bank, page['mental_model_id'], **ctx))
        self.assertEqual(await self.db.fetchval('''SELECT count(*) FROM mental_model_history
                             WHERE bank_id=$1 AND mental_model_id=$2''', bank, page['mental_model_id']), 0)
        _, post_document = await self.marker_counts(target.value)
        self.assertEqual(post_document.get('async_operations'), 1)
        self.assertTrue(post_document.keys() <= {'async_operations', 'llm_requests'})
        for operation in (child['operation_id'], str(job['operation_id'])):
            self.assertTrue((await api.delete_operation(bank, operation, **ctx))['success'])
        remaining, _ = await self.observe(keep)
        self.assertEqual(remaining['source_memory_ids'], [keep.fact_id])
        self.assertEqual((await api.get_document(keep.document_id, bank, **ctx))['original_text'], keep.line)
        self.assertEqual((await api.get_page(bank, peer['id'], **ctx))['content'].strip(), keep.line)
        final, pages = await self.search('version')
        self.assertEqual(set(final), {remaining['id'], keep.fact_id})
        self.assertEqual(set(pages), {peer['id']})
        self.assertNotIn(target.value, repr((final, pages)))
        stream = stream_verified(self.ledger, cached, [target.line], self.sources, [target, keep])
        warning, = [part async for part in stream]
        self.assertNotIn(target.value, warning)
        self.assertIn('核验', warning)
        pending = await read_verified(self.ledger, self.sources, [target, keep], 'version')
        if self.ledger.excluded_source(target.source):
            self.assertEqual(pending['source_failures'], {})
        else:
            self.assertEqual(pending['source_failures'], {target.source: 'missing_document'})
        self.assertEqual(pending['injected'], [keep.source])
        self.assertNotIn(target.value, pending['context'])
        await api._llm_recorder.flush()
        count, after = await self.marker_counts(target.value)
        self.assertEqual(count, table_count)
        traces = await self.db.fetch('''SELECT operation, scope,
            CASE WHEN bank_id=$1 THEN 'target' WHEN bank_id IS NULL THEN 'unassigned'
                 WHEN bank_id='' THEN 'empty' ELSE 'other' END AS attribution, count(*) AS rows
            FROM llm_requests AS r WHERE strpos(to_jsonb(r)::text, $2)>0 GROUP BY 1,2,3 ORDER BY 1,2,3''',
                                     bank, target.value)
        self.assertEqual(sum(t['rows'] for t in traces), after.get('llm_requests', 0))
        # A trace is readable by request ID even if a document-filtered list
        # misses it. Count the full entries, never just the preview fields.
        listing = await api.list_llm_requests(bank, limit=100, **ctx)
        self.assertGreater(listing.total, 0)
        self.assertEqual(len(listing.items), listing.total)
        readable = 0
        for summary in listing.items:
            entry = await api.get_llm_request(bank, summary.id, **ctx)
            self.assertEqual(entry.bank_id, bank)
            if self.metadata:
                self.assertIsNone(entry.input)
                self.assertIsNone(entry.output)
            if target.value in entry.model_dump_json():
                readable += 1
        self.assertEqual(readable, sum(t['rows'] for t in traces if t['attribution'] == 'target'))
        if self.metadata:
            self.assertFalse(after, after)
        else:
            # Negative controls. These tests demonstrate real leftover text.
            # Their successful execution must NOT turn the erasure into a pass.
            self.assertEqual(set(after), {'llm_requests'})
            if self.linked:
                self.assertLess(after['llm_requests'], initial['llm_requests'])
        self.evidence.append(dict(scenario='M099', engine='1.4.1', providers='scripted',
                                  policy=self.profile, traceDeleteWithDocument=self.linked,
                                  traceRetentionDays=listing.retention_days,
                                  traceDetail='metadata' if self.metadata else 'full',
                                  readableResidualTraces=readable,
                                  residualTraceGroups=[dict(t) for t in traces],
                                  onlineMarkerAbsent=not after, stop=bool(after),
                                  tablesScanned=count, before=initial, afterDocumentAndPage=post_document,
                                  after=after, terminalJobsRemoved=2, retainedIndependent=True,
                                  cachedDeliveryBlocked=True, remainingDocuments=1,
                                  outside=['physical_media', 'external_services', 'ledger', 'backups',
                                           'attachments', 'other_processes', 'unattributed_copies']))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(OnlineErasure(name) for name in loader.getTestCaseNames(OnlineErasure)
                              if name.startswith('test_M099_'))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(OnlineErasure, __doc__)
