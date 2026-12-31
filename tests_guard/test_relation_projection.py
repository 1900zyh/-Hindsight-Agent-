"""Alias and direct decision evidence, always scoped to a temporary ledger."""
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.hindsight import SourceSpec
from memory_guard.reader import _MISSING_FORMAT, read, read_verified, search, stream_verified


class RelationProjection(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('codex', 'projection')
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: 100)
        self.anchor = Claim('海报排版', 'decision')
        self.target = Claim('印刷用纸', 'decision')
        self.query = '与当前海报排版配套的印刷用纸是什么？'

    def save(self, claim, value, *, source=None, **options):
        uid = 'entry-' + str(self.ledger.revision + 1)
        self.ledger.record(claim, event_id=uid, source=source or 'ref-' + uid,
                           value=value, kind='decision' if value else 'user',
                           expected=self.ledger.revision, **options)

    def records(self, query, **options):
        context = read(self.ledger, query, **options)['context']
        return [json.loads(line) for line in context.splitlines() if line.startswith('{')]

    def test_complete_alias_never_publishes_unmatched_names(self):
        self.save(self.anchor, '横向', aliases=['展览海报', 'BIRD', '内部简称'])
        for query, alias in [('设计图上的展览海报现在选什么？', '展览海报'), ('bird 选哪个？', 'BIRD')]:
            record, = self.records(query)
            self.assertEqual(record['匹配别名'], [alias])
            self.assertNotIn('内部简称', str(record))
        for query in ('', '海报排版', '展览海报后台', '新展览海报', 'Bird-10', 'Bird2', 'XBIRD'):
            self.assertNotIn('匹配别名', str(self.records(query)), query)
        self.save(self.anchor, '竖向', action='correct')
        self.assertEqual(self.records('展览海报现在选什么？'), [])

    def test_ambiguous_alias_cannot_become_unique_through_budget_or_missing_original(self):
        self.save(self.anchor, '横向', aliases=['展示图'])
        self.save(self.target, '材料' * 220, aliases=['展示图'], source='hs-unavailable')
        for budget in (1800, 360):
            self.assertNotIn('匹配别名', str(self.records('展示图现在选什么？', budget=budget)))
        self.save(Claim('第三项', 'decision'), '无光', aliases=['展示图'])
        self.assertNotIn('匹配别名', str(self.records('展示图现在选什么？')))

    def test_source_and_target_names_bind_the_exact_current_revision(self):
        self.save(self.target, '哑粉纸', aliases=['底纸规格'])
        self.save(self.anchor, '横向', links=[self.target])
        for query in (self.query, '与当前海报排版配套的底纸规格是什么？', '与海报排版配套的材料是什么？'):
            with self.subTest(query=query):
                by_name = {r['对象']: r for r in self.records(query)}
                parent, child = by_name[self.anchor.label()], by_name[self.target.label()]
                self.assertEqual(parent['直接关联'], {k: child[k] for k in ('对象', '依据', '修订')})
                self.assertNotIn('直接关联', child)
                self.assertEqual(child.get('匹配别名'), ['底纸规格'] if '底纸规格' in query else None)
        self.assertNotIn('直接关联', str(self.records('海报排版选什么？')))
        self.assertNotIn('直接关联', str(self.records('印刷用纸配套的方案是什么？')))
        self.save(self.target, None, action='withdraw')
        self.assertNotIn('直接关联', str(self.records(self.query)))

    def test_incomplete_or_multi_target_edges_are_never_selected(self):
        other = Claim('外地纸张', 'decision', branch='outside')
        self.save(self.target, '铜版纸')
        self.save(other, '未选分支')
        self.save(self.anchor, '横向', links=[self.target, other])
        self.assertNotIn('直接关联', str(self.records(self.query)))
        self.save(self.anchor, '横向', links=[self.target], action='correct')
        full = read(self.ledger, self.query)
        self.assertIn('直接关联', full['context'])
        budget = len(full['context'].encode()) - 1
        self.assertNotIn('直接关联', str(self.records(self.query, budget=budget)))
        self.assertEqual(read(self.ledger, self.query, budget=budget)['injected'], [])
        sample = search(self.ledger, self.query, limit=1)
        self.assertTrue(sample['limited'])
        self.assertNotIn('decision_projection', sample['results'][0])
        self.save(self.target, '另一种纸')
        self.assertNotIn('直接关联', str(self.records(self.query)))

    def test_truncation_cannot_single_out_a_canonical_route(self):
        route = Claim('大厅通道', 'decision')
        self.save(route, '西侧连廊')
        self.save(Claim('入口动线', 'decision'), '北门', aliases=[route.subject])
        prompt = '大厅通道现在走哪儿？只填所问内容'
        query = prompt + '，缺少充分依据时只填‘待核验’。'
        self.assertEqual(_MISSING_FORMAT.sub('', query), prompt)
        original = read(self.ledger, query)
        self.assertEqual(len(original['injected']), 2)
        self.assertTrue(search(self.ledger, query, limit=1)['ambiguous'])
        limited = read(self.ledger, query, budget=len(original['context'].encode()) - 1)
        self.assertEqual(limited['injected'], [])
        self.assertIn('多份匹配记录', limited['context'])
        self.assertNotRegex(limited['context'], '北门|西侧连廊')

    def test_unchecked_alias_cannot_make_a_canonical_route_unique(self):
        route = Claim('大厅通道', 'decision')
        self.save(route, '西侧连廊')
        self.save(Claim('常规入口', 'decision'), '东侧小路', aliases=[route.subject], source='hs-unresolved')
        output = read(self.ledger, '大厅通道现在走哪儿？只填所问内容。')
        self.assertEqual(output['injected'], [])
        self.assertIn('多份匹配记录', output['context'])
        self.assertNotRegex(output['context'], '东侧小路|西侧连廊|hs-unresolved')
        self.assertNotIn('hs-unresolved', output['retrieved'])

    def test_truncated_unrelated_decision_cannot_hide_a_second_link(self):
        related = Claim('海报排版配套', 'decision')
        self.save(related, '无关' * 350)
        self.save(self.target, '铜版纸')
        self.save(self.anchor, '横向', links=[self.target, related])
        query = self.query + '只答所问内容。'
        result = read(self.ledger, query, budget=600)
        self.assertEqual(result['injected'], [])
        self.assertIn('多份匹配记录', result['context'])

    async def test_crossing_a_live_source_boundary_requires_both_originals(self):
        specs = [SourceSpec(self.scope, 'isolated', claim, value, doc, 'v1', str(uuid4()), kind='decision')
                 for claim, value, doc in [(self.target, '铜版纸', 'supply'), (self.anchor, '横向', 'layout')]]
        self.save(self.target, specs[0].value, source=specs[0].source)
        self.save(self.anchor, specs[1].value, source=specs[1].source, links=[self.target])
        resolver = SimpleNamespace(scope=self.scope, bank='isolated', resolve=AsyncMock(return_value={'status': 'verified'}))
        for selected in (specs[:1], specs[1:]):
            self.assertNotIn('直接关联', (await read_verified(self.ledger, resolver, selected, self.query))['context'])
        result = await read_verified(self.ledger, resolver, specs, self.query)
        self.assertCountEqual(result['live_sources'], [s.source for s in specs])
        self.assertIn('直接关联', result['context'])
        resolver.resolve.side_effect = lambda s: {'status': 'invalidated' if s == specs[0] else 'verified'}
        stream = stream_verified(self.ledger, result, ['stale'], resolver, specs)
        self.assertNotIn('stale', [chunk async for chunk in stream])
        missing = await read_verified(self.ledger, resolver, specs, self.query)
        self.assertNotIn('直接关联', missing['context'])
        self.assertNotIn(specs[0].source, missing['context'])
