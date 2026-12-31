"""Local regressions for natural historical queries and scope boundaries."""
from tempfile import TemporaryDirectory
from unittest import TestCase

from memory_guard import Claim, Ledger, Scope
from memory_guard.calendar_read import DecisionPlan, read_calendar
from memory_guard.ledger import instant


class HistoryPhrasingTests(TestCase):
    def setUp(self):
        self.home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('codex', 'synthetic-history-phrasing')
        self.now = self.stamp('9', '12:00')
        self.ledger = Ledger(self.home, self.scope, create=True, clock=lambda: self.now)
        self.claim = Claim('幕布固定', 'decision')
        self.sequence = 0

    @staticmethod
    def stamp(day, clock='00:00'):
        return instant(f'2026-04-{int(day):02d}T{clock}:00+08:00')

    def add(self, claim, value, effective, *, known=None, action='fact'):
        self.sequence += 1
        ref = 'history-fixture-' + str(self.sequence)
        writer = Ledger(self.home, self.scope, clock=lambda: known or effective)
        writer.record(claim, event_id=ref, source=ref, value=value,
                      kind='user' if action == 'withdraw' else 'decision',
                      effective=effective, action=action, expected=writer.revision)
        return ref

    def ask(self, text, *, branch='', claims=(), labels=()):
        return read_calendar(self.ledger, text, branch=branch, time_zone='UTC+08:00', decision_claims=claims,
                             branch_labels=labels)

    def test_M088_M089_retroactive_documents_are_not_a_current_comparison(self):
        original = self.add(self.claim, '铜环挂靠', self.stamp(1))
        retroactive = self.add(self.claim, '细线交叉', self.stamp(3), known=self.stamp(6), action='change')
        current = self.add(self.claim, '背扣固定', self.stamp(8), action='change')
        question = '按目前可核验的回执回看，4 月 4 日 15:20 幕布固定实际用哪套方案？只填方案名。'
        plan = self.ask(question, claims=(self.claim,))
        self.assertEqual(plan.points, ((self.claim, self.stamp(4, '15:20'), None),))
        self.assertEqual(self.ask(question)['answer'], '细线交叉')
        self.assertEqual(self.ask(question)['injected'], [retroactive])
        knowledge = self.ask('4月4日下午3点20分幕布固定当时能确认采用什么方案？只写方案名。')
        self.assertEqual(knowledge['answer'], '铜环挂靠')
        self.assertEqual(knowledge['injected'], [original])
        comparison = self.ask('4月4日15:20幕布固定在当时和现在分别采用什么方案？')
        self.assertEqual(comparison['injected'], [retroactive, current])
        both = self.ask('4月4日15:20幕布固定实际用什么方案？当时能确认吗？', claims=(self.claim,))
        self.assertEqual(both.points, ((self.claim, self.stamp(4, '15:20'), None),
                                      (self.claim, self.stamp(4, '15:20'), '当时')))

    def test_M089_M091_imprecise_day_part_requires_stability_until_its_end(self):
        previous = self.add(self.claim, '竖面扣', self.stamp(1))
        changed = self.add(self.claim, '斜面带', self.stamp(3, '16:00'), action='change')
        self.assertEqual(self.ask('帮我复盘一下4月2日傍晚幕布固定采用哪个方案？只回方案名。')['answer'], '竖面扣')
        self.assertEqual(self.ask('4月3日上午幕布固定采用哪个方案？只答方案名。')['injected'], [previous])
        ambiguous = self.ask('4月3日下午幕布固定当时能确认的方案叫什么？只回方案名。')
        self.assertIn('指定具体时刻', ambiguous['answer'])
        self.assertFalse(ambiguous['injected'])
        self.assertEqual(self.ask('4月3日下午4点半幕布固定用哪个方案？只答方案名。')['injected'], [changed])
        self.assertFalse(self.ask('4月3日下午8:30幕布固定方案？')['injected'])
        self.assertFalse(self.ask('4月3日下午幕布固定方案与4月4日上午呢？')['injected'])
        self.assertFalse(self.ask('4月9日下午幕布固定方案？')['injected'])

    def test_M089_M091_recorded_boundary_only_limits_knowledge_view(self):
        previous = self.add(self.claim, '绒边贴', self.stamp(1))
        changed = self.add(self.claim, '平面压条', self.stamp(2), known=self.stamp(4, '19:00'), action='change')
        actual = self.ask('4月4日傍晚幕布固定实际用哪个方案？只答方案名。')
        self.assertEqual(actual['injected'], [changed])
        knowledge = self.ask('4月4日傍晚幕布固定当时能确认的方案叫什么？只回方案名。')
        self.assertFalse(knowledge['injected'])
        before = self.ask('4月4日傍晚6点幕布固定当时能确认采用什么方案？只写方案名。')
        self.assertEqual(before['injected'], [previous])

    def test_M064_M081_M088_narrative_subject_has_no_scope_fallback(self):
        self.add(Claim('幕布固定', 'decision', branch='rehearsal'), '中缝松扣', self.stamp(2))
        expected = self.add(Claim('幕布固定', 'decision', branch='assembly'), '横梁旋扣', self.stamp(2))
        scoped = '回看吊装工位那边，2026-04-04 22:30 这张记录的幕布固定按哪个方案走？仅写方案名。'
        self.assertFalse(self.ask(scoped)['injected'])
        self.assertFalse(self.ask(scoped, branch='unrelated')['injected'])
        self.assertFalse(self.ask(scoped, branch='assembly')['injected'])
        self.assertEqual(self.ask(scoped, branch='assembly', labels=('吊装工位',))['injected'], [expected])
        self.assertFalse(self.ask(scoped, branch='assembly', labels=('焊接工位',))['injected'])
        for text in ('回看其他测试工位那边，2026-04-04 22:30 幕布固定方案？',
                     '2026-04-04 22:30 其他项目的幕布固定方案？',
                     '2026-04-04 22:30 幕布固定备件方案？',
                     '2026-04-04 22:30 幕布固定方案与轨道选择方案？'):
            self.assertFalse(self.ask(text, branch='assembly')['injected'], text)

    def test_M088_M091_clock_must_not_consume_a_known_subject(self):
        plain = self.add(Claim('标定', 'decision'), '单色', self.stamp(1))
        triple = self.add(Claim('3点标定', 'decision'), '三色', self.stamp(1))
        self.add(Claim('半导体', 'decision'), '芯片', self.stamp(1))
        self.add(Claim('导体', 'decision'), '铜线', self.stamp(1))
        self.add(Claim('上午标定', 'decision'), '晨测', self.stamp(1))
        for phrase in ('3点标定', '3 点 标定', '下午3点标定', '3点半导体', '上午标定'):
            result = self.ask('4月4日' + phrase + '采用哪个方案？只答方案名。')
            self.assertFalse(result['injected'], phrase)
            self.assertIn('歧义', result['answer'], phrase)
        self.assertEqual(self.ask('4月4日“3点标定”采用哪个方案？')['injected'], [triple])
        self.assertEqual(self.ask('4月4日3点“标定”采用哪个方案？')['injected'], [plain])
        self.add(Claim('5点标定', 'decision', branch='dev'), '紫光', self.stamp(1))
        self.assertEqual(self.ask('4月4日5点标定采用哪个方案？')['injected'], [plain])

    def test_M089_M091_ranges_mixed_times_and_window_endpoints(self):
        early = self.add(self.claim, '横挂', self.stamp(4, '06:00'))
        late = self.add(self.claim, '竖挂', self.stamp(4, '12:00'), action='change')
        self.add(Claim('4点幕布固定', 'decision'), '双扣', self.stamp(1))
        self.add(Claim('下午幕布固定', 'decision'), '交叉扣', self.stamp(1))
        for stamp in ('3点和4点', '3点、4点', '3点到4点', '3点至4点', '上午和下午',
                      '上午9点-10点', '上午9:00到11:00', '上午10点12:00', '零点0:30', '15:61', '下午8点'):
            result = self.ask('4月4日' + stamp + '幕布固定方案？')
            self.assertFalse(result['injected'], stamp)
        for stamp in ('上午', '上午6点', '上午11：59:59', '11时59分'):
            self.assertEqual(self.ask('4月4日' + stamp + '幕布固定方案？')['injected'], [early], stamp)
        for stamp in ('中午', '中午12：00', '下午1点半', '12:00:00'):
            self.assertEqual(self.ask('4月4日' + stamp + '幕布固定方案？')['injected'], [late], stamp)

    def test_M088_retrospective_now_is_not_a_request_for_a_current_answer(self):
        old = self.add(self.claim, '横挂', self.stamp(1))
        current = self.add(self.claim, '竖挂', self.stamp(5), action='change')
        for query in ('现在回看4月4日幕布固定采用哪个方案？', '目前回看，4月4日幕布固定采用哪个方案？',
                      '幕布固定，现在回看4月4日采用哪个方案？'):
            self.assertEqual(self.ask(query)['injected'], [old])
            self.assertEqual(self.ask(query + '现在呢？')['injected'], [old, current])

    def test_M020_M088_retroactive_grammar_never_undoes_withdrawal(self):
        self.add(self.claim, '旧绑索', self.stamp(1))
        self.add(self.claim, None, self.stamp(7), action='withdraw')
        answer = self.ask('按现有材料回看，4月4日15:30幕布固定实际用什么方案？')
        self.assertFalse(answer['injected'])
        self.assertNotIn('旧绑索', str(answer))
        self.assertIn('已撤回', answer['answer'])
