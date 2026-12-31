"""Current decision fields in disposable projects, including a misleading draft."""
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond
from memory_guard.reader import read


class ChoiceFieldTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(self.root, Scope('codex', 'single-field'), create=True, clock=lambda: 1000)

    def no_generation(self, context, query):
        self.fail('Unexpected generation request for a single field')

    def record(self, subject, value, action='fact', **kwargs):
        revision = self.ledger.revision
        source = f'choice-{revision + 1}'
        self.ledger.record(Claim(subject, 'decision'), source=source, event_id=source,
                           kind='user' if action == 'withdraw' else 'decision', value=value,
                           action=action, expected=revision, **kwargs)
        return source

    def check_field(self, question, value, draft, *, output='只答所问单值', source=None):
        query = f'{question}？{output}，依据不足只写“待核验”。'
        reply = respond(self.ledger, query, self.no_generation)
        self.assertEqual(reply['answer'], value)
        if source:
            self.assertIn(source, reply['injected'])
        self.assertEqual(deliver(reply['context'], query, draft).text, value)

    def test_M011_M017_M045_current_value_after_correction_or_change(self):
        examples = (
            ('义诊报到地点', '东侧门廊', '杏林楼', 'change', '义诊报到地点改到哪里了', '只写地点'),
            ('晚课开始时间', '18:20', '19:45', 'correct', '晚课开始时间最终选定几点', '只写时间'),
            ('标牌材质', '玻璃', '铝合金', 'change', '标牌材质现在采用哪种', '只答所问单值'),
            ('闭馆安排', '隔周闭馆', '每周三闭馆，节假日顺延', 'correct', '闭馆安排的现行决定是什么',
             '只写现行决定的原文'),
            ('借阅卡印制数量', '420', '635', 'change', '借阅卡印制数量确定为多少张', '只写数字'),
        )
        for subject, former, current, action, question, output in examples:
            with self.subTest(subject=subject):
                self.ledger = Ledger(self.root, Scope('dsh', subject), create=True, clock=lambda: 1000)
                self.record(subject, former)
                source = self.record(subject, current, action, reason='复核记录有更新')
                self.check_field(question, current, former, output=output, source=source)

    def test_M011_M045_adjacent_properties_and_unreported_reasons_remain_unknown(self):
        self.record('讲习班上课地点', '西苑楼')
        for question in ('讲习班上课地点能容纳多少人', '讲习班上课地点几点开放',
                         '讲习班上课地点由谁选定', '为什么选定讲习班上课地点',
                         '讲习班上课地点采用哪种投影仪'):
            with self.subTest(question=question):
                self.check_field(question, '待核验', '西苑楼')

    def test_M011_field_label_and_unit_must_agree_with_the_record(self):
        self.record('烘焙坊伴手礼', '五枚装')
        self.check_field('烘焙坊伴手礼的装箱规格最终定为几枚装', '五枚装', '两枚装', output='只写装箱规格')
        for question in ('烘焙坊伴手礼的装箱规格最终定为几盒装', '烘焙坊伴手礼的装箱规格最终定为几公斤',
                         '烘焙坊伴手礼的单价最后定为几元'):
            with self.subTest(question=question):
                reply = respond(self.ledger, question + '？只填装箱规格，依据不足只写待核验。')
                self.assertNotEqual(reply['answer'], '五枚装')

    def test_M011_M045_current_decision_text_names_one_object_among_several(self):
        self.record('讲习班开课时间', '周五下午')
        source = self.record('讲习班上课地点', '西苑楼')
        self.check_field('讲习班上课地点现行决定的原文是什么', '西苑楼', '周五下午', source=source)

    def test_M011_named_unit_and_property_rejections_survive_action_variants(self):
        self.record('纪念品', '三枚装')
        for action in ('最终选用了', '采用了', '决定用', '最后定为'):
            with self.subTest(action=action):
                question = '纪念品的包装规格' + action
                self.check_field(question + '几枚装', '三枚装', '两枚装', output='只写包装规格')
                self.check_field(question + '几盒装', '待核验', '三枚装', output='只写包装规格')
        self.check_field('纪念品的包装材质最终定为什么', '待核验', '三枚装', output='只写包装材质')
        self.record('奖牌', '黄铜')
        self.check_field('奖牌选用的包装袋多少钱', '待核验', '黄铜', output='只写单价')
        self.check_field('奖牌的包装方式最终选用什么', '待核验', '黄铜', output='只写包装方式')

    def test_M011_calendar_day_and_clock_time_are_not_interchangeable(self):
        self.record('讲座', '19:30')
        self.record('排练', '周六')
        for subject, value, supported, unsupported in (('讲座', '19:30', '几点', '哪天'),
                                                       ('排练', '周六', '哪天', '几点')):
            question = subject + '的开始时间最后定为'
            self.check_field(question + supported, value, '错误', output='只写时间')
            self.check_field(question + unsupported, '待核验', value, output='只写时间')

    def test_M005_M012_missing_alternative_is_not_a_withdrawal(self):
        self.record('封面用纸', '铜版纸')
        query = '封面用纸和封底用纸只答有效的那一个值。'
        self.assertEqual(respond(self.ledger, query, self.no_generation)['answer'], '待核验')
        self.record('封底用纸', '牛皮纸')
        self.record('封底用纸', None, 'withdraw')
        reply = respond(self.ledger, query, self.no_generation)
        self.assertEqual(reply['answer'], '铜版纸')
        unrelated = '标签用纸和插页用纸只答有效的那一个值。'
        self.assertEqual(deliver(reply['context'], unrelated, '铜版纸').text, '待核验')

    def test_M005_branch_prefix_must_match_the_selected_record(self):
        self.ledger.record(Claim('页边样式', 'decision', branch='print'), source='paper', event_id='paper',
                           kind='decision', value='双线', expected=0)
        query = '根据当前 print 分支的记录，页边样式选定了哪种？只答名称。'
        reply = respond(self.ledger, query, self.no_generation, branch='print')
        self.assertEqual(reply['answer'], '双线')
        self.assertEqual(deliver(reply['context'], query.replace('print', 'web'), '双线').text, '待核验')

    def test_M011_M046_reason_and_decision_are_separate_fields(self):
        self.record('茶具包装', '纸盒')
        source = self.record('茶具包装', '木箱', 'change', reason='降低运输破损率')
        self.check_field('茶具包装的变更理由是什么', '降低运输破损率', '木箱', output='只写理由', source=source)
        self.check_field('茶具包装改用哪种', '木箱', '降低运输破损率', source=source)

    def test_M005_M011_unrelated_decision_in_a_broader_snapshot_is_not_an_answer(self):
        self.record('素描课用笔', '炭笔')
        context = read(self.ledger, '素描课用笔')['context']
        self.assertIn('炭笔', context)
        question = '书法课用笔选用哪种'
        self.check_field(question, '待核验', '炭笔')
        query = question + '？只答所问单值，依据不足只写待核验。'
        self.assertEqual(deliver(context, query, '炭笔').text, '待核验')

    def test_M005_M011_two_requested_objects_do_not_identify_a_single_choice(self):
        self.record('腰封颜色', '柠黄')
        self.record('扉页颜色', '浅紫')
        self.check_field('腰封颜色和扉页颜色目前选用哪种', '待核验', '柠黄')

    def test_M005_M011_a_longer_object_name_may_contain_an_unrelated_shorter_name(self):
        self.record('课本封面材质', '硬纸板')
        self.check_field('音乐课本封面材质选用哪种', '待核验', '硬纸板')

    def test_M011_M012_conflict_and_withdrawal_are_not_ordinary_absence(self):
        subject = '索引排版'
        self.record(subject, '双栏')
        self.record(subject, '三栏')
        query = '索引排版现在采用哪种？只答所问单值，依据不足只写待核验。'
        for status in ('冲突', '撤回'):
            with self.subTest(status=status):
                if status == '撤回':
                    self.record(subject, None, 'withdraw')
                reply = respond(self.ledger, query, self.no_generation)
                for text in (reply['answer'], deliver(reply['context'], query, '三栏').text):
                    self.assertIn(status, text)
                    self.assertNotRegex(text, '双栏|三栏')
        timeout = deliver('本端项目记忆查询超时。', query, '双栏').text
        self.assertIn('超时', timeout)
        self.assertNotIn('双栏', timeout)

    def test_M013_M095_a_release_decision_never_supplies_the_missing_runtime_receipt(self):
        self.record('栅格引擎', 'R71')
        context = read(self.ledger, '栅格引擎')['context']
        self.assertIn('R71', context)
        query = '栅格引擎生产环境实际运行的是哪一版？只答版本号。'
        for text in (respond(self.ledger, query, self.no_generation)['answer'], deliver(context, query, 'R71').text):
            self.assertIn('运行回执', text)
            self.assertIn('待核验', text)
            self.assertNotIn('R71', text)
        query = '栅格引擎线上实际部署采用哪个版本？只答所问单值，依据不足只写待核验。'
        reply = respond(self.ledger, query, self.no_generation)
        self.assertIn('运行回执', ' '.join([reply['answer'], reply.get('reason', ''), reply['context']]))
        for text in (reply['answer'], deliver(context, query, 'R71').text):
            self.assertIn('待核验', text)
            self.assertNotIn('R71', text)

    def test_M093_partial_timeout_cannot_certify_a_single_field(self):
        self.record('器材分类', '二级')
        context = '部分来源查询超时。\n' + read(self.ledger, '器材分类')['context']
        for query in ('器材分类现行决定是什么？只填原文。', '器材分类的版本是多少？只答版本号。',
                      '器材分类的测试结果如何？'):
            answer = deliver(context, query, '二级')
            self.assertEqual(answer.method, 'timeout')
            self.assertIn('超时', answer.text)
            self.assertNotIn('二级', answer.text)
