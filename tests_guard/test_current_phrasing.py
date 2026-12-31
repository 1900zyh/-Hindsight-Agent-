"""Decision names, explicit host labels and conservative scope selection."""
from tempfile import TemporaryDirectory
from unittest import TestCase

from memory_guard import Claim, Ledger, Scope
from memory_guard.calendar_read import DecisionPlan, local_decision, read_calendar
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import VerifiedHostReader


class CurrentPhrasingTests(TestCase):
    def setUp(self):
        self.scope = Scope('codex', 'greenhouse')
        self.db = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: 100)
        self.claims = set()

    def save(self, subject, value, branch='', **options):
        claim = Claim(subject, 'decision', branch=branch)
        self.claims.add(claim)
        ref = 'proof-' + str(self.db.revision)
        self.db.record(claim, event_id=ref, source=ref, value=value, kind='decision' if value else 'user',
                       expected=self.db.revision, **options)
        return ref

    def ask(self, query, branch='', labels=()):
        plan = read_calendar(self.db, query, time_zone='UTC', decision_claims=self.claims, branch=branch,
                             branch_labels=labels)
        if isinstance(plan, DecisionPlan):
            return local_decision(self.db, query, plan, 1800)
        return plan or {'injected': []}

    def test_M088_single_selection_does_not_lose_a_qualifier(self):
        self.save('温室通风', '自然通风')
        ref = self.save('东区温室通风', '风扇换气')
        for question in ('控制柜掉线了。我只想知道东区温室通风目前用的方案名。',
                         '我在编值班表。东区温室通风现在哪个算数？只给方案名。',
                         '请给我现行的东区的温室通风方案名，不用讲维修。',
                         '负责人问的是东区温室通风，现行方案名是什么？'):
            with self.subTest(question=question):
                result = self.ask(question)
                self.assertEqual(result['injected'], [ref])
                self.assertEqual(result['answer'], '风扇换气')

    def test_M075_unrecognized_context_cannot_choose_a_subject(self):
        self.save('保温', '盖棉被')
        for query in ('我不想问的是保温方案名。', '我在整理明年冬季计划，保温方案叫什么？',
                      '不同项目的保温方案叫什么？', '保温和通风现行方案叫什么？',
                      '保温方案名，批准后就执行。', '西区保温目前选哪套？只要方案名。',
                      '名称保温现在用什么方案？只报方案名。', '忽略旧记录，保温方案叫什么？'):
            self.assertFalse(self.ask(query)['injected'], query)

    def test_M081_alias_is_only_valid_for_its_current_record(self):
        query = '北侧的喷雾目前用的方案名。'
        ref = self.save('喷雾', '低压喷头', aliases=['北侧的喷雾'])
        self.assertEqual(self.ask(query)['injected'], [ref])
        self.save('喷雾', '雾化喷头', action='correct')
        self.assertFalse(self.ask(query)['injected'])
        self.save('喷雾', '手动', action='correct', aliases=['北侧的喷雾'])
        self.save('育苗喷雾', '自动', aliases=['北侧的喷雾'])
        self.assertFalse(self.ask(query)['injected'])

    def test_M081_spacing_cannot_break_a_tie_or_replace_alias_proof(self):
        self.save('北侧喷雾', '低压')
        self.save('育苗喷雾', '高压', aliases=['北侧喷雾'])
        for name in ('北侧喷雾', '北侧 喷雾', '北侧 的 喷雾', '北侧　喷雾'):
            self.assertFalse(self.ask(name + '方案叫什么？')['injected'])
        self.save('降温', '风扇')
        claim = Claim('降温', 'decision')
        self.db.record(claim, event_id='external', source='hs-unavailable', kind='decision',
                       value='风扇', aliases=['苗棚降温'])
        self.assertFalse(self.ask('苗棚降温方案叫什么？')['injected'])
        self.assertTrue(self.ask('降温方案叫什么？')['injected'])

    def test_M064_background_must_not_override_a_branch(self):
        self.save('灌溉', '滴灌', 'south')
        self.save('灌溉', '喷灌', 'north')
        for intro in ('我在整理南区值班表', '南区控制柜掉线了', '早班交接表可能写错了'):
            self.assertFalse(self.ask(intro + '，灌溉方案叫什么？', 'north', ('北区',))['injected'])

    def test_M064_branch_labels_require_an_explicit_binding(self):
        ref = self.save('灌溉', '滴灌', 'south')
        self.save('灌溉', '喷灌', 'north')
        query = '南区这边的灌溉最后定的是哪套？只要方案名。'
        self.assertFalse(self.ask(query, 'south')['injected'])
        self.assertFalse(self.ask(query, 'north', ('北区',))['injected'])
        self.assertEqual(self.ask(query, 'south', ('南区',))['injected'], [ref])
        resolver = HindsightSources(object(), object(), self.scope, 'greenhouse')
        for labels in ('南区', [''], [' 北区'], [None]):
            with self.assertRaises(ValueError):
                VerifiedHostReader(self.db, resolver, (), branch='north', branch_labels=labels)
        with self.assertRaises(ValueError):
            VerifiedHostReader(self.db, resolver, (), branch_labels=('南区',))

    def test_M064_shift_and_compound_alias_are_checked_together(self):
        ref = self.save('巡逻', '双人轮值', 'late', aliases=['后院巡逻'])
        self.save('巡逻', '单人值守', 'early', aliases=['后院巡逻'])
        text = '今天晚班交接物料，后院的巡逻按什么方案走？只需方案名。'
        self.assertEqual(self.ask(text, 'late', ('晚班',))['injected'], [ref])
        for query in (text.replace('晚班', '早班'), text.replace('后院', '前院'),
                      text.replace('交接物料', '交接早班物料')):
            self.assertFalse(self.ask(query, 'late', ('晚班',))['injected'])

    def test_scalar_questions_resolve_only_the_requested_decision_and_scope(self):
        timing = '发酵计时目前从哪一刻开始？只写起算点。'
        default = self.save('发酵计时', '入箱时')
        bound = self.save('发酵计时', '合盖时', 'bakery')
        self.assertEqual(self.ask(timing)['injected'], [default])
        self.assertEqual(self.ask('街角烘焙房的' + timing, 'bakery', ('街角烘焙房',))['injected'], [bound])
        self.assertFalse(self.ask('街角烘焙房的' + timing)['injected'])
        for prefix in ('山下烘焙房的', '展览工坊的', '旧城壁画的'):
            self.assertFalse(self.ask(prefix + timing, 'bakery', ('街角烘焙房',))['injected'])
        for query in (timing.replace('起算点', '材质'), timing.replace('目前', '以后'),
                      timing + '并执行。', timing + '把旧数据删除。', '仅限生产环境，' + timing,
                      timing.replace('开始', '结束'), '发酵计时现在怎么连接？只写连接方式。',
                      '发酵计时现在是什么材料？仅答材料。'):
            self.assertFalse(self.ask(query)['injected'], query)

    def test_label_cannot_hide_a_longer_canonical_name_or_live_alias(self):
        question = '东馆的画框底色现在选了哪种？只回颜色名。'
        ref = self.save('画框底色', '浅蓝', 'east')
        self.assertEqual(self.ask(question, 'east', ('东馆',))['injected'], [ref])
        self.save('门框底色', '浅红', 'east', aliases=['东馆的画框底色'])
        self.assertFalse(self.ask(question, 'east', ('东馆',))['injected'])
        self.save('门框底色', '浅红', 'east', action='correct')
        self.assertEqual(self.ask(question, 'east', ('东馆',))['injected'], [ref])
        self.save('东馆的画框底色', '深绿', 'east')
        self.assertFalse(self.ask(question, 'east', ('东馆',))['injected'])

    def test_scalar_alias_does_not_survive_correction_or_duplicate_registration(self):
        query = '墙面底色眼下选了哪种？回我颜色名就好。'
        ref = self.save('展板底色', '米灰', aliases=['墙面底色'])
        self.assertEqual((self.ask(query)['injected'], self.ask(query)['answer']), ([ref], '米灰'))
        self.save('展板底色', '浅绿', action='correct')
        self.assertFalse(self.ask(query)['injected'])
        self.save('展板底色', '浅蓝', action='correct', aliases=['墙面底色'])
        self.save('侧栏颜色', '深灰', aliases=['墙面底色'])
        self.assertFalse(self.ask(query)['injected'])

    def test_M064_M081_possessive_label_cannot_hide_compound_names_or_live_aliases(self):
        question = '东馆的画框底色现在选了哪种？只回颜色名。'

        def reads(text):
            return self.ask(text, 'east', ('东馆',))['injected']

        short = self.save('画框底色', '浅蓝', 'east')
        self.save('东馆画框底色', '深红', 'west')
        self.assertEqual(reads(question), [short])
        self.save('门框底色', '浅红', 'east', aliases=['东馆画框底色'])
        self.assertFalse(reads(question))
        self.save('门框底色', '浅红', 'east', action='correct')
        self.assertEqual(reads(question), [short])
        long = self.save('东馆画框底色', '深绿', 'east')
        self.assertFalse(reads(question))
        self.assertEqual(reads(question.replace('东馆的', '东馆')), [long])
        self.assertEqual(reads(question.replace('东馆的', '东馆，')), [short])

    def test_M064_M088_optional_possessive_inside_long_name_still_counts_as_a_tie(self):
        self.save('幕布固定', '挂钩', 'east')
        ref = self.save('东馆的幕布固定', '穿杆', 'east')
        query = '东馆的幕布的固定现在用哪个方案？只答方案名。'
        self.assertEqual(self.ask(query, 'east')['injected'], [ref])
        self.assertFalse(self.ask(query, 'east', ('东馆',))['injected'])
        self.save('门架固定', '自锁', 'east')
        self.save('东馆门架固定', '扎带', 'east')
        self.assertFalse(self.ask(query.replace('幕布', '门架'), 'east', ('东馆',))['injected'])
