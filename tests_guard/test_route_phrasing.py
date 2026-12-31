"""Resolve scoped route nicknames without discarding venue or direction."""
import json
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond
from memory_guard.route_intent import matches_route


class RoutePhrasingTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.db = Ledger(self.root, Scope('codex', 'fair'), create=True, clock=lambda: 1000)

    def add(self, subject, alias, value, *, action='fact'):
        ref = f'evidence-{self.db.revision}'
        self.db.record(Claim(subject, 'decision'), event_id=ref, source=ref, expected=self.db.revision,
                       kind='decision' if value else 'user', action=action, value=value, aliases=[alias] if value else [])
        return ref

    def answer(self, prompt, expected, ref):
        reply = respond(self.db, prompt)
        self.assertEqual((reply['answer'], reply['method'], reply['injected']), (expected, 'record', [ref]))
        record, = [json.loads(line) for line in reply['context'].splitlines() if line.startswith('{')]
        self.assertEqual(record['依据'], [ref])
        self.assertEqual(deliver(reply['context'], prompt, '旧桥').text, expected)
        for key in ('依据', '修订', '匹配别名'):
            incomplete = {k:v for k, v in record.items() if k != key}
            self.assertNotEqual(deliver(json.dumps(incomplete, ensure_ascii=False), prompt, '旧桥').text, expected)

    def missing(self, prompt):
        reply = respond(self.db, prompt)
        self.assertEqual(reply['injected'], [])
        self.assertIn('待核验', reply['answer'])

    def test_venue_and_visit_time_narrow_shared_nickname(self):
        self.add('花展中心下午场检票入口通道', '加签队伍', '松林西口')
        ref = self.add('花展中心上午场检票入口通道', '加签队伍', '竹林东门')
        query = '花展中心上午场，“加签队伍”从哪条通道进去？只答通道名。'
        self.answer(query, '竹林东门', ref)
        self.missing(query.replace('上午场', '晚场'))
        self.missing(query.replace('进去', '出去'))
        self.missing(query.replace('花展中心上午场，', ''))
        self.missing(query.replace('加签队伍', '加签'))
        self.missing(query.replace('通道名', '路线名'))

    def test_directions_in_the_registered_alias_do_not_authorize_the_reverse(self):
        ref = self.add('剧院专车出场通道', '散场专车', '紫檀东坡')
        self.add('剧院专车入场通道', '到场专车', '金桂门')
        query = '“散场专车”走哪一条通道？只答通道名。'
        self.answer(query, '紫檀东坡', ref)
        self.missing(query.replace('条通道', '条入场通道'))
        self.missing(query.replace('走', '昨天走'))
        self.missing(query.replace('走', '不要走'))
        self.assertFalse(matches_route('「蓝车」走哪条通道？', '蓝车', canonical='剧院专车出场通道'))
        self.assertFalse(matches_route('「散场专车」走哪条通道？', '散场专车', canonical='剧院专车入场通道'))
        self.assertFalse(matches_route('「到场专车」从哪个通道出去？', '到场专车', canonical='剧院专车出口通道'))

    def test_reported_speech_needs_the_same_venue_and_route_field(self):
        ref = self.add('北岸营地拖车回收路线', '空车返回', '石板路')
        query = '营地工作人员提到的「空车返回」具体应该走哪条路线？只写路线名。'
        self.answer(query, '石板路', ref)
        self.missing(query.replace('营地', '展馆'))
        self.missing(query.replace('路线？', '通道？'))
        self.missing(query.replace('空车返回', '空车返回站'))
        self.missing(query.replace('具体', '明天'))

    def test_venue_is_a_complete_name_with_its_session(self):
        ref = self.add('东馆分馆午场验票入口通道', '学生团体', '杏林西门')
        query = '东馆分馆午场，“学生团体”从哪个通道进去？只答通道名。'
        self.answer(query, '杏林西门', ref)
        for partial in ('东馆', '东馆分', '分馆午场', '东馆分馆', '东馆分馆午', '东馆分馆晚场'):
            with self.subTest(partial=partial):
                self.missing(query.replace('东馆分馆午场', partial))

    def test_speaker_must_name_a_venue_not_an_arbitrary_part_of_the_subject(self):
        ref = self.add('城东站拖车回收路线', '空车返回', '石板路')
        query = '城东站工作人员提到的「空车返回」具体应该走哪条路线？只写路线名。'
        self.answer(query, '石板路', ref)
        for partial in ('东站', '城东', '拖车', '城东站拖车'):
            with self.subTest(partial=partial):
                self.missing(query.replace('城东站', partial))

    def test_generic_venue_needs_a_unique_route_for_the_alias(self):
        ref = self.add('南岸码头拖车回收路线', '空车返回', '石板路')
        query = '码头同事说的“空车返回”具体走哪条路线？只答路线名。'
        self.answer(query, '石板路', ref)
        self.add('北岸码头拖车回收路线', '空车返回', '青丘路')
        self.missing(query)
        self.answer('南岸' + query, '石板路', ref)

    def test_opening_time_does_not_skip_withdrawal_or_project_scope(self):
        subject, alias = '秋季书展搬运通道', '书商进货'
        ref = self.add(subject, alias, '金桂侧门')
        query = '秋季书展开门后，“书商进货”该走哪个通道？仅写通道名。'
        self.answer(query, '金桂侧门', ref)
        self.missing(query.replace('秋季', '春季'))
        self.missing(query.replace('开门后', '关门前'))
        other = Ledger(self.root, Scope('dsh', 'fair'), create=True, clock=lambda: 1000)
        self.assertEqual(respond(other, query)['injected'], [])
        self.add(subject, alias, None, action='withdraw')
        self.missing(query)

    def test_competing_evidence_requires_clarification(self):
        self.add('春季园博会布展通道', '展商搬运', '水边小路')
        self.add('春季园博会布展通道', '展商搬运', '东门连廊')
        self.missing('春季园博会开门后，“展商搬运”应走哪条通道？只写通道名。')
