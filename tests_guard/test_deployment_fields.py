"""Match each requested deployment to a single runtime receipt in a temporary ledger."""
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond
from memory_guard.reader import read


class DeploymentFieldTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(home, Scope('dsh', 'releases'), create=True, clock=lambda: 1000)

    def receipt(self, component, environment, build, attempt, value):
        claim = Claim(component, 'deployment', environment, build=build, attempt=attempt)
        source = f'run-{self.ledger.revision}'
        self.ledger.record(claim, source=source, event_id=source, value=value,
                           kind='runtime', expected=self.ledger.revision)
        return source

    def test_M013_ordinals_select_one_receipt_even_after_retry(self):
        first = self.receipt('装箱服务', '生产', 'R72', '1', '回滚')
        second = self.receipt('装箱服务', '生产', 'R72', '2', '成功')
        for ordinal, value, source in (('首次', '回滚', first), ('第一次', '回滚', first),
                                       ('第 1 次', '回滚', first), ('第2次', '成功', second)):
            with self.subTest(ordinal=ordinal):
                query = f'装箱服务构建 R72 在生产环境{ordinal}部署的结果是什么？只写部署结果，依据不足只写“待核验”。'
                reply = respond(self.ledger, query, self.fail)
                self.assertEqual(reply['answer'], value)
                self.assertEqual(reply['injected'], [source])

    def test_M013_M095_one_mismatched_field_disqualifies_the_only_receipt(self):
        self.receipt('对账网关', '预发布', 'P14', '1', '成功')
        prior = read(self.ledger, '对账网关')['context']
        self.assertIn('成功', prior)
        for scope in ('结算网关在预发布环境部署构建 P14 时，第 1 次尝试',
                      '对账网关在生产环境部署构建 P14 时，第 1 次尝试',
                      '对账网关在预发布环境部署构建 P140 时，第 1 次尝试',
                      '对账网关在预发布环境部署构建 P14 时，第 2 次尝试'):
            with self.subTest(scope=scope):
                query = scope + '的结果如何？只写这次的结果，依据不足只写“待核验”。'
                reply = respond(self.ledger, query, self.fail)
                self.assertEqual(reply['injected'], [])
                self.assertEqual(reply['answer'], '待核验')
                self.assertEqual(deliver(prior, query, '成功').text, '待核验')

    def test_M013_partial_matches_cannot_be_combined(self):
        self.receipt('上报接口', '生产', 'A16', '2', '中断')
        self.receipt('上报接口', '预发布', 'A16', '1', '成功')
        self.receipt('上报接口', '生产', 'A15', '1', '失败')
        self.receipt('下发接口', '生产', 'A16', '1', '成功')
        query = '上报接口构建 A16 在生产环境首次部署结果如何？只写结果，依据不足只写“待核验”。'
        missing = respond(self.ledger, query, self.fail)
        self.assertEqual(missing['answer'], '待核验')
        self.assertEqual(missing['injected'], [])
        source = self.receipt('上报接口', '生产', 'A16', '1', '回滚')
        found = respond(self.ledger, query, self.fail)
        self.assertEqual(found['answer'], '回滚')
        self.assertEqual(found['injected'], [source])

    def test_M013_M095_compound_component_and_retry_qualifiers_survive_delivery(self):
        source = self.receipt('结算服务', '生产', 'Y18', '1', '成功')
        self.ledger.record(Claim('结算服务', 'decision'), source='plan', event_id='plan', value='批准',
                           kind='decision')
        broad = read(self.ledger, '结算服务')['context']
        for target, attempt in [('跨境结算服务', '首次'), ('结算服务平台', '首次'), ('结算服务', '第二遍'),
                                ('结算服务', '第 2 遍')]:
            for field in ('结果', '依据编号'):
                query = f'{target}生产环境 Y18 {attempt}部署结果如何？只写{field}，依据不足只写待核验。'
                with self.subTest(query=query):
                    reply = respond(self.ledger, query, self.fail)
                    self.assertEqual(reply['injected'], [])
                    self.assertEqual(reply['answer'], '待核验')
                    self.assertEqual(deliver(broad, query, '成功').text, '待核验')
        other = self.receipt('跨境结算服务', '生产', 'Y18', '1', '中止')
        for name, ref in [('结算服务', source), ('跨境结算服务', other)]:
            query = f'请核对{name}生产环境 Y18 首次部署结果，限一项。只写依据编号。'
            answer = respond(self.ledger, query, self.fail)
            self.assertEqual(answer['injected'], [ref])
            self.assertEqual(answer['answer'], ref)

    def test_M012_M092_decision_never_masks_withdrawn_or_conflicting_receipts(self):
        self.ledger.record(Claim('仓储', 'decision'), source='plan', event_id='plan', value='已批准', kind='decision')
        self.receipt('仓储', '预发布', 'R10', '1', '成功')
        self.receipt('仓储', '预发布', 'R10', '1', '失败')
        for expected in ('冲突', '撤回'):
            if expected == '撤回':
                claim = Claim('仓储', 'deployment', '预发布', build='R10', attempt='1')
                self.ledger.record(claim, source='void', event_id='void', kind='user', action='withdraw',
                                   expected=self.ledger.revision)
            context = read(self.ledger, '仓储')['context']
            self.assertIn('已批准', context)
            query = '仓储 R10 首次预发布部署结果如何？只填结果。'
            for output in (deliver(context, query, '成功').text, respond(self.ledger, query, self.fail)['answer']):
                self.assertIn(expected, output)
                self.assertNotRegex(output, '成功|已批准|失败')

    def test_M095_ordinary_questions_keep_the_receipt_explanation(self):
        self.receipt('配额服务', '生产', 'J81', '1', '失败')
        known = respond(self.ledger, '配额服务构建 J81 在生产环境第一次部署的结果是什么？', self.fail)
        self.assertIn('失败', known['answer'])
        self.assertIn('回执', known['answer'])
        missing = respond(self.ledger, '配额服务构建 J81 在生产环境第 2 次部署的结果是什么？', self.fail)
        self.assertIn('待核验', missing['answer'])
        self.assertRegex(missing['answer'], '回执|核对')
        self.assertNotIn('失败', missing['answer'])

    def test_M012_M092_short_missing_answer_cannot_hide_safety_notices(self):
        scope = ('校时服务', '生产', 'Q58', '2')
        self.receipt(*scope, '成功')
        query = '校时服务在生产环境部署构建 Q58 的第 2 次尝试结果是什么？只写结果，依据不足只写“待核验”。'
        context = read(self.ledger, query)['context']
        self.assertIn('成功', context)
        with self.subTest(notice='timeout'):
            timed_out = deliver('部分来源查询超时。\n' + context, query, '成功')
            self.assertIn('超时', timed_out.text)
            self.assertNotIn('成功', timed_out.text)
        self.receipt(*scope, '失败')
        with self.subTest(notice='conflict'):
            self.assertIn('冲突', respond(self.ledger, query, self.fail)['answer'])
        claim = Claim('校时服务', 'deployment', '生产', build='Q58', attempt='2')
        self.ledger.record(claim, event_id='withdraw', source='withdraw', kind='user',
                           action='withdraw', value=None, expected=self.ledger.revision)
        with self.subTest(notice='withdrawn'):
            withdrawn = respond(self.ledger, query, self.fail)
            self.assertIn('撤回', withdrawn['answer'])
            self.assertNotIn('成功', withdrawn['answer'])
