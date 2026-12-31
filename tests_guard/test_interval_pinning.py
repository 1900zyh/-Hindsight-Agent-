"""Exact historical originals after raw rank five, with an isolated ledger."""
from datetime import timezone
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.ledger import Claim, Ledger, Scope, instant
from memory_guard.retrieval import Hit
from memory_guard.verified_history import recall_decision


def day(number):
    return instant(f'2026-05-{number:02d}T00:00:00+00:00')


class IntervalPinning(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        scope = Scope('codex', 'fixture-history')
        self.claim = Claim('装箱衬垫', 'decision', branch='north')
        self.now = day(4)
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), scope, create=True, clock=lambda: self.now)
        self.documents, self.units, self.manifest = {}, {}, []
        self.engine = SimpleNamespace(
            get_document=AsyncMock(side_effect=lambda doc, *_a, **_kw: self.documents.get(doc)),
            get_memory_unit=AsyncMock(side_effect=lambda _bank, ref, **_kw: self.units.get(ref)),
            list_memory_units=AsyncMock(side_effect=self.list_units), recall_async=AsyncMock())
        self.sources = HindsightSources(self.engine, object(), scope, 'fixture-bank')
        self.past = await self.add(self.claim, '蜂窝纸板', 'record-past', day(1))
        self.new = await self.add(self.claim, '软木薄板', 'record-new', day(5), action='change')
        self.other = await self.add(Claim(self.claim.subject, 'decision', branch='south'),
                                    '泡沫塑料', 'record-other', day(1))
        self.now = day(7)
        self.observation = str(uuid4())
        self.units[self.observation] = dict(id=self.observation, type='observation', state='valid',
                                            source_memory_ids=[self.past.fact_id])
        self.top = [Hit(self.new.fact_id, 'world'), Hit(self.other.fact_id, 'world')] * 2
        self.top.append(Hit(self.other.fact_id, 'world'))
        self.rank([Hit(self.observation, 'observation'), Hit(self.past.fact_id, 'world')])
        for method in vars(self.engine).values():
            method.reset_mock()

    async def add(self, claim, value, doc, at, *, action='fact'):
        spec = SourceSpec(self.sources.scope, self.sources.bank, claim, value, doc, 'v1', str(uuid4()),
                          kind='decision')
        meta = dict(client=spec.scope.client, project=spec.scope.project, revision=spec.revision)
        self.documents[doc] = dict(id=doc, bank_id=spec.bank_id, original_text=spec.line, document_metadata=meta)
        self.units[spec.fact_id] = dict(id=spec.fact_id, type='world', text=spec.line, state='valid',
                                        document_id=doc, metadata=meta)
        original = await self.sources.resolve(spec)
        self.assertEqual(original['status'], 'verified')
        self.ledger.record(event_id=doc, action=action, effective=at, expected=self.ledger.revision,
                           **original['record'])
        self.manifest.append(spec)
        return spec

    def list_units(self, _bank, *, document_id, fact_type, offset, limit, state, request_context):
        rows = [r for r in self.units.values() if r.get('document_id') == document_id
                and (r['type'], r['state']) == (fact_type, state)]
        return dict(items=rows[offset:offset + limit], total=len(rows), offset=offset)

    def rank(self, tail):
        self.engine.recall_async.return_value = SimpleNamespace(results=self.top + tail)

    async def ask(self, **options):
        point = options.pop('when', day(3))
        return await recall_decision(self.ledger, self.sources, self.manifest,
                                     '5月3日装箱衬垫采用什么方案？只答方案名。', self.claim,
                                     when=point, branch='north', zone=timezone.utc, **options)

    def refused(self, snapshot):
        self.assertEqual(snapshot['injected'], [])
        self.assertNotIn(self.past.source, snapshot['context'])
        self.assertNotIn(self.past.value, snapshot['answer'])

    async def test_M088_exact_historical_original_does_not_change_top_five(self):
        result = await self.ask()
        self.assertEqual(result['raw_top5_ids'], [hit.id for hit in self.top])
        self.assertEqual(result['retrieved'], [])
        self.assertEqual(result['correction_ranks'], {})
        self.assertEqual(result['historical_ranks'], {self.past.source: 7})
        self.assertEqual(result['lineage'], {self.past.source: [self.past.fact_id]})
        self.assertEqual((result['answer'], result['injected']), (self.past.value, [self.past.source]))
        self.engine.recall_async.assert_awaited_once()
        self.assertEqual([c.args[0] for c in self.engine.get_document.await_args_list], [self.past.document_id] * 2)
        self.assertTrue(all(c.args[1] == self.past.fact_id for c in self.engine.get_memory_unit.await_args_list))

    async def test_M089_later_receipt_not_accepted_at_the_knowledge_cutoff(self):
        result = await self.ask(cutoff='当时')
        self.assertEqual(result['historical_ranks'], {})
        self.assertEqual(result['stage'], 'unverified')
        self.refused(result)
        self.engine.get_document.assert_not_awaited()
        # Once the requested time is after the verified receipt, it is eligible.
        known = await self.ask(when=day(4), cutoff='当时')
        self.assertEqual(known['injected'], [self.past.source])

    async def test_M088_tail_observation_and_wrong_branch_never_start_original_readback(self):
        self.rank([Hit(self.observation, 'observation'), Hit(self.other.fact_id, 'world')])
        result = await self.ask()
        self.assertEqual(result['historical_ranks'], {})
        self.assertEqual(result['stage'], 'not_retrieved')
        self.refused(result)
        self.engine.get_document.assert_not_awaited()
        self.engine.get_memory_unit.assert_not_awaited()
        self.rank([Hit(self.past.fact_id, 'world')])
        result = await self.ask(observations_only=True)
        self.refused(result)
        self.assertEqual(result['historical_ranks'], {})
        self.engine.get_document.assert_not_awaited()

    async def test_M088_multiple_historical_originals_are_not_resolved_by_tail_order(self):
        extra = await self.add(self.claim, self.past.value, 'record-support', day(1))
        self.engine.get_document.reset_mock()
        self.rank([Hit(extra.fact_id, 'world'), Hit(self.past.fact_id, 'world')])
        result = await self.ask()
        self.assertEqual(result['historical_ranks'], {})
        self.refused(result)
        self.engine.get_document.assert_not_awaited()

    async def test_M081_historical_tail_refuses_a_live_but_renumbered_original(self):
        ref = str(uuid4())
        self.units[ref] = {**self.units.pop(self.past.fact_id), 'id': ref}
        self.rank([Hit(ref, 'world'), Hit(self.past.fact_id, 'world')])
        result = await self.ask()
        self.assertEqual(result['historical_ranks'], {self.past.source: 7})
        self.assertEqual(result['failures'], ['source_changed'])
        self.assertEqual(result['stage'], 'not_injected')
        self.refused(result)

    async def test_M081_historical_tail_rechecks_exact_fact_before_projection(self):
        resolve = self.sources.resolve

        async def rekey(spec, *, reference=None):
            if reference is None:
                ref = str(uuid4())
                self.units[ref] = {**self.units.pop(self.past.fact_id), 'id': ref}
            return await resolve(spec, reference=reference)

        with patch.object(self.sources, 'resolve', side_effect=rekey) as check:
            result = await self.ask()
        self.assertEqual(check.await_count, 2)
        self.assertEqual(result['historical_ranks'], {self.past.source: 7})
        self.assertEqual(result['failures'], ['source_changed'])
        self.refused(result)
