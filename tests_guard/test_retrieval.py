"""Synthetic ranking, source checks and recovery. No model or network calls."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import SourceSpec
from memory_guard.privacy import PrivacyStore
from memory_guard.recovery import recover_project
from memory_guard.retrieval import Hit, RecallGate
from memory_guard.turns import turn_key


class RetrievalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.scope = Scope('codex', 'fixture')
        self.ledger = Ledger(self.root / 'authority', self.scope, create=True)
        self.privacy = self.ledger.directory.parent / 'privacy.sqlite3'
        self.specs, self.observations = [], {}
        self.engine = SimpleNamespace(recall_async=AsyncMock())
        self.sources = SimpleNamespace(scope=self.scope, bank='fixture', engine=self.engine,
                                       request=object(), resolve=AsyncMock(return_value={'status': 'verified'}),
                                       _unit=AsyncMock(side_effect=self.observations.get))

    def add(self, document, subject='client', value='48', *, action='fact', branch=''):
        claim = Claim(subject, 'limit', branch=branch)
        spec = SourceSpec(self.scope, self.sources.bank, claim, value, document, '1', str(uuid4()),
                          fragment=f'{subject} limit {value} (entry {len(self.specs)})')
        with PrivacyStore(self.privacy, self.scope.client) as store:
            key = turn_key(self.scope.project, document)
            store.guard(key, True)
            turn = store.turn_ref(key)
        self.ledger.record(claim, event_id=spec.fact_id, source=spec.source, value=value,
                           kind='world', action=action, expected=self.ledger.revision, turn_ref=turn)
        self.specs.append(spec)
        return spec

    def observation(self, *parents):
        ref = str(uuid4())
        self.observations[ref] = dict(type='observation', text='DO NOT INJECT',
                                      source_memory_ids=[spec.fact_id for spec in parents])
        return Hit(ref, 'observation')

    def block(self, document):
        with PrivacyStore(self.privacy, self.scope.client) as store:
            store.block(turn_key(self.scope.project, document))

    def gate(self):
        return RecallGate(self.ledger, self.sources, self.specs)

    def recall(self, *hits, query='client', **options):
        self.engine.recall_async.return_value = SimpleNamespace(results=[
            h if isinstance(h, Hit) else Hit(h.fact_id, h.fact_type) for h in hits])
        return self.gate().recall(query, mixed=True, **options)

    async def test_M022_many_restatements_fill_from_the_same_engine_response(self):
        original = self.add('reference')
        variants = [self.add('reference') for _ in range(5)]
        derived = self.observation(original, *variants)
        others = [self.add(f'other-{n}', f'other-{n}', 'unrelated') for n in range(5)]
        result = await self.recall(derived, *variants, original, *others, query='client 有几份独立来源？')
        self.engine.recall_async.assert_awaited_once()
        self.assertEqual(result['raw_top5_ids'], [derived.id, *[s.fact_id for s in variants[:4]]])
        self.assertEqual(result['dedup_source_ids'], [original.source, *[s.source for s in others[:4]]])
        self.assertEqual(result['source_lineage'][original.source],
                         [derived.id, *[s.fact_id for s in variants], original.fact_id])
        self.assertEqual(result['lineage'], {original.source: [derived.id, original.fact_id]})
        self.assertEqual(result['retrieved'], [original.source])
        self.assertEqual(result['injected'], [original.source])
        self.assertNotIn('unrelated', result['context'])
        self.assertNotIn('DO NOT INJECT', result['context'])
        self.assertEqual(json.loads(result['context'].splitlines()[-1])['独立原件数'], 1)
        self.assertEqual(self.sources.resolve.await_count, 5)

    async def test_M022_M082_failed_lookup_costs_no_slot_and_other_documents_remain_independent(self):
        missing, first, second = [self.add(doc) for doc in ('missing', 'first', 'second')]
        others = [self.add(f'other-{n}', f'other-{n}') for n in range(3)]
        self.sources.resolve.side_effect = lambda s: {'status': 'missing_document' if s == missing else 'verified'}
        result = await self.recall(missing, first, self.observation(first, second), second, *others,
                                   query='client 有几份独立证据？')
        self.assertEqual(result['status'], 'partial')
        self.assertEqual(result['source_failures'], {missing.source: 'missing_document'})
        self.assertEqual(result['dedup_source_ids'], [s.source for s in (first, second, *others)])
        self.assertCountEqual(result['injected'], [first.source, second.source])
        self.assertEqual(json.loads(result['context'].splitlines()[-1])['独立原件数'], 2)
        self.assertNotIn(missing.source, result['context'])

    async def test_M022_distinct_claims_in_one_document_remain_searchable(self):
        first, second = self.add('doc', 'sibling'), self.add('doc')
        result = await self.recall(first, second)
        self.assertEqual(result['dedup_source_ids'], [first.source])
        self.assertEqual(result['injected'], [second.source])
        self.assertEqual(result['lineage'], {second.source: [second.fact_id]})

    async def test_M022_trace_separates_ranked_retrieved_and_injected_under_tight_budget(self):
        first = self.add('doc')
        result = await self.recall(*([first] * 60), self.add('other', 'other'), budget=5)
        self.assertEqual(result['raw_top5_ids'], [first.fact_id] * 5)
        self.assertEqual(len(result['dedup_source_ids']), 2)
        self.assertEqual(result['retrieved'], [first.source])
        self.assertEqual(result['injected'], [])
        self.assertFalse(result['lineage'])
        self.assertLessEqual(len(result['context'].encode()), 5)

    async def test_M017_M081_M087_missing_amendment_after_restore_never_revives_the_old_source(self):
        old = self.add('first', value='6')
        stale = self.observation(old)
        backup = self.root / 'before.sqlite3'
        self.ledger.backup(backup)
        fixed = self.add('fix', value='7', action='correct')
        home = self.root / 'restored'
        self.ledger = recover_project(self.ledger, backup, home, expected=2)
        self.privacy = self.ledger.directory.parent / 'privacy.sqlite3'
        result = await self.recall(stale, old)
        self.assertEqual(result['injected'], [fixed.source])
        self.assertEqual(result['amendments'], [fixed.source])
        self.assertEqual(result['dedup_source_ids'], [])
        self.assertEqual(result['lineage'], {})
        self.sources.resolve.assert_awaited_once_with(fixed)
        self.sources.resolve.reset_mock()
        self.sources.resolve.return_value = {'status': 'missing_document'}
        for overlay, hits in ((True, [stale, old]), (True, [fixed]), (False, [old, stale]), (True, [])):
            self.ledger = Ledger(home, self.scope)
            current = await self.recall(*hits, overlay=overlay)
            self.assertEqual(current['injected'], [])
            self.assertEqual(current['retrieved'], [])
            self.assertEqual(current['dedup_source_ids'], [])
            self.assertEqual(current['lineage'], {})
            row = json.loads(current['context'].splitlines()[-1])
            self.assertEqual(row['状态'], '待核验')
            self.assertNotIn('值', row)
        self.sources.resolve.assert_awaited_once_with(fixed)

    async def test_M020_exclusion_prevents_source_reads_even_with_an_old_observation(self):
        old = self.add('first', value='6')
        fixed = self.add('fix', value='7', action='correct')
        self.block('fix')
        result = await self.recall(old, fixed, self.observation(fixed), Hit(fixed.fact_id, 'observation'))
        self.assertEqual(result['injected'], [])
        self.assertEqual(result['amendments'], [])
        self.assertFalse(result['source_lineage'])
        self.sources.resolve.assert_not_awaited()
        self.sources._unit.assert_not_awaited()
        allowed = self.add('allowed', 'public')
        result = await self.recall(fixed, self.observation(fixed, allowed), query='limit')
        self.assertEqual(result['injected'], [allowed.source])
        self.sources.resolve.assert_awaited_once_with(allowed)
        self.assertNotIn(fixed.source, result['context'])

    async def test_M020_an_exclusion_during_the_first_lookup_stops_the_next_one(self):
        first = self.add('first')
        later = self.add('later', 'service')

        def change_policy(spec):
            self.block('later')
            return {'status': 'verified'}

        self.sources.resolve.side_effect = change_policy
        result = await self.recall(first, later, query='limit')
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['injected'], [])
        self.assertNotIn(later.source, result['context'])
        self.sources.resolve.assert_awaited_once_with(first)

    async def test_M064_another_branch_is_not_rechecked_as_an_unknown_new_extraction(self):
        private = self.add('not-shared', 'sibling', branch='dev')
        public = self.add('public')
        result = await self.recall(private, public, query='limit')
        self.assertEqual(result['injected'], [public.source])
        self.sources.resolve.assert_awaited_once_with(public)
        self.sources._unit.assert_not_awaited()
