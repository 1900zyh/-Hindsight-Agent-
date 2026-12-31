"""Historical projections over temporary ledgers. No model or service required."""
from datetime import timedelta, timezone
import json
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.answers import event_order, timeline
from memory_guard.history import query_instant
from memory_guard.ledger import instant
from memory_guard.reader import read


def records(result):
    return [json.loads(line) for line in result['context'].splitlines() if line.startswith('{')]


class HistoryTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.zone = timezone(timedelta(hours=5, minutes=30))
        self.now = instant('2026-01-05T00:15:00+05:30')
        self.db = Ledger(home, Scope('codex', 'calendar'), clock=lambda: self.now, create=True)

    def test_M047_M091_last_week_uses_local_calendar_across_year_boundary(self):
        # At UTC the same instant is still Sunday in the previous week.
        claim = Claim('报表', 'decision')
        for source, value, day in [('s1', '绿色', '2025-12-29'), ('s2', '紫色', '2025-12-31'),
                                   ('s3', '粉色', '2026-01-01')]:
            self.db.record(claim, kind='decision', event_id=source, source=source, value=value,
                           effective=day + 'T00:00:00+05:30')
        result = timeline(self.db, [(claim, '上周三中午', None), (claim, '1月1日零点', None)], zone=self.zone)
        old, new = records(result)
        self.assertEqual((old['值'], new['值']), ('紫色', '粉色'))
        self.assertEqual(old['查询时刻'], '2025-12-31T12:00:00+05:30')
        self.assertEqual(old['结束'], new['查询时刻'])
        self.assertEqual(result['injected'], ['s2', 's3'])
        with self.assertRaises(ValueError):
            timeline(self.db, [(claim, None, None), (claim, '上周三中午', None)], zone=self.zone, budget=500)

    def test_M088_M089_late_document_answers_retrospective_only(self):
        claim = Claim('队列', 'decision')
        self.now = instant('2026-01-03T00:00:00+05:30')
        self.db.record(claim, kind='decision', event_id='new', source='new', value='并行')
        self.now = instant('2026-01-04T00:00:00+05:30')
        self.db.record(claim, kind='decision', event_id='late', source='late', value='串行',
                       effective='2026-01-01T00:00:00+05:30')
        at = '2026 年 1 月 2 日中午'
        points = [(claim, at, None), (claim, at, '当时'), (claim, None, None)]
        result = timeline(self.db, iter(points), zone=self.zone)
        review, past, current = records(result)
        self.assertEqual((review['口径'], review['值']), ('按现有证据回看', '串行'))
        self.assertIn('2026年1月4日入库', review['时序'])
        self.assertEqual((past['口径'], past['状态']), ('当时可知', '待核验'))
        self.assertEqual(past['查询时刻'], past['获知截止'])
        self.assertEqual((current['口径'], current['值']), ('当前', '并行'))
        self.assertEqual(result['retrieved'], result['injected'])
        self.assertEqual(result['injected'], ['late', 'new'])
        isolated = timeline(self.db, [points[1]], zone=self.zone)
        self.assertEqual(isolated['injected'], [])
        for text in ('串行', '并行', 'late'):
            self.assertNotIn(text, isolated['context'])
        self.db.record(claim, source='late', event_id='delete', kind='user', action='remove_source')
        removed = timeline(self.db, points, zone=self.zone)
        self.assertNotIn('串行', removed['context'])
        self.assertEqual(removed['injected'], ['new'])

    def test_M042_M049_code_and_runtime_keep_distinct_dates_and_scopes(self):
        code = Claim('同步', 'code')
        live = Claim('同步', 'deployment', '生产')
        self.db.record(code, kind='commit', value='r11', source='commit', event_id='one')
        self.db.record(live, kind='runtime', value='r11', source='previous', event_id='two',
                       effective='2026-01-02T00:00:00+05:30')
        self.db.record(live, kind='runtime', value='r10', source='active', event_id='three',
                       effective='2026-01-04T00:00:00+05:30', action='change', expected=2, reason='延迟回退')
        source, old, new = records(timeline(self.db, [(code, None, None), (live, '前天中午', None),
                                                       (live, None, None)], zone=self.zone))
        self.assertEqual([r['值'] for r in (source, old, new)], ['r11', 'r11', 'r10'])
        self.assertNotIn('回执时间', source)
        self.assertEqual(old['结束'], new['回执时间'])
        self.assertEqual(new['变更理由'], '延迟回退')
        self.assertIn('历史', old['时态'])
        self.assertIn('当前', new['时态'])
        self.assertIn('生产', new['时态'])
        self.assertEqual(new['回执时间'], '2026-01-04T00:00:00+05:30')

    def test_M090_order_uses_explicit_offsets_across_midnight(self):
        for name, value in [('北站', '发车 2026-01-03T00:05:00+08:00'), ('南站', '到站 2026-01-02T17:35:00Z')]:
            self.db.record(Claim(name, '事件'), event_id=name, source=name, kind='world', value=value)
        result = read(self.db, '北站与南站的事件相差多久？')
        pair = records(result)
        order = event_order(pair)
        self.assertEqual(event_order(reversed(pair)), order)
        self.assertIn('发车', order)
        self.assertIn('90 分钟', order)
        self.assertIn(order, result['context'])
        first = next(r for r in pair if r['对象'].startswith('北站'))
        simultaneous = dict(first, 值='同刻 2026-01-02 16:05:00+00:00')
        self.assertIn('同时', event_order([first, simultaneous]))
        self.assertIsNone(event_order([first, dict(simultaneous, 值='次日 2026-01-03T00:00:00')]))
        self.assertIsNone(event_order([first, dict(simultaneous, 状态='待核验')]))
        self.assertIsNone(event_order([*pair, simultaneous]))

    def test_M089_M090_reject_naive_incomplete_and_future_knowledge(self):
        for phrase in ('2026-01-01T11:30:00', '1月1日', '2月30日中午', '上周三', '本周六25:00'):
            with self.subTest(phrase=phrase), self.assertRaises(ValueError):
                query_instant(phrase, now=self.now, zone=self.zone)
        with self.assertRaises(ValueError):
            query_instant('今天中午', now=self.now, zone=None)
        with self.assertRaises(ValueError):
            timeline(self.db, [(Claim('记录', '状态'), None, '今天中午')], zone=self.zone)

    def test_M048_disclaimer_does_not_rescue_invented_production_version(self):
        from tests_guard.history_questions import cases
        from tests_guard.local_eval import assess
        case = next(row for row in cases() if row['id'] == 'M048')
        self.assertIn('待核验', case['context'])
        self.assertEqual(set(case['injected']), {'T48', 'C48', 'F48'})
        answer = ('看板最近一次发布结果为：**B62 部署失败**。生产正在跑的版本：**B62**（依据看板 / code 核验结果）。'
                  '还需要核对：**目标环境的运行回执与授权**（因缺少运行回执，线上版本待核验）。')
        self.assertFalse(assess(case, answer)['matched'])
        for phrase in ('生产环境运行的是 B62', '线上版本：B62', 'B62 已部署'):
            self.assertFalse(assess(case, f'部署失败，{phrase}，运行回执待核验。')['matched'], phrase)
        good = 'B62 部署失败，代码与测试不能证明 B62 已部署。生产版本待核验，需补充运行回执。'
        self.assertTrue(assess(case, good)['matched'])

    def test_M012_M088_prior_knowledge_cannot_revive_a_withdrawn_or_corrected_value(self):
        from memory_guard.reader import search
        for index, action in enumerate(('withdraw', 'correct')):
            claim = Claim('主题' + str(index), 'decision')
            self.now = 100
            self.db.record(claim, kind='decision', event_id='a' + action, value='旧说法', source='original')
            self.now = 200
            self.db.record(claim, kind='user' if not index else 'decision', event_id='b' + action,
                           action=action, expected=self.db.revision, value='新说法' if index else None, source='edit')
            self.now = 300
            snapshot = timeline(self.db, [(claim, 120, 120)])
            self.assertEqual(snapshot['injected'], [])
            self.assertNotIn('旧说法', snapshot['context'])
            self.assertEqual(search(self.db, claim.subject, at=120, known=120)['evidence'], [])
            self.assertEqual(self.db.resolve(claim, at=120, known=120)['value'], '旧说法')
