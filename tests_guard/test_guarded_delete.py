"""Synthetic engine responses. Real local ledger, exclusions and ownership checks."""
from dataclasses import asdict, replace
import json
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard import guarded_delete
from memory_guard.guarded_delete import DeletePlan, apply_delete, review_delete, review_remaining
from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.ledger import fingerprint
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import turn_key


class GuardedDelete(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mode = self.enterContext(patch('memory_guard.guarded_delete.trace_mode', return_value='metadata'))
        self.linked = self.enterContext(patch('memory_guard.guarded_delete._linked', return_value=False))
        self.home = self.enterContext(TemporaryDirectory())
        scope = Scope('dsh', 'temporary')
        self.ledger = Ledger(self.home, scope, create=True)
        self.privacy = self.enterContext(PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', scope.client))
        self.key = turn_key(scope.project, 'live-turn')
        self.derived = turn_key(scope.project, 'page')
        self.privacy.guard(self.key, 'value')
        self.privacy.guard(self.derived, 'page', sources=[self.key])
        fid, oid, peer, self.parent, self.child = (str(uuid4()) for _ in range(5))
        self.spec = spec = SourceSpec(scope, 'copy', Claim('protocol', 'version'), 'SYNTHETIC-DROP',
                                      'hash-derived-id', 'r3', fid)
        metadata = dict(project=scope.project, client=scope.client, revision=spec.revision)
        doc = dict(id=spec.document_id, bank_id='copy', original_text=spec.line,
                   document_metadata=metadata, memory_unit_count=1)
        chunks = dict(total=1, offset=0, items=[dict(bank_id='copy', document_id=spec.document_id,
                                                   chunk_text=spec.line)])
        fact = dict(id=fid, document_id=spec.document_id, state='valid', type='world',
                    text=spec.line, metadata=metadata)
        self.sibling = dict(id=peer, document_id='independent', state='valid', type='world',
                            text='SYNTHETIC-KEEP', metadata=metadata)
        observation = dict(id=oid, type='observation', text='Combined', source_memory_ids=[fid, peer], state='valid')
        self.units = {fid: fact, oid: observation, peer: self.sibling}
        self.node = dict(bank_id='copy', id='page', parent_id=None, kind='page', managed=False,
                         mental_model_id='model')
        self.nodes = [self.node]
        model = dict(id='model', bank_id='copy', is_page=True, content=spec.line,
                     reflect_response=dict(based_on=dict(world=[dict(id=fid)])))
        self.model_history = [dict(previous_content=spec.line, previous_reflect_response=None)]
        common = dict(status='completed', document_id=spec.document_id, items_count=1, completed_at='yesterday')
        parent = dict(**common, operation_id=self.parent, operation_type='batch_retain', task_payload=None,
                      child_operations=[dict(operation_id=self.child, status='completed', items_count=1)],
                      result_metadata=dict(document_id=spec.document_id, items_count=1, is_parent=True))
        self.content = dict(document_id=spec.document_id, content=spec.line, metadata=metadata,
                            force_reextract=True, update_mode='replace')
        body = dict(type='batch_retain', contents=[self.content], operation_id=self.child, bank_id='copy')
        child = dict(**common, operation_id=self.child, operation_type='retain', task_payload=body,
                     result_metadata=dict(document_id=spec.document_id, document_ids=[spec.document_id],
                                          items_count=1, parent_operation_id=self.parent))
        self.jobs = {self.parent: parent, self.child: child}
        self.deleted = []
        self.banks = dict(total=1, banks=[dict(bank_id='copy', created_at='today')])
        self.engine = engine = SimpleNamespace(
            _llm_recorder=SimpleNamespace(flush=AsyncMock(), _buffer_lock=Lock(), _buffer=[], _flush_scheduled=False,
                                          _writes=SimpleNamespace(drain=AsyncMock(), in_flight=Mock(return_value=False))),
            list_banks=AsyncMock(return_value=self.banks), get_document=AsyncMock(return_value=doc),
            list_document_chunks=AsyncMock(return_value=chunks), attachments_for_documents=AsyncMock(return_value={}),
            get_memory_unit=AsyncMock(side_effect=lambda bank, ref, **kw: self.units.get(ref)),
            list_memory_units=AsyncMock(side_effect=self.lookup),
            list_page_nodes=AsyncMock(return_value=self.nodes), get_page=AsyncMock(return_value=dict(self.node, content=spec.line)),
            get_mental_model=AsyncMock(return_value=model), get_mental_model_history=AsyncMock(return_value=self.model_history),
            list_operations=AsyncMock(side_effect=lambda *a, **kw: dict(total=len(self.jobs), operations=list(self.jobs.values()))),
            get_operation_status=AsyncMock(side_effect=lambda bank, key, **kw: self.jobs.get(
                key, dict(status='not_found', operation_id=key))),
            get_document_history=AsyncMock(side_effect=self.history),
            delete_page_node=AsyncMock(side_effect=self.remove), delete_operation=AsyncMock(side_effect=self.remove),
            delete_document=AsyncMock(side_effect=self.remove))
        self.sources = HindsightSources(engine, object(), scope, 'copy')
        self.args = self.ledger, self.sources, self.privacy, spec, 'live-turn'
        verified = await self.sources.resolve(spec)
        self.ledger.record(event_id='doc', turn_ref=self.privacy.turn_ref(self.key), **verified['record'])
        self.params = dict(page_id='page', operation_id=self.parent, observation_ids=[oid], offline=True)
        self.plan = await review_delete(*self.args, **self.params)
        self.approval = fingerprint(asdict(self.plan))

    def lookup(self, bank, *, fact_type, **args):
        items = [v for v in self.units.values() if v['type'] == fact_type
                 and v.get('document_id') == args.get('document_id')]
        return dict(items=items, total=len(items), offset=0)

    def history(self, bank, document, **kwargs):
        items = [SimpleNamespace(operation_id=self.child, kind='reprocess')] if self.child in self.jobs else []
        return SimpleNamespace(document_id=document, items=items, total=len(items))

    def remove(self, bank, key, *, request_context):
        if bank == self.spec.document_id:
            bank, key = key, bank
        self.assertEqual(bank, self.sources.bank)
        self.assertIs(request_context, self.sources.request)
        self.assertFalse(self.privacy.allowed(self.key) or self.privacy.allowed(self.derived))
        self.deleted.append(key)
        if key == 'page':
            self.nodes.clear()
            for func in (self.engine.get_page, self.engine.get_mental_model, self.engine.get_mental_model_history):
                func.return_value = None
            return True
        if key == self.spec.document_id:
            self.engine.get_document.return_value = None
            self.engine.list_document_chunks.return_value = None
            self.units = {self.sibling['id']: self.sibling}
            return dict(document_deleted=1, memory_units_deleted=1)
        del self.jobs[key]
        return dict(operation_id=key, success=True)

    async def apply(self):
        return await apply_delete(*self.args, self.plan, approved=self.approval, offline=True)

    def attach_traces(self):
        self.linked.return_value = True
        self.traces = {}
        for meta in ({'document_id': self.spec.document_id, 'memory_ids': [self.spec.fact_id]},
                     {'source_memory_ids': [self.spec.fact_id]}):
            key = str(uuid4())
            self.traces[key] = dict(id=key, bank_id='copy', metadata=meta, scope='embedding_document',
                                    input={'texts': [self.spec.line]}, output=None, error=None)

        def listing(bank, *, document_id=None, memory_id=None, **kw):
            self.assertIsNot(bool(document_id), bool(memory_id))
            self.assertIs(kw['group'], False)
            items = []
            for key, row in self.traces.items():
                meta = row['metadata']
                if (document_id and meta.get('document_id') == document_id or
                        memory_id and any(memory_id in meta.get(k, []) for k in ('memory_ids', 'source_memory_ids'))):
                    items.append(SimpleNamespace(id=key, bank_id=bank))
            return SimpleNamespace(items=items, total=len(items), offset=0, bank_id=bank)

        def detail(bank, key, **kw):
            if key in self.traces:
                row = self.traces[key]
                return SimpleNamespace(**row, model_dump=lambda mode: dict(row))

        self.engine.list_llm_requests = AsyncMock(side_effect=listing)
        self.engine.get_llm_request = AsyncMock(side_effect=detail)

    async def test_M099_document_and_memory_cascades_are_deduplicated_and_rechecked(self):
        self.attach_traces()
        self.assertEqual((await self.apply())['status'], 'review')  # flag changed
        self.plan = await review_delete(*self.args, **self.params)
        self.assertIs(self.plan.linked, True)
        self.assertEqual([r[0] for r in self.plan.cascade], sorted(self.traces))
        self.assertEqual(self.plan, DeletePlan.from_receipt(json.loads(json.dumps(asdict(self.plan)))))
        self.assertNotIn(self.spec.value, str(self.plan))
        self.approval = fingerprint(asdict(self.plan))
        row = next(iter(self.traces.values()))
        with patch.dict(row, total_tokens=42):
            self.assertEqual((await self.apply())['status'], 'review')
        self.linked.return_value = False
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertFalse(self.deleted)
        self.assertTrue(self.privacy.allowed(self.key))
        self.linked.return_value = True
        # Simulate an engine that claims success but leaves the linked rows.
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertEqual(self.deleted, ['page', self.spec.document_id])
        self.traces.clear()
        self.assertEqual((await self.apply())['confirmed_changes'], 2)

    async def test_M099_wait_for_memory_links_before_review_or_dispatch(self):
        self.attach_traces()
        recorder = self.engine._llm_recorder
        events = []
        recorder.flush.side_effect = lambda: events.append('ordinary')
        row = next(iter(self.traces.values()))

        async def drain(key):
            events.append(key)
            row['total_tokens'] = len(events)

        recorder._writes.drain.side_effect = drain
        self.plan = await review_delete(*self.args, **self.params)
        self.assertEqual(events, ['ordinary', 'memory_ids'])
        self.assertEqual(dict(self.plan.cascade)[row['id']], fingerprint(row))
        self.approval = fingerprint(asdict(self.plan))
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertEqual(events, ['ordinary', 'memory_ids'] * 2)
        self.assertFalse(self.deleted)
        self.assertTrue(self.privacy.allowed(self.key))

    async def test_M099_unsettled_writes_reject_even_without_cascade(self):
        recorder = self.engine._llm_recorder
        for obj, attr, value in ((recorder, '_buffer', [object()]), (recorder, '_buffer', None),
                                 (recorder, '_flush_scheduled', True), (recorder, '_flush_scheduled', 0),
                                 (recorder._writes, 'in_flight', lambda: True),
                                 (recorder._writes, 'in_flight', lambda: 0),
                                 (recorder._writes, 'drain', AsyncMock(side_effect=RuntimeError('not drained')))):
            with self.subTest(field=attr), patch.object(obj, attr, value):
                with self.assertRaisesRegex(ValueError, 'unable to verify deletion scope'):
                    await review_delete(*self.args, **self.params)
                self.assertEqual((await self.apply())['status'], 'review')
                self.assertFalse(self.deleted)
                self.assertTrue(self.privacy.allowed(self.key))

    async def test_M099_writer_resumed_during_inventory_stops_before_exclusion(self):
        recorder = self.engine._llm_recorder

        def late_write(*args, **kwargs):
            recorder._buffer.append(object())
            return self.history(*args, **kwargs)

        self.engine.get_document_history.side_effect = late_write
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertTrue(recorder._buffer)
        self.assertFalse(self.deleted)
        self.assertTrue(self.privacy.allowed(self.key))

    async def test_M099_mixed_or_unverified_cascade_cannot_be_approved(self):
        self.attach_traces()
        row = next(iter(self.traces.values()))
        for replacement in (dict(input={'texts': [self.spec.line, 'another']}),
                            dict(input={'texts': [self.spec.line + '. other / version = keep.']}),
                            dict(metadata=dict(row['metadata'], source_memory_ids=[self.sibling['id']])),
                            dict(metadata=dict(row['metadata'], document_id='other')),
                            dict(scope='generation'), dict(output='unrelated'), dict(bank_id='other')):
            with self.subTest(fields=list(replacement)), patch.dict(row, replacement), self.assertRaises(ValueError):
                await review_delete(*self.args, **self.params)
        invalid = SimpleNamespace(items=[], total=1, offset=0, bank_id='copy')
        with patch.object(self.engine, 'list_llm_requests', AsyncMock(return_value=invalid)), self.assertRaises(ValueError):
            await review_delete(*self.args, **self.params)
        self.assertFalse(self.deleted)
        self.assertTrue(self.privacy.allowed(self.key))

    async def test_M099_verify_every_step_and_retry(self):
        self.assertNotIn(self.spec.value, str(self.plan))
        self.assertTrue(self.privacy.allowed(self.key))
        first = await self.apply()
        self.assertEqual(first['status'], 'verified')
        self.assertTrue(first['requires_independent_scan'])
        self.assertEqual((first['confirmed_changes'], first['preserved_sources']), (4, 1))
        self.assertEqual((await self.apply())['already_absent'], 4)
        self.assertEqual(self.deleted, ['page', self.spec.document_id, self.parent, self.child])

    async def test_M099_recovery_can_review_with_previous_exclusions(self):
        self.privacy.block(self.key)
        self.assertEqual(await review_delete(*self.args, **self.params), self.plan)
        self.assertEqual((await self.apply())['status'], 'verified')

    async def test_M099_empty_job_scope_must_be_proved_and_cannot_hide_a_payload(self):
        options = dict(self.params, operation_id=None)
        with self.assertRaises(ValueError):
            await review_delete(*self.args, **options)
        self.assertTrue(self.privacy.allowed(self.key))
        original = dict(self.jobs)
        self.jobs.clear()
        self.plan = await review_delete(*self.args, **options)
        self.approval = fingerprint(asdict(self.plan))
        self.jobs.update(original)
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertFalse(self.deleted)
        self.assertTrue(self.privacy.allowed(self.key))
        self.jobs.clear()
        self.assertEqual((await self.apply())['confirmed_changes'], 2)
        self.assertEqual((await self.apply())['already_absent'], 2)
        self.assertEqual(self.deleted, ['page', self.spec.document_id])
        self.engine.delete_operation.assert_not_awaited()

    async def test_M099_approval_covers_the_exact_stopped_copy(self):
        for plan, approval, offline in ((self.plan, False, True), (self.plan, self.approval, 1),
                                        (replace(self.plan, child=self.parent), self.approval, True)):
            with self.assertRaises(PermissionError):
                await apply_delete(*self.args, plan, offline=offline, approved=approval)
        self.mode.return_value = None
        with self.assertRaises(ValueError):
            await review_delete(*self.args, **self.params)
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_scope_mismatch_or_changed_review_requires_new_approval(self):
        for spec, turn in ((replace(self.spec, bank_id='other'), 'live-turn'),
                           (replace(self.spec, scope=Scope('codex', 'temporary')), 'live-turn'),
                           (replace(self.spec, revision='r4'), 'live-turn'), (self.spec, 'another')):
            with self.assertRaises(ValueError):
                await review_delete(*self.args[:3], spec, turn, **self.params)
        self.privacy.guard(turn_key('temporary', 'new'), 'new', sources=[self.key])
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_late_edit_or_mixed_history_stops_before_any_deletion(self):
        for target, key, value in ((self.content, 'content', 'other'), (self.content, 'force_reextract', False),
                                   (self.node, 'parent_id', 'page'), (self.banks, 'total', 2),
                                   (self.model_history[0], 'previous_content', 'independent source'),
                                   (self.jobs[self.child], 'status', 'pending'),
                                   (self.engine.get_document.return_value, 'memory_unit_count', 2)):
            with self.subTest(field=key), patch.dict(target, {key: value}):
                self.assertEqual((await self.apply())['status'], 'review')
                with self.assertRaises(ValueError):
                    await review_delete(*self.args, **self.params)
        with self.assertRaises(ValueError):
            await review_delete(*self.args, **dict(self.params, observation_ids=[]))
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_no_unrelated_archive_or_mixed_page_cascade(self):
        with patch.dict(self.jobs[self.parent]['result_metadata'], storage_key='separate-archive'):
            with self.assertRaises(ValueError):
                await review_delete(*self.args, **self.params)
        self.privacy.guard(self.derived, 'mixed', sources=[turn_key('temporary', 'sibling')])
        with self.assertRaises(ValueError):
            await review_delete(*self.args, **self.params)
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_source_session_replacement_requires_a_new_review(self):
        reopened = HindsightSources(self.engine, self.sources.request, self.sources.scope, self.sources.bank)
        args = self.ledger, reopened, self.privacy, self.spec, 'live-turn'
        plan = await review_delete(*args, **self.params)
        self.assertNotEqual(plan.binding, self.plan.binding)
        result = await apply_delete(*args, self.plan, approved=self.approval, offline=True)
        self.assertEqual(result['status'], 'review')
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_new_parent_of_an_existing_descendant_requires_review(self):
        second = turn_key(self.spec.scope.project, 'combined')
        self.privacy.guard(second, 'combined', sources=[self.key])
        self.plan = await review_delete(*self.args, **self.params)
        self.approval = fingerprint(asdict(self.plan))
        self.privacy.guard(second, 'amended', sources=[turn_key(self.spec.scope.project, 'other')])
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_new_manual_preference_not_in_approved_inventory(self):
        self.privacy.manual('layout', 'small', turn_id=self.derived)
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertEqual(self.privacy.preferences(), {'layout': 'small'})
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_changed_preference_evidence_cannot_be_removed(self):
        source = dict(turn_id=self.key, project_id='temporary', verified=True, explicit=True, cross_project=True)
        self.privacy.observe('layout', 'wide', original='Use wide columns', **source)
        self.plan = await review_delete(*self.args, **self.params)
        self.approval = fingerprint(asdict(self.plan))
        self.privacy.observe('layout', 'wide', original='Use wide columns everywhere', source_version='2', **source)
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertEqual(self.privacy.preferences(), {'layout': 'wide'})
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_final_comparison_is_inside_the_exclusion_transaction(self):
        reserve = guarded_delete._reserve

        def changed(*a, **kw):
            self.privacy.manual('layout', 'small', turn_id=self.key)
            reserve(*a, **kw)

        with patch.object(guarded_delete, '_reserve', side_effect=changed) as invoked:
            self.assertEqual((await self.apply())['status'], 'review')
            invoked.assert_called_once()
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertEqual(self.privacy.preferences(), {'layout': 'small'})
        self.assertFalse(self.deleted)

    async def test_M099_complete_journal_requires_fresh_approval_after_each_restore(self):
        funcs = (self.engine.get_page, self.engine.get_mental_model, self.engine.get_mental_model_history,
                 self.engine.get_document, self.engine.list_document_chunks)
        snapshot = [fn.return_value for fn in funcs]
        jobs, units = dict(self.jobs), dict(self.units)
        initial = self.plan
        self.privacy.manual('layout', 'wide', turn_id=self.key)
        self.plan = await review_delete(*self.args, **self.params)
        self.approval = fingerprint(asdict(self.plan))
        self.assertEqual((await self.apply())['confirmed_changes'], 4)
        reopened = HindsightSources(self.engine, object(), self.spec.scope, self.sources.bank)
        with self.assertRaises(ValueError):
            await review_remaining(self.ledger, reopened, *self.args[2:], self.plan, offline=True)
        for pos in range(2):
            self.nodes.append(self.node)
            self.units, self.jobs = dict(units), dict(jobs)
            for fn, value in zip(funcs, snapshot, strict=True):
                fn.return_value = value
            for old in (initial, self.plan):
                result = await apply_delete(*self.args, old, approved=fingerprint(asdict(old)), offline=True)
                self.assertEqual(result['status'], 'review')
                self.assertEqual(len(self.deleted), 4 * (pos + 1))
            fresh = await review_delete(*self.args, **self.params)
            self.assertTrue(fresh.completed)
            self.assertNotEqual(fresh, self.plan)
            self.plan, self.approval = fresh, fingerprint(asdict(fresh))
            self.assertEqual((await self.apply())['confirmed_changes'], 4)

    async def test_M099_replaced_request_cannot_borrow_the_previous_session(self):
        original = self.sources.request
        self.sources.request = object()
        self.assertEqual((await self.apply())['status'], 'review')
        self.sources.request = original
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertTrue(self.privacy.allowed(self.key))
        self.assertFalse(self.deleted)

    async def test_M099_reopen_and_reapprove_only_the_unfinished_suffix(self):
        def lost(*a, **kw):
            self.remove(*a, **kw)
            raise TimeoutError()
        self.engine.delete_document.side_effect = lost
        self.assertEqual((await self.apply())['status'], 'review')
        saved = DeletePlan.from_receipt(json.loads(json.dumps(asdict(self.plan))))
        self.privacy.close()
        self.ledger = Ledger(self.home, self.spec.scope)
        self.privacy = self.enterContext(PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', 'dsh'))
        self.sources = HindsightSources(self.engine, object(), self.spec.scope, 'copy')
        self.args = self.ledger, self.sources, self.privacy, self.spec, 'live-turn'
        self.assertEqual((await self.apply())['status'], 'review')
        with self.assertRaises(PermissionError):
            await review_remaining(*self.args, saved)
        with self.assertRaises(ValueError):
            await review_remaining(*self.args, replace(saved, start=2), offline=True)
        with patch.dict(self.banks['banks'][0], created_at='tomorrow'), self.assertRaises(ValueError):
            await review_remaining(*self.args, saved, offline=True)
        with patch.dict(self.content, content='changed'), self.assertRaises(ValueError):
            await review_remaining(*self.args, saved, offline=True)
        self.plan = await review_remaining(*self.args, saved, offline=True)
        self.assertEqual((self.plan.start, self.plan.previous), (2, self.approval))
        with self.assertRaises(PermissionError):
            await self.apply()
        self.assertEqual(self.deleted, ['page', self.spec.document_id])
        self.approval = fingerprint(asdict(self.plan))
        self.assertEqual((await self.apply())['confirmed_changes'], 2)
        self.assertEqual(self.deleted, ['page', self.spec.document_id, self.parent, self.child])

    async def test_M099_lost_receipt_after_document_commit(self):
        def lost(*a, **kw):
            self.remove(*a, **kw)
            raise TimeoutError(self.spec.value)
        self.engine.delete_document.side_effect = lost
        result = await self.apply()
        self.assertEqual(result['status'], 'review')
        self.assertNotIn(self.spec.value, str(result))
        self.assertFalse(self.privacy.allowed(self.key))
        self.assertEqual((await self.apply())['confirmed_changes'], 2)
        self.assertEqual(self.deleted, ['page', self.spec.document_id, self.parent, self.child])

    async def test_M099_false_receipt_or_failed_readback_cannot_advance(self):
        for result in (False, True, 1, None):
            self.engine.delete_page_node.side_effect = None
            self.engine.delete_page_node.return_value = result
            self.assertEqual((await self.apply())['status'], 'review')
            self.assertFalse(self.privacy.allowed(self.key))
        self.engine.delete_document.assert_not_awaited()
        self.engine.delete_operation.assert_not_awaited()

    async def test_M099_child_job_cannot_change_during_deletion(self):
        def changed(*a, **kw):
            result = self.remove(*a, **kw)
            self.content['content'] = 'unrelated'
            return result
        self.engine.delete_page_node.side_effect = changed
        self.assertEqual((await self.apply())['status'], 'review')
        self.assertEqual(self.deleted, ['page'])
        self.assertFalse(self.privacy.allowed(self.key))

    async def test_M099_after_page_delete_unknown_job_loss_cannot_be_skipped(self):
        self.privacy.block(self.key)
        self.remove('copy', 'page', request_context=self.sources.request)
        del self.jobs[self.parent]
        self.assertEqual((await self.apply())['status'], 'review')
        self.engine.delete_document.assert_not_awaited()
