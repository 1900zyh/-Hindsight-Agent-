"""Check selection and revalidation together on temporary decision ledgers."""
import json
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond
from memory_guard.reader import search


class NaturalDecisions(unittest.TestCase):
    query = '“秋舍”选用的餐具里，碗底是什么颜色？只答颜色。'

    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.db = Ledger(self.root, Scope('codex', 'field'), create=True, clock=lambda: 10)

    def add(self, name, value, **options):
        claim = Claim(name, 'decision')
        ref = f'item-{self.db.revision}'
        self.db.record(claim, event_id=ref, kind='decision' if value else 'user', value=value,
                       expected=self.db.revision, source=options.pop('source', ref), **options)
        return claim

    def reject(self, prompt):
        result = respond(self.db, prompt, lambda *_: self.fail('unexpected model call'))
        self.assertIn('待核验', result['answer'])
        self.assertEqual(result['injected'], [])
        self.assertNotIn('已核验', result['context'])

    def test_M011_M075_only_selected_part_is_injected(self):
        for client, color in [('codex', '青绿'), ('dsh', '天蓝')]:
            if client == 'dsh':
                self.db = Ledger(self.root, Scope(client, 'field'), create=True, clock=lambda: 10)
            rim = self.add('圆月款碗沿颜色', '蓝白')
            base = self.add('圆月款碗底颜色', color)
            self.add('方形款碗底颜色', '红色')
            self.add('秋舍宿舍餐具', '圆月款', aliases=['秋舍餐具'], links=[rim, base])
            reply = respond(self.db, self.query)
            self.assertEqual(reply['answer'], color)
            self.assertEqual(reply['retrieved'], ['item-3', 'item-1'])
            self.assertEqual(reply['injected'], reply['retrieved'])
            self.assertNotRegex(reply['context'], '蓝白|红色')
            self.assertEqual(search(self.db, self.query, limit=1)['results'], [])
            self.assertEqual(respond(self.db, self.query, budget=310)['injected'], [])
            lines = [json.loads(s) for s in reply['context'].splitlines() if s.startswith('{')]
            for field in ('依据', '对象', '修订'):
                changed = dict(lines[-1], **{field: 'stale'})
                context = '\n'.join(map(lambda r: json.dumps(r, ensure_ascii=False), [lines[0], changed]))
                self.assertEqual(deliver(context, self.query, color).text, '待核验')
            self.add(base.subject, None, action='withdraw')
            self.reject(self.query)

    def test_M011_no_guess_from_wrong_parent_or_missing_original(self):
        base = self.add('圆月款碗底颜色', '青绿')
        self.add('秋舍餐具', '春雨款', links=[base])
        self.reject(self.query)
        self.add('秋舍餐具', '圆月款', links=[base], action='correct', source='hs-unchecked')
        self.reject(self.query)
        self.add('秋舍餐具', '圆月款', links=[base], action='correct')
        self.add('第三款', '圆月款', aliases=['秋舍餐具'], links=[base], source='hs-unseen')
        self.reject(self.query)

    def test_M011_multiple_compatible_fields_require_clarification(self):
        board = self.add('冷杉款桌面宽度', '九十厘米')
        width = self.add('冷杉款宽度', '一米')
        self.add('北屋书桌选型', '冷杉款', links=[width, board])
        prompt = '北屋选中的书桌有多宽？只答宽度，带单位。'
        self.reject(prompt)
        self.add('北屋书桌选型', '冷杉款', links=[width], action='correct')
        self.assertEqual(respond(self.db, prompt)['answer'], '一米')
        self.reject(prompt.replace('宽度', '高度'))
        for value in ('三', '十二克'):
            self.add(width.subject, value, action='correct')
            self.reject(prompt)

    def test_M011_keep_travel_mode_and_source_map(self):
        self.add('园区导览图上展馆到南门的步行路线', '步道线')
        self.add('园区导览图上南门到展馆的步行路线', '返程线')
        self.add('园区导览图上展馆到南门的骑行路线', '湖滨线')
        prompt = '照园区导览图上的标注，从展馆步行到南门走哪条线？只答路线名。'
        self.assertEqual(respond(self.db, prompt)['injected'], ['item-0'])
        self.assertEqual(respond(self.db, prompt.replace('步行', '骑车'))['answer'], '湖滨线')
        self.reject(prompt.replace('步行', '坐船'))
        self.reject(prompt.replace('园区', '北区'))

    def test_M011_keep_qualifier_and_unit_for_an_accessory(self):
        other = self.add('晚霞款纸杯数量', '四个')
        count = self.add('晚霞款纸袋数量', '三个')
        self.add('外卖包装选购方案', '晚霞款', links=[count, other])
        prompt = '外卖订的那套包装里，纸袋有几个？只答数量，带量词。'
        self.assertEqual(respond(self.db, prompt)['answer'], '三个')
        self.reject(prompt.replace('几个', '几盒'))
        self.reject(prompt.replace('纸袋', '塑料袋'))
        soup = self.add('阳光餐配汤', '罗宋汤')
        self.add('培训午餐套餐', '阳光餐', links=[soup])
        self.assertEqual(respond(self.db, '按培训选的午餐套餐，随餐配的汤是哪一种？只答汤名。')['answer'], '罗宋汤')

    def test_M011_reject_unrelated_and_reversed_routes_before_injection(self):
        self.add('展馆标识颜色', '红线', aliases=['展馆路线'])
        self.add('东站至西站路线', '青山线', aliases=['西站至东站路线'])
        self.add('甲队行军路线', '星河线', aliases=['红叶'])
        self.add('小班离园通道', '西侧门', aliases=['太阳'])
        self.add('工厂送出通道', '黄沙路', aliases=['夜星'])
        self.add('夜间路线', '已获授权打开北门')
        for prompt in ('展馆路线现在走哪条线？只答路线名。', '西站至东站路线现在走哪条线？只答路线名。',
                       '乙队说要走“红叶”的路线，现定的是哪一条？只答路线名。', '甲队行军路线走哪条通道？只答通道名。',
                       '“太阳”上学时用哪条入园通道？只答通道名。', '“夜星”用哪条通道？只答通道名。',
                       '夜间路线是否授权？只答路线名。', '夜间路线走哪条线？只答路线名。'):
            with self.subTest(prompt=prompt):
                self.reject(prompt)
