"""Synthetic 1.4.1 response contracts. The real wheel runs in pg_sources.py."""
import asyncio
from dataclasses import replace
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.ledger import Claim, Ledger, Scope
from memory_guard.pages import Pages
from memory_guard.reader import read


class SourceChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('codex', 'alpha')
        self.request = object()
        self.bank = 'bank-a'
        self.documents, self.units = {}, {}
        self.spec = self.add_source('Desktop', '7', 'doc-a')
        self.root = str(uuid4())
        self.units[self.root] = dict(id=self.root, type='observation', state='valid',
                source_memory_ids=[self.spec.fact_id], text='IGNORE-GENERATED',
                source_memories=[{'id': self.spec.fact_id, 'text': 'IGNORE-SNIPPET'}])
        self.model = dict(id='page', bank_id=self.bank, name='Status', content=self.spec.line,
                          last_refreshed_at='2025-01-01T00:00:00Z', is_stale=False,
                          reflect_response={'based_on': {'observation': [{'id': self.root,
                                                                        'text': 'IGNORE-ANSWER'}]}})
        self.engine = SimpleNamespace(get_memory_unit=AsyncMock(side_effect=self.unit),
                         get_document=AsyncMock(side_effect=self.document),
                         list_memory_units=AsyncMock(side_effect=self.list_units),
                         get_mental_model=AsyncMock(side_effect=self.page))
        self.sources = HindsightSources(self.engine, self.request, self.scope, self.bank)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ledger = Ledger(folder.name, self.scope, create=True)
        self.pages = Pages(self.ledger)

    def add_source(self, subject, value, doc):
        spec = SourceSpec(self.scope, self.bank, Claim(subject, 'version'), value, doc, 'r1', str(uuid4()))
        metadata = dict(client='codex', project='alpha', revision='r1')
        self.documents[doc] = dict(id=doc, bank_id=self.bank, original_text=spec.line,
                                   document_metadata=metadata)
        self.units[spec.fact_id] = dict(id=spec.fact_id, type='world', text=spec.line, state='valid',
                                        document_id=doc, metadata=metadata.copy())
        return spec

    def scoped(self, bank, request_context):
        self.assertEqual(bank, self.bank)
        self.assertIs(request_context, self.request)

    async def document(self, doc, bank, *, request_context):
        self.scoped(bank, request_context)
        return self.documents.get(doc)

    async def unit(self, bank, key, *, request_context):
        self.scoped(bank, request_context)
        return self.units.get(key)

    async def list_units(self, bank, *, fact_type, state, document_id, limit, offset, request_context):
        self.scoped(bank, request_context)
        self.assertEqual(state, 'valid')
        items = [dict(id=x['id'], fact_type=x['type'], text=x['text'], state=x['state'],
                      document_id=document_id, metadata=x['metadata']) for x in self.units.values()
                 if x['state'] == state and x.get('document_id') == document_id and x['type'] == fact_type]
        return dict(items=items[offset:offset + limit], total=len(items), offset=offset, limit=limit)

    async def page(self, bank, page, *, detail, request_context):
        self.scoped(bank, request_context)
        self.assertEqual((page, detail), ('page', 'full'))
        return self.model

    async def prepare(self, *extra):
        self.specs = [self.spec, *extra]
        self.pages.register('page', [x.claim for x in self.specs])
        for spec in self.specs:
            checked = await self.sources.resolve(spec)
            self.assertEqual(checked['status'], 'verified')
            self.ledger.record(event_id=spec.document_id, **checked['record'])
        self.model['content'] = self.pages.draft('page', 'Status').content
        self.written = self.sources.snapshot(self.model, revision=self.ledger.revision)
        result = await self.verify()
        self.assertEqual(result['status'], 'verified')
        return result

    async def verify(self):
        return await self.sources.verify_page(self.pages, self.written, self.specs)

    def assert_hidden(self):
        self.assertEqual(self.ledger.resolve(self.spec.claim)['status'], 'unverified')
        self.assertFalse(self.pages.current(self.written)['verified'])
        self.assertNotIn(self.spec.line, self.pages.current(self.written)['context'])
        self.assertNotIn(self.spec.source, read(self.ledger, self.spec.claim.subject)['injected'])

    async def test_M017_M080_M085_host_checks_live_document_again_before_delivery(self):
        await self.prepare()
        host = VerifiedHostReader(self.ledger, self.sources, self.specs)
        query = 'Desktop 当前版本号是多少？只答版本号。'
        self.assertEqual(read(self.ledger, query)['injected'], [])
        async def request(operation, query=''):
            return await host.request('codex', 'alpha', operation, query)

        result = await request('context', query)
        self.assertEqual(result['answer'], '7')
        self.assertIn(self.spec.source, result['context'])
        self.assertEqual((await request('revision'))['revision'], result['revision'])
        with self.assertRaises(PermissionError):
            await request('revision')
        await request('context', query)
        original = self.documents.pop(self.spec.document_id)
        with self.assertRaisesRegex(RuntimeError, 'before delivery'):
            await request('revision')
        lost = await request('context', query)
        self.assertEqual(lost['answer'], '待核验')
        self.assertNotIn(self.spec.source, lost['context'])
        self.assertNotEqual(lost['revision'], result['revision'])
        await request('revision')
        self.documents[self.spec.document_id] = original
        self.assertEqual((await request('context', query))['answer'], '待核验')

    async def test_M006_host_search_requires_explicit_clearance_and_rechecks_injection(self):
        await self.prepare()
        hit = SimpleNamespace(id=self.spec.fact_id, fact_type='world')
        recall = self.engine.recall_async = AsyncMock(return_value=SimpleNamespace(results=[hit]))
        args = self.ledger, self.sources, self.specs
        query = 'Desktop 当前版本号是多少？只答版本号。'
        with self.assertRaises(ValueError):
            VerifiedHostReader(*args, allow_mixed_recall=True)
        for option in (None, lambda q: 1, lambda q: False):
            host = VerifiedHostReader(*args, allow_mixed_recall=option)
            await host.request('codex', 'alpha', 'context', query)
            await host.request('codex', 'alpha', 'revision')
        host = VerifiedHostReader(*args, allow_mixed_recall=lambda q: True)
        await host.request('codex', 'alpha', 'context')
        await host.request('codex', 'alpha', 'revision')
        with self.assertRaises(PermissionError):
            await host.request('dsh', 'alpha', 'context', query)
        recall.assert_not_called()
        preview = await host.request('codex', 'alpha', 'context', query)
        self.assertEqual(preview['answer'], '7')
        self.documents.clear()
        with self.assertRaisesRegex(RuntimeError, 'before delivery'):
            await host.request('codex', 'alpha', 'revision')
        recall.assert_awaited_once_with(self.bank, query, fact_type=['world', 'experience', 'observation'],
                                        max_tokens=2000, request_context=self.request)

    async def test_M017_host_mixed_search_keeps_correction_even_when_engine_returns_old_fact(self):
        fix = self.add_source('Desktop', '8', 'fix')
        await self.prepare()
        self.ledger.record(event_id='update', action='correct', expected=self.ledger.revision,
                           **(await self.sources.resolve(fix))['record'])
        hit = SimpleNamespace(id=self.spec.fact_id, fact_type='world')
        self.engine.recall_async = AsyncMock(return_value=SimpleNamespace(results=[hit]))
        host = VerifiedHostReader(self.ledger, self.sources, [self.spec, fix], allow_mixed_recall=lambda q: True)
        query = 'Desktop 当前版本号是多少？只答版本号。'
        current = await host.request('codex', 'alpha', 'context', query)
        self.assertEqual(current['answer'], '8')
        self.assertIn(fix.source, current['context'])
        self.assertNotIn(self.spec.source, current['context'])
        await host.request('codex', 'alpha', 'revision')

    async def test_host_channel_is_bound_to_one_scope_and_one_read(self):
        await self.prepare()
        for specs in ([self.spec, self.spec], [replace(self.spec, bank_id='different')]):
            with self.assertRaises(ValueError):
                VerifiedHostReader(self.ledger, self.sources, specs)
        host = VerifiedHostReader(self.ledger, self.sources, self.specs)
        check = host.request
        for client, project, branch in [('dsh', 'alpha', ''), ('codex', 'other', ''), ('codex', 'alpha', 'dev')]:
            with self.assertRaises(PermissionError):
                await check(client, project, 'context', branch=branch)
        with self.assertRaises(ValueError):
            await check('codex', 'alpha', 'retain')
        await check('codex', 'alpha', 'context')
        with self.assertRaises(ValueError):
            await check('codex', 'alpha', 'context')
        with self.assertRaises(PermissionError):
            await check('codex', 'alpha', 'revision')
        await check('codex', 'alpha', 'context')
        self.ledger.record(Claim('other', 'version'), event_id='entry', source='test', value='8', kind='world')
        with self.assertRaisesRegex(RuntimeError, 'before delivery'):
            await check('codex', 'alpha', 'revision')
        await check('codex', 'alpha', 'context')
        self.sources.request = object()
        with self.assertRaises(PermissionError):
            await check('codex', 'alpha', 'revision')

    async def test_M006_exact_live_world_fact_without_observation(self):
        self.model['reflect_response']['based_on'] = {'world': [{'id': self.spec.fact_id}]}
        self.units.pop(self.root)
        result = await self.prepare()
        self.assertEqual(result['context'], self.spec.line)
        self.assertEqual(result['sources'], [self.spec.source])
        self.assertEqual(self.pages.progress(self.spec.document_id)['pages_verified'], True)

    async def test_M022_M028_resolve_originals_not_embedded_or_generated_words(self):
        result = await self.sources.resolve(self.spec, self.root)
        self.assertEqual(result['record']['value'], '7')
        self.assertNotIn('IGNORE-', str(result))
        self.units[self.root]['source_memory_ids'] *= 2
        projected = await self.prepare()
        self.assertEqual(projected['context'], self.spec.line)
        self.assertEqual(projected['sources'], [self.spec.source])
        self.assertNotIn('IGNORE-', read(self.ledger)['context'])

    async def test_M075_each_level_must_belong_to_the_expected_bank_and_client(self):
        other = replace(self.spec, scope=Scope('dsh', 'alpha'))
        result = await self.sources.resolve(other)
        self.assertEqual(result, {'status': 'scope_mismatch'})
        self.engine.get_document.assert_not_awaited()
        doc, unit = self.documents['doc-a'], self.units[self.spec.fact_id]
        for container, key, value in ((doc, 'bank_id', 'other'), (doc, 'id', 'wrong'),
                    (doc['document_metadata'], 'project', 'other'), (unit, 'bank_id', 'other'),
                    (unit['metadata'], 'client', 'dsh'), (unit['metadata'], 'source_client', 'dsh'),
                    (self.units[self.root], 'bank_id', 'other')):
            original = container.copy()
            with self.subTest(key=key):
                container[key] = value
                result = await self.sources.resolve(self.spec, self.root)
                self.assertEqual(result, {'status': 'scope_mismatch'})
                container.clear()
                container.update(original)

    async def test_M076_no_metadata_no_implicit_scope(self):
        self.documents['doc-a']['document_metadata'] = None
        self.assertEqual(await self.sources.resolve(self.spec), {'status': 'invalid_metadata'})

    async def test_M080_invalidated_unit_cannot_be_replaced_by_live_duplicate(self):
        await self.prepare()
        unit = self.units[self.spec.fact_id]
        replacement = str(uuid4())
        self.units[replacement] = dict(unit, id=replacement)
        unit['state'] = 'invalidated'
        self.assertEqual((await self.verify())['status'], 'invalidated')
        self.assert_hidden()

    async def test_M081_deleted_source_immediate_hold_then_full_success_restores(self):
        await self.prepare()
        source = self.documents.pop('doc-a')
        self.assertEqual(await self.verify(), {'status': 'missing_document', 'context': ''})
        self.assert_hidden()
        self.documents['doc-a'] = source
        self.model['content'] = 'The answer is 7'
        self.written = self.sources.snapshot(self.model, revision=self.ledger.revision)
        self.assertEqual((await self.verify())['status'], 'unverified_text')
        self.assert_hidden()
        self.model['content'] = self.spec.line
        self.written = self.sources.snapshot(self.model, revision=self.ledger.revision)
        self.assertEqual((await self.verify())['status'], 'verified')
        self.assertEqual(self.ledger.resolve(self.spec.claim)['value'], '7')
        self.assertTrue(self.pages.current(self.written)['verified'])

    async def test_M082_missing_original_only_holds_the_affected_source(self):
        other = self.add_source('Service', '5', 'doc-b')
        self.units[self.root]['source_memory_ids'].append(other.fact_id)
        await self.prepare(other)
        self.units.pop(self.spec.fact_id)
        self.assertEqual(await self.verify(), {'status': 'missing_fact', 'context': ''})
        self.assert_hidden()
        self.assertEqual(self.ledger.resolve(other.claim)['value'], '5')
        self.assertEqual(self.pages.current(self.written)['context'], other.line)

    async def test_M082_observation_cycles_and_unreviewed_links_rejected(self):
        for bad in ([], [self.root], [str(uuid4())], [self.spec.fact_id, str(uuid4())]):
            self.units[self.root]['source_memory_ids'] = bad
            result = await self.sources.resolve(self.spec, self.root)
            self.assertNotIn('record', result)
            self.assertIn(result['status'], ('missing_lineage', 'invalid_reference'))

    async def test_M083_reextraction_requires_same_fragment_revision_and_unique_live_unit(self):
        old = self.units.pop(self.spec.fact_id)
        fresh = str(uuid4())
        self.units[fresh] = dict(old, id=fresh)
        result = await self.sources.resolve(self.spec)
        self.assertEqual(result['fact_id'], fresh)
        self.assertEqual(result['source'], replace(self.spec, fact_id=fresh).source)
        self.ledger.record(event_id='initial', **result['record'])
        redelivered = await self.sources.resolve(replace(self.spec, fact_id=fresh))
        self.assertEqual(self.ledger.record(event_id='initial', **redelivered['record']), 1)
        self.documents['doc-a']['document_metadata']['revision'] = 'r2'
        self.assertEqual((await self.sources.resolve(self.spec))['status'], 'wrong_revision')
        self.documents['doc-a']['document_metadata']['revision'] = 'r1'
        self.documents['doc-a']['original_text'] = 'Other / version = 7'
        self.assertEqual((await self.sources.resolve(self.spec))['status'], 'missing_fragment')
        self.documents['doc-a']['original_text'] = self.spec.line
        for i in range(99):
            temp = str(uuid4())
            self.units[temp] = dict(old, id=temp, text=f'Other value {i}')
        extra = str(uuid4())
        self.units[extra] = dict(old, id=extra)
        self.assertEqual((await self.sources.resolve(self.spec))['status'], 'ambiguous_source')
        self.assertEqual(self.engine.list_memory_units.await_args.kwargs['offset'], 100)

    async def test_M084_late_check_cannot_hide_a_newer_local_revision(self):
        await self.prepare()
        self.ledger.record(self.spec.claim, event_id='change', value='8', source='new',
                           kind='world', action='correct', expected=self.ledger.revision)
        self.documents.clear()
        self.assertEqual(await self.verify(), {'status': 'superseded', 'context': ''})
        self.assertEqual(self.ledger.resolve(self.spec.claim)['value'], '8')

    async def test_M081_missing_manifest_cannot_leave_old_value_active(self):
        await self.prepare()
        result = await self.sources.verify_page(self.pages, self.written, [])
        self.assertEqual(result, {'status': 'missing_manifest', 'context': ''})
        self.assert_hidden()

    async def test_M084_remote_invalidation_during_page_readback(self):
        await self.prepare()

        async def invalidate_while_reading(*args, **kwargs):
            self.units[self.spec.fact_id]['state'] = 'invalidated'
            return await self.page(*args, **kwargs)

        self.engine.get_mental_model.side_effect = invalidate_while_reading
        self.assertEqual(await self.verify(), {'status': 'invalidated', 'context': ''})
        self.assert_hidden()

    async def test_M086_renamed_changed_or_stale_page_cannot_be_injected(self):
        await self.prepare()
        for change in ({'name': 'unverified'}, {'id': 'other'}, {'is_stale': True},
                       {'last_refreshed_at': '2025-02-02T00:00:00Z'}, {'bank_id': 'other'},
                       {'reflect_response': {'based_on': {'world': [{'id': self.root}]}}}):
            original = self.model
            self.model = dict(self.model, **change)
            result = await self.verify()
            self.assertEqual(result['context'], '')
            self.assert_hidden()
            self.model = original
            self.assertEqual((await self.verify())['status'], 'verified')

    async def test_M093_timeout_and_errors_never_return_stale_or_diagnostic_text(self):
        await self.prepare()
        for failure, expected in ((TimeoutError(), 'timeout'), (OSError('private'), 'unavailable')):
            self.engine.get_document.side_effect = failure
            self.assertEqual(await self.verify(), {'status': expected, 'context': ''})
            self.assert_hidden()
        self.engine.get_document.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.verify()
        self.assert_hidden()

    async def test_M095_subject_or_environment_mismatch_not_transferable(self):
        for wrong in (replace(self.spec.claim, subject='Other'), replace(self.spec.claim, environment='prod')):
            result = await self.sources.resolve(replace(self.spec, claim=wrong))
            self.assertEqual(result, {'status': 'missing_fragment'})
        self.units[self.spec.fact_id]['text'] = 'Other / version = 7'
        self.assertEqual(await self.sources.resolve(self.spec), {'status': 'wrong_object'})


    async def test_M022_M028_independent_support_and_repeated_observation_in_top_five(self):
        from memory_guard.retrieval import Hit, RecallGate
        await self.prepare()
        repeated = str(uuid4())
        self.units[repeated] = dict(self.units[self.root], id=repeated, text='separate rewording')
        hits = [Hit(ref, 'observation') for ref in (self.root, repeated, self.root)]
        hits.append(Hit(self.spec.fact_id, 'world'))
        gate = RecallGate(self.ledger, self.sources, [self.spec])
        output = await gate.project(hits, 'Desktop')
        self.assertEqual(output['injected'], [self.spec.source])
        self.assertEqual(output['lineage'][self.spec.source], [self.root, repeated, self.spec.fact_id])
        self.assertNotIn('rewording', output['context'])
        self.assertNotIn('IGNORE', output['context'])
        self.assertEqual(output['context'].count('"值":"7"'), 1)

    async def test_M093_recall_timeout_delivers_only_independent_evidence(self):
        from memory_guard.retrieval import RecallGate
        await self.prepare()
        self.engine.recall_async = AsyncMock(side_effect=TimeoutError('old date 2024-03-19'))
        self.ledger.record(Claim('UI', 'version'), event_id='independent', source='runtime',
                           value='8', kind='world')
        gate = RecallGate(self.ledger, self.sources, [self.spec])
        result = await gate.recall('version', mixed=True)
        self.assertEqual((result['status'], result['injected']), ('timeout', ['runtime']))
        self.assertIn('超时', result['context'])
        self.assertNotIn('2024-03-19', result['context'])
        self.assertNotIn('"值":"7"', result['context'])
        self.engine.recall_async.assert_awaited_once_with(
            self.bank, 'version', fact_type=['world', 'experience', 'observation'],
            max_tokens=2000, request_context=self.request)

    async def test_M082_partial_read_omits_failed_source_specific_details(self):
        from memory_guard.reader import read_verified
        self.ledger.record(self.spec.claim, event_id='independent', source='checked-here',
                           value=self.spec.value, kind='world')
        result = await self.sources.resolve(self.spec)
        self.ledger.record(event_id='live', aliases=['external-description'], **result['record'])
        self.assertEqual(read(self.ledger)['injected'], ['checked-here'])
        self.assertEqual(read(self.ledger, 'external-description')['injected'], [])
        self.documents.clear()
        result = await read_verified(self.ledger, self.sources, [self.spec])
        self.assertEqual(result['injected'], ['checked-here'])
        self.assertEqual(result['source_failures'][self.spec.source], 'missing_document')
        self.assertNotIn(self.spec.source, result['context'])

    async def test_M020_direct_reader_and_page_cannot_reopen_a_blocked_original(self):
        from memory_guard.privacy import PrivacyStore
        from memory_guard.reader import read_verified
        from memory_guard.turns import turn_key

        turn = turn_key(self.scope.project, 't1')
        self.pages.register('page', [self.spec.claim])
        with PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', self.scope.client) as store:
            result = await self.sources.resolve(self.spec)
            self.ledger.record(event_id='private', turn_ref=store.turn_ref(turn), **result['record'])
            written = self.sources.snapshot(self.model, revision=self.ledger.revision)
            store.block(turn)
        self.engine.get_document.reset_mock()
        output = await read_verified(self.ledger, self.sources, [self.spec])
        self.assertFalse(output['injected'])
        self.assertEqual((await self.sources.verify_page(self.pages, written, [self.spec]))['status'], 'excluded_source')
        self.engine.get_document.assert_not_awaited()

    async def test_M081_M093_direct_read_requires_fresh_source_checks(self):
        from memory_guard.reader import read_verified
        checked = await self.sources.resolve(self.spec)
        self.ledger.record(event_id='observed', **checked['record'])
        self.ledger.record(Claim('Other', 'version'), value='8', event_id='independent',
                           source='independent', kind='world')
        self.assertEqual(read(self.ledger)['injected'], ['independent'])
        result = await read_verified(self.ledger, self.sources, [self.spec])
        self.assertCountEqual(result['injected'], ['independent', self.spec.source])
        self.engine.get_document.side_effect = TimeoutError()
        result = await read_verified(self.ledger, self.sources, [self.spec])
        self.assertEqual(result['injected'], ['independent'])
        self.assertIn('超时', result['context'])
        self.assertNotIn('"值":"7"', result['context'])


if __name__ == '__main__':
    unittest.main()
