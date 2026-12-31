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

    def test_M088_method_wording_and_branch_labels_are_bound_to_the_requested_day(self):
        early = self.add(self.claim, '木架', self.stamp(1))
        self.add(self.claim, '挂钩', self.stamp(6), action='change')
        method = '4月3日那天，幕布固定采用的是哪一种办法？仅答当日方案。'
        self.assertEqual(self.ask(method)['injected'], [early])
        self.assertFalse(self.ask(method.replace('幕布固定', '幕布固定备件'))['injected'])
        scoped = '修复组4月3日的幕布固定当时用哪套方案？只填方案名称。'
        labels = ('修复组',)
        self.assertFalse(self.ask(scoped, branch='repair', labels=labels)['injected'])
        match = self.add(Claim('幕布固定', 'decision', branch='repair'), '穿杆', self.stamp(2))
        self.add(Claim('幕布固定', 'decision', branch='display'), '磁扣', self.stamp(3))
        result = self.ask(scoped, branch='repair', labels=labels)
        self.assertEqual((result['injected'], result['answer']), ([match], '穿杆'))
        for query in (scoped.replace('修复组', '布展组'), scoped.replace('修复组', '修复组外场'),
                      scoped.replace('修复组', '修复组和布展组')):
            self.assertFalse(self.ask(query, branch='repair', labels=labels)['injected'], query)
        self.assertFalse(self.ask(scoped, branch='display', labels=('布展组',))['injected'])

    def test_M088_M089_historical_field_must_match_the_subject_and_the_requested_output(self):
        claim = Claim('疏散图标记', 'decision')
        early = self.add(claim, '三角形', self.stamp(1))
        late = self.add(claim, '菱形', self.stamp(2), known=self.stamp(6), action='change')
        self.add(Claim('疏散图标记颜色', 'decision'), '红色', self.stamp(1))
        actual = '回看4月4日，疏散图标记实际采用了哪种符号？只报符号名称。'
        self.assertEqual(self.ask(actual)['injected'], [late])
        self.assertEqual(self.ask(actual)['answer'], '菱形')
        known = '仅根据4月4日当时已有的证据，疏散图标记用了哪种符号？只说符号。'
        self.assertEqual(self.ask(known)['injected'], [early])
        self.assertEqual(self.ask('回看4月4日，疏散图标记能确认是哪种符号？只说符号。')['injected'], [early])
        mixed = '只按4月4日当时已有的记录，疏散图标记采用什么方案？现在呢？'
        self.assertFalse(self.ask(mixed)['injected'])
        for question in (actual.replace('符号名称', '材质'), actual.replace('疏散图标记', '疏散图标记颜色'),
                         actual.replace('符号', '材质'), actual.replace('疏散图标记', '新馆疏散图标记')):
            self.assertFalse(self.ask(question)['injected'], question)

    def test_branch_label_cannot_hide_a_longer_historical_subject(self):
        query = '东馆4月3日的幕布固定采用哪个方案？只答方案名。'
        def ask():
            return self.ask(query, branch='east', labels=('东馆',))['injected']
        ref = self.add(Claim('幕布固定', 'decision', branch='east'), '挂钩', self.stamp(1))
        self.assertEqual(ask(), [ref])
        self.add(Claim('东馆的幕布固定', 'decision', branch='east'), '穿杆', self.stamp(1))
        self.assertFalse(ask())

    def test_M064_M088_possessive_after_date_or_label_cannot_hide_compound_subject(self):
        question = '4月3日东馆的幕布固定采用哪个方案？只答方案名。'

        def reads(text):
            return self.ask(text, branch='east', labels=('东馆',))['injected']

        short = self.add(Claim('幕布固定', 'decision', branch='east'), '挂钩', self.stamp(1))
        self.add(Claim('东馆幕布固定', 'decision', branch='west'), '扎带', self.stamp(1))
        self.assertEqual(reads(question), [short])
        long = self.add(Claim('东馆幕布固定', 'decision', branch='east'), '穿杆', self.stamp(1))
        self.assertFalse(reads(question))
        self.assertFalse(reads(question.replace('4月3日东馆', '东馆4月3日')))
        self.assertEqual(reads(question.replace('东馆的', '东馆')), [long])
        self.assertEqual(reads(question.replace('东馆的', '东馆，')), [short])

    def test_M089_material_checks_use_only_the_selected_interval(self):
        claim = Claim('遮光衬布', 'decision')
        old = self.add(claim, '亚麻布', self.stamp(1))
        late = self.add(claim, '棉布', self.stamp(3), known=self.stamp(6), action='change')
        query = '只按4月4日当时已有的记录，遮光衬布能确认是哪种材质？只报材质。'
        self.assertEqual(self.ask(query)['injected'], [old])
        self.assertEqual(self.ask(query)['answer'], '亚麻布')
        self.assertEqual(self.ask(query, claims=(claim,)).points, ((claim, self.stamp(4), '当时'),))
        self.assertEqual(self.ask('4月4日遮光衬布实际用了哪种材质？仅说材质。')['injected'], [late])
        self.add(Claim('舞台衬布', 'decision'), '红色布', self.stamp(1))
        self.add(Claim('窗帘衬布', 'decision'), '备用布', self.stamp(1))
        self.add(Claim('户外衬布', 'decision'), '厚帆布', self.stamp(5))
        for label in ('舞台衬布', '户外衬布', '窗帘衬布', '舞台的遮光衬布'):
            self.assertFalse(self.ask(query.replace('遮光衬布', label))['injected'], label)
        self.assertFalse(self.ask(query.replace('只报材质', '只报颜色'))['injected'])

    def test_M020_M088_retroactive_grammar_never_undoes_withdrawal(self):
        self.add(self.claim, '旧绑索', self.stamp(1))
        self.add(self.claim, None, self.stamp(7), action='withdraw')
        answer = self.ask('按现有材料回看，4月4日15:30幕布固定实际用什么方案？')
        self.assertFalse(answer['injected'])
        self.assertNotIn('旧绑索', str(answer))
        self.assertIn('已撤回', answer['answer'])

    def test_M088_M089_missing_effective_interval_is_not_late_knowledge(self):
        self.add(self.claim, '背扣挂靠', self.stamp(4), known=self.stamp(6))
        for date in ('4月3日', '4月3日23:59:59', '4月3日晚上'):
            row = self.ask(date + '幕布固定采用哪个方案？')
            self.assertEqual(row['method'], 'missing')
            self.assertIn('生效记录', row['answer'])
            self.assertFalse(row['injected'])
            self.assertNotRegex(str(row), '背扣挂靠|history-fixture|04-04|04-06')
        self.assertEqual(self.ask('4月4日零点幕布固定用什么方案？只答方案名。')['answer'], '背扣挂靠')
        known = self.ask('4月4日幕布固定当时能确认吗？')
        self.assertIn('当时无法确认', known['answer'])
        self.assertNotIn('生效记录', known['answer'])
        both = self.ask('4月3日和现在幕布固定分别用什么方案？')
        self.assertRegex(both['answer'], '待核验.*当前采用背扣挂靠')
        self.add(self.claim, None, self.stamp(7), action='withdraw')
        self.assertIn('撤回', self.ask('4月3日幕布固定采用哪个方案？')['answer'])

    def test_M088_M091_duration_uses_only_an_exact_scoped_historical_subject(self):
        claim = Claim('清洗时长', 'decision', branch='west')
        early = self.add(claim, '四十八分钟', self.stamp(3, '11:00'))
        later = self.add(claim, '2小时', self.stamp(5), action='change')
        query = '4月4日西馆那边，清洗时长定了多久？只给时长，没有依据就答待核验。'

        def ask(text):
            return self.ask(text, branch='west', labels=('西馆',))

        self.assertIn('适用范围', self.ask(query, branch='west')['answer'])
        self.assertIn('适用范围', self.ask(query.replace('4月4日', '4月2日'), branch='west')['answer'])
        self.assertIn('生效记录', ask(query.replace('4月4日', '4月2日'))['answer'])
        self.assertIn('具体时刻', ask(query.replace('4月4日', '4月3日'))['answer'])
        self.assertEqual(ask(query)['injected'], [early])
        self.assertEqual(ask(query)['answer'], '四十八分钟')
        self.assertEqual(ask(query.replace('4月4日', '4月6日'))['injected'], [later])
        for bad in (query.replace('清洗时长', '清洗方式'), query.replace('西馆', '东馆'),
                    query.replace('只给时长', '只给材质'), query.replace('待核验', '当前值')):
            self.assertFalse(ask(bad)['injected'], bad)
        self.add(Claim('西馆那边，清洗时长', 'decision', branch='west'), '15分钟', self.stamp(1))
        self.assertFalse(ask(query)['injected'])

    def test_M088_duration_rejects_other_properties_or_malformed_values(self):
        for n, value in enumerate(('两公斤', '十二点', '每隔十分钟', '三小时或五小时', '30分钟后改用其他规则', '0小时')):
            name = f'工序{n}时长'
            self.add(Claim(name, 'decision'), value, self.stamp(2))
            row = self.ask(f'4月4日{name}定了多久？只给时长。')
            self.assertIn('所问属性', row['answer'])
            self.assertNotIn(value, str(row))
            self.assertFalse(row['injected'])
