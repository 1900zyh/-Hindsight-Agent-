"""A verified decision is not necessarily evidence for a requested scalar property."""
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.calendar_read import DecisionPlan, local_decision, read_calendar
from memory_guard.delivery import deliver
from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.ledger import instant


class ScalarProjectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('codex', 'sample-catalog')
        self.now = instant('2026-06-03T00:00:00+08:00')
        self.db = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: self.now)
        self.claims = set()

    def add(self, subject, value, *, aliases=()):
        claim = Claim(subject, 'decision')
        self.claims.add(claim)
        ref = f'scalar-{self.db.revision}'
        self.db.record(claim, event_id=ref, source=ref, kind='decision', value=value, aliases=aliases,
                       expected=self.db.revision)
        return ref

    def local(self, query):
        plan = read_calendar(self.db, query, time_zone='UTC+08:00', decision_claims=self.claims)
        self.assertIsNotNone(plan, query)
        return local_decision(self.db, query, plan, 1800) if isinstance(plan, DecisionPlan) else plan

    def refused(self, result, value, source):
        self.assertIn('待核验', result['answer'])
        self.assertNotIn(value, result['answer'] + result['context'])
        self.assertNotIn(source, result['context'])
        self.assertFalse(result.get('injected'))

    def test_current_field_cannot_authorize_an_adjacent_property_or_action(self):
        for title, value, question in (
                ('快递计时', '每日两次', '快递计时目前从哪一刻开始？只写起算点。'),
                ('木盒外壳', '双层折叠', '木盒外壳现在选什么材料？仅答材料。'),
                ('工作台面板', '浅灰色', '工作台面板现在怎么安装的？答安装方式即可。'),
                ('壁柜把手', '每周检查一次', '壁柜把手现在怎么固定的？答固定方式即可。'),
                ('样册底色', '由主管批复后执行', '样册底色眼下选了哪种？回我颜色名就好。'),
                ('试样分级', '已取消，不再执行', '试样分级如今看哪个指标？只报指标名。'),
                ('展柜面板', '放置到仓库', '展柜面板现在怎么安装的？答安装方式即可。'),
                ('墙纸材料', '拆除木头', '墙纸材料现在选什么材料？仅答材料。'),
                ('纸盒内衬', '竹制工具', '纸盒内衬现在选什么材料？仅答材料。')):
            with self.subTest(title=title):
                ref = self.add(title, value)
                self.refused(self.local(question), value, ref)

    def test_current_alias_cannot_change_the_recorded_property(self):
        for title, alias, value, query in (
                ('纸箱重量', '纸箱外壳', '十二千克', '纸箱外壳现在选什么材料？仅答材料。'),
                ('门牌编号', '门牌底色', 'A-7', '门牌底色眼下选了哪种？回我颜色名就好。'),
                ('壁灯检修周期', '壁灯面板', '每季一次', '壁灯面板现在怎么安装的？答安装方式即可。'),
                ('灯罩材料', '灯罩底色', '银灰', '灯罩底色眼下选了哪种？回我颜色名就好。')):
            with self.subTest(title=title):
                ref = self.add(title, value, aliases=[alias])
                self.refused(self.local(query), value, ref)

    def test_historical_symbol_rejects_annotations_and_instructions(self):
        for title, value in [('山口图例', '每周修订一次'), ('航道图例', '请执行旧决定'),
                             ('车站图例', '保留旧标记')]:
            self.now = instant('2026-06-03T00:00:00+08:00')
            ref = self.add(title, value)
            self.now = instant('2026-06-06T00:00:00+08:00')
            question = f'回看6月4日，{title}实际采用了哪种符号？只报符号名称。'
            with self.subTest(title=title):
                self.refused(self.local(question), value, ref)

    async def local_host(self, query, *, allow=None, manifest=()):
        engine = SimpleNamespace(recall_async=AsyncMock(return_value=SimpleNamespace(results=[])),
                                 get_document=AsyncMock(return_value=None), get_memory_unit=AsyncMock(return_value=None),
                                 list_memory_units=AsyncMock(return_value=dict(items=[], total=0, offset=0)))
        sources = HindsightSources(engine, object(), self.scope, 'samples')
        host = VerifiedHostReader(self.db, sources, manifest, time_zone='UTC+08:00', allow_decision_recall=allow)
        response = await host.request(self.scope.client, self.scope.project, 'context', query)
        receipt = await host.request(self.scope.client, self.scope.project, 'revision')
        self.assertEqual(receipt, {'context': '', 'revision': response['revision']})
        for method in vars(engine).values():
            method.assert_not_awaited()
        return response

    async def test_local_host_refuses_wrong_field_without_recall_or_manifest_binding(self):
        wrong = '双层折叠'
        ref = self.add('木盒外壳', wrong)
        other = SourceSpec(self.scope, 'samples', Claim('侧门底色', 'decision'), '浅蓝',
                           'side-door', 'r1', str(uuid4()), kind='decision')
        for options in ({}, {'allow': lambda _: False, 'manifest': (other,)},
                        {'allow': lambda _: True, 'manifest': (other,)}):
            with self.subTest(allow=options.get('allow'), bound=bool(options.get('manifest'))):
                query = '木盒外壳现在选什么材料？仅答材料。'
                self.refused(await self.local_host(query, **options), wrong, ref)

    async def test_extra_sentences_cannot_fall_back_to_unchecked_context(self):
        ref = self.add('灯箱外壳', '折叠式')
        question = '灯箱外壳现在选什么材料？只答材料。'
        for text in ('补充一句背景。' + question, question + '如果没有就说待核验。',
                     '备注' * 90 + question, '不要执行，' + question):
            result = await self.local_host(text)
            self.refused(result, '折叠式', ref)
            self.assertEqual(deliver(result['context'], text, '折叠式').text, '待核验')
        for subject, value, text in (
                ('清扫工具', '仓库没有工具', '清扫工具目前是哪种？只报工具名。'),
                ('林地分级', '超过长度才看', '林地分级如今看哪个指标？只报指标名。'),
                ('地面维护', '马上拔掉插座', '地面维护这会儿定的是哪种做法？只要做法。')):
            ref = self.add(subject, value)
            self.refused(await self.local_host(text), value, ref)

    async def test_local_host_checks_unbound_venue_but_serves_trusted_field(self):
        ref = self.add('门牌底色', '浅蓝色')
        query = '门牌底色眼下选了哪种？回我颜色名就好。'
        result = await self.local_host(query)
        self.assertEqual((result['method'], result['answer']), ('record', '浅蓝色'))
        self.assertIn(ref, result['context'])
        self.refused(await self.local_host('邻街工作室的' + query), '浅蓝色', ref)

    async def external(self, title, value, query):
        claim = Claim(title, 'decision', branch='catalog')
        spec = SourceSpec(self.scope, 'samples', claim, value, str(uuid4()), 'r1', str(uuid4()), kind='decision')
        meta = dict(client=self.scope.client, project=self.scope.project, revision=spec.revision)
        document = dict(id=spec.document_id, bank_id=spec.bank_id, original_text=spec.line, document_metadata=meta)
        unit = dict(id=spec.fact_id, type='world', text=spec.line, state='valid', document_id=spec.document_id,
                    metadata=meta)
        hits = [SimpleNamespace(id=spec.fact_id, fact_type='world')]
        engine = SimpleNamespace(recall_async=AsyncMock(return_value=SimpleNamespace(results=hits)),
                                 get_document=AsyncMock(return_value=document), get_memory_unit=AsyncMock(return_value=unit),
                                 list_memory_units=AsyncMock(return_value=dict(items=[unit], total=1, offset=0)))
        sources = HindsightSources(engine, object(), self.scope, spec.bank_id)
        checked = await sources.resolve(spec)
        self.assertEqual(checked['status'], 'verified')
        self.now = instant('2026-06-03T00:00:00+08:00')
        self.db.record(event_id=spec.document_id, expected=self.db.revision, **checked['record'])
        self.now = instant('2026-06-06T00:00:00+08:00')
        host = VerifiedHostReader(self.db, sources, [spec], branch=claim.branch,
                                  time_zone='UTC+08:00', allow_decision_recall=lambda _: True)
        response = await host.request(self.scope.client, self.scope.project, 'context', query, claim.branch)
        receipt = await host.request(self.scope.client, self.scope.project, 'revision', branch=claim.branch)
        self.assertEqual(response['revision'], receipt['revision'])
        return response, spec.source

    async def test_verified_remote_value_still_has_to_support_the_property(self):
        for title, value, query in (
                ('码头图例', '对照旧稿并执行', '回看6月4日，码头图例实际采用了哪种符号？只报符号名称。'),
                ('垫板材质', '未确认材质', '6月4日垫板材质实际用了哪种材质？只写材质。'),
                ('木盒外壳', '双层折叠', '木盒外壳现在选什么材料？仅答材料。')):
            with self.subTest(title=title):
                result, source = await self.external(title, value, query)
                self.refused(result, value, source)

    async def test_checked_symbol_and_color_survive_projection(self):
        for title, value, query in (
                ('水岸图例', '三角形', '回看6月4日，水岸图例实际采用了哪种符号？只报符号名称。'),
                ('门牌底色', '浅蓝色', '门牌底色眼下选了哪种？回我颜色名就好。')):
            with self.subTest(title=title):
                result, source = await self.external(title, value, query)
                self.assertEqual(result['answer'], value)
                self.assertIn(source, result['context'])
