"""Exercise scoped short answers using only temporary project ledgers."""
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond
from memory_guard.reader import read


class ExactFieldTests(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(TemporaryDirectory())
        self.store = self.project('one')

    def project(self, name):
        return Ledger(self.home, Scope('codex', name), create=True, clock=lambda: 1000)

    def write(self, claim, value, kind='test', *, db=None, **options):
        db = db or self.store
        event = f'{db.scope.project}-{db.revision}'
        db.record(claim, event_id=event, source='source-' + event, value=value,
                  kind=kind, expected=db.revision, **options)

    def test_M013_M035_single_verdict_preserves_source_explanation_and_scope(self):
        claim = Claim('分拣', 'acceptance', '预发布', build='K9', attempt='3')
        for name, value in (('one', '失败'), ('two', '通过')):
            db = self.project(name)
            self.write(claim, value, db=db, aliases=['拣选'])
            for question in ('分拣预发布 K9 第三轮测试结果？只写结论。', '拣选 K9 重试 3 验收结果？只答结果。',
                             '分拣预发布版本 Ｋ９ 第 ３ 回测试结论？仅返回测试结论。'):
                with self.subTest(project=name, question=question):
                    result = respond(db, question, self.fail)
                    self.assertEqual(result['answer'], value)
                    self.assertEqual(result['injected'], [f'source-{name}-0'])
                    for detail in ('预发布', 'K9', '"attempt":"3"', f'source-{name}-0'):
                        self.assertIn(detail, result['context'])
            full = respond(db, '分拣 K9 第3次验收结果，给出依据。', self.fail)
            self.assertIn('K9 第 3 次测试' + value, full['answer'])
            self.assertIn('source-' + name, full['answer'])

    def test_M013_M035_unrelated_receipt_cannot_fill_a_missing_field(self):
        self.write(Claim('分拣', 'acceptance', '预发布', build='K9', attempt='3'), '通过')
        previous = read(self.store, '分拣')['context']
        for qualifier in ('分拣生产 K9 第三轮', '分拣 K9 重试2', '分拣 K90 第三次', '分拣 90 第三次',
                          '分拣 K9 第2回', '分拣 K9 第 2 次和第 3 次', '包装 K9 第三次'):
            query = qualifier + '测试结果如何？只答结论。'
            with self.subTest(query=query):
                result = respond(self.store, query, self.fail)
                self.assertEqual(result['injected'], [])
                self.assertEqual(result['answer'], '待核验')
                self.assertIn('测试回执', result['reason'])
                self.assertIn('勿凭旧记录执行', result['context'])
                self.assertEqual(deliver(previous, query, '通过').text, '待核验')

    def test_M013_M035_numeric_build_cannot_select_the_same_numbered_attempt(self):
        for attempt, value in (('2', '失败'), ('3', '通过')):
            self.write(Claim('送料', 'acceptance', build='3', attempt=attempt), value)
        self.assertIn('待核验', respond(self.store, '送料 构建 3 测试结果如何？', self.fail)['answer'])
        for attempt, value in (('2', '失败'), ('3', '通过')):
            query = f'送料 构建 3 第 {attempt} 次测试结论？只答结论。'
            self.assertEqual(respond(self.store, query, self.fail)['answer'], value)
        self.assertEqual(respond(self.store, '送料 4 第三次测试结论？只答结论。', self.fail)['answer'], '待核验')

    def test_M012_M092_M093_single_verdict_never_suppresses_safety_notices(self):
        claim = Claim('探针', 'acceptance', build='Y18', attempt='2')
        query = '探针 Y18 第2次测试结果？只答结论。'
        self.write(Claim('探针', '备注'), '校验开始', 'world')
        self.write(claim, '通过')
        valid = read(self.store, query)['context']
        self.assertIn('超时', deliver('部分来源查询超时。\n' + valid, query, '通过').text)
        self.write(claim, '失败')
        self.assertIn('证据冲突', respond(self.store, query, self.fail)['answer'])
        self.write(claim, None, 'user', action='withdraw')
        self.assertIn('已撤回', respond(self.store, query, self.fail)['answer'])

    def test_M005_M095_broad_snapshot_rechecked_before_version_answer(self):
        self.write(Claim('北区', 'version'), 'W14', 'world')
        self.write(Claim('北区', 'deployment', '生产'), 'W13', 'runtime')
        self.write(Claim('北区', 'code'), 'W15', 'commit')
        self.write(Claim('北区', '发布尝试', '预发布'), 'W16 部署失败', 'failure')
        broad = read(self.store, '北区')['context']
        for query in ('南区版本号是多少？只答版本号。', '南区生产版本号是多少？只答版本号。',
                      '南区代码和生产版本是多少？'):
            text = deliver(broad, query, 'W13').text
            self.assertNotRegex(text, 'W1[3-6]')
            self.assertIn('待核验', text)

    def test_M012_M095_missing_runtime_and_withdrawal_keep_inline_explanations(self):
        query = '计费生产版本号是多少？只答版本号。'
        for with_code in (False, True):
            if with_code:
                self.write(Claim('计费', 'code'), 'E901', 'commit')
            result = respond(self.store, query, self.fail)
            self.assertIn('运行回执', result['answer'])
            self.assertIn('待核验', result['answer'])
            self.assertNotIn('E901', result['answer'])
        choice = Claim('寄送', 'decision')
        self.write(choice, '次日', 'decision')
        self.write(choice, None, 'user', action='withdraw')
        result = respond(self.store, '寄送方案名是什么？只写方案名。', self.fail)
        self.assertIn('已撤回', result['answer'])
        self.assertIn('不能', result['answer'])
        self.assertNotIn('次日', result['answer'])

    def test_M011_M052_request_for_an_id_must_not_return_the_reason_or_another_record(self):
        self.write(Claim('排版', 'decision'), '横排', 'decision', reason='便于校对')
        self.write(Claim('装订', 'decision'), '胶装', 'decision')
        self.write(Claim('排版', '库存'), '样张', 'world')
        for field, expected in (('依据编号', 'source-one-0'), ('修订编号', 'one-0'), ('理由', '便于校对')):
            response = respond(self.store, '排版决定为什么更改？只填' + field, self.fail)
            self.assertEqual(response['answer'], expected)
        for query in ('排版的版本号？只答依据编号。', '不存在的决定，给出理由，只填依据编号。'):
            self.assertIn('待核验', respond(self.store, query, self.fail)['answer'])
        self.assertIn('超时', deliver('部分来源查询超时。\n' + read(self.store, '排版')['context'],
                                   '排版决定只答依据编号。', '错误').text)

    def test_M034_M051_authorization_source_is_never_an_ordinary_receipt(self):
        from memory_guard.tasks import TaskStore
        store = TaskStore(self.store.directory / 'tasks.sqlite3', 'codex', 'one')
        store.checkpoint('PX-47', dict(goal='筛选图纸', evidence=['layout-01'], authorization_source='reply-55'),
                         expected_revision=0, event_id='first')
        for requested, expected in (('授权来源编号', 'reply-55'), ('依据编号', 'layout-01')):
            answer = respond(self.store, '继续任务 PX-47，只填' + requested, self.fail)
            self.assertEqual(answer['answer'], expected)
        self.write(Claim('绘图', 'decision'), '采用蓝色', 'decision')
        for query in ('绘图授权只填依据编号。', '绘图由谁审批？只答批准人。', '继续 PX-47，只答授权状态。'):
            reply = respond(self.store, query, lambda *_: '已授权')
            self.assertIn('待核验', reply['answer'])
            self.assertNotRegex(reply['answer'], '已授权|layout-01|source-one-0')

    def test_M051_named_approval_cannot_be_borrowed_by_a_different_action(self):
        from memory_guard.ledger import encode
        context = encode({'提议清单': [dict(提议='校对', 授权状态='已授权', status='approved', source='action-1'),
                                      dict(提议='外发', 授权状态='未获授权', status='blocked')]})
        self.assertEqual(deliver(context, '校对只答授权来源编号。').text, 'action-1')
        self.assertEqual(deliver(context, '外发只答授权状态。', '已授权').text, '未获授权')
        self.assertIn('待核验', deliver(context, '归档只答授权状态。', '已授权').text)

    def test_M013_M035_prioritize_receipt_metadata_over_verdict(self):
        self.write(Claim('工作台', 'acceptance', build='M8', attempt='1'), '失败')
        self.write(Claim('工作台', 'deployment', '生产'), 'M6', 'runtime')
        for part, expected in (('M8 第一次测试结果', 'source-one-0'), ('生产版本号', 'source-one-1')):
            self.assertEqual(respond(self.store, '工作台' + part + '？只答依据编号。', self.fail)['answer'], expected)
