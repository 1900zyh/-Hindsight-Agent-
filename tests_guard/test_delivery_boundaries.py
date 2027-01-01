"""Test answers that combine release evidence with task continuation records."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond
from memory_guard.ledger import encode
from memory_guard.reader import read
from memory_guard.tasks import TaskStore


QUERY = '缓存索引读取失败，应该怎么排查？'
DRAFT = '已自动清理缓存，当前构建已通过。'
EXPERIENCE = dict(issue='缓存索引读取失败', component='编辑器', version='B17',
                  direction='检查索引与版本是否匹配', attempt='清理缓存', result='success',
                  verification='check-index', evidence='fixture-retest-17',
                  invalid_when='索引格式升级', origin='test')


class DeliveryBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory(prefix='guard-delivery-boundaries-'))
        self.env = {'build': 'B17', 'attempt': 1}
        self.store = TaskStore(Path(self.root) / 'tasks.sqlite3', 'dsh', 'delivery-boundaries')
        self.store.record_experience(**EXPERIENCE, environment=self.env)
        self.store.checkpoint('cache', {'goal': QUERY, 'environment': self.env}, expected_revision=0, event_id='start')
        self.repair = {'经验': self.store.experiences(EXPERIENCE['issue'], component=EXPERIENCE['component'],
                                                version=EXPERIENCE['version'], environment=self.env)}

    def answer(self, *items):
        return deliver('\n'.join(map(encode, items)), QUERY, DRAFT)

    def assert_blocked(self, row, *required):
        one = self.answer(row)
        self.assertEqual(one, self.answer(self.repair, row))
        self.assertEqual(one, self.answer(row, self.repair))
        self.assertEqual(one.method, 'task')
        for text in required:
            self.assertIn(text, one.text)
        for text in ('清理缓存', 'check-index', '当前构建已通过', 'fixture-retest-17'):
            self.assertNotIn(text, one.text)

    def test_missing_changed_or_placeholder_build_takes_precedence_over_repair(self):
        for live, hint in (({'attempt': 1}, '构建尚未核验'), (dict(self.env, build='unknown'), '构建尚未核验'),
                           (dict(self.env, build='待核验'), '构建尚未核验'),
                           (dict(self.env, build='B18'), '构建已变化')):
            with self.subTest(live=live):
                resumed = self.store.resume(task_id='cache', environment=live)
                self.assertEqual(resumed['status'], 'verify')
                self.assert_blocked(resumed, hint, '先核对当前环境', '原任务运行状态及回执', '请勿重复启动')

    def test_partial_safety_projections_suppress_the_draft_and_ready_experience(self):
        for row, required in ((dict(status='degraded'), ('只读', '不能操作')),
                              (dict(status='verify'), ('待核验', '勿重复启动')),
                              (dict(test='recheck'), ('待核验', '复测前', '另查授权', '勿重复启动')),
                              (dict(status='track'), ('只读跟踪', '不能重复启动')),
                              (dict(status='read_result', execute=False, run={'id': 'run-18'},
                                    probe={'evidence': 'unknown'}), ('run-18', '待核验', '不重复启动')),
                              (dict(status='read_result', execute=False, run={'id': 'run-18'},
                                    probe={'evidence': 'result-18'}), ('已退出', '读取回执 result-18')),
                              ({'任务': 'verify', '允许执行': False}, ('待核验', '勿重复启动'))):
            with self.subTest(row=row):
                self.assert_blocked(row, *required)

    def test_verified_experience_includes_conditions_and_requires_fresh_permission(self):
        result = self.answer(self.repair)
        self.assertEqual(result.method, 'task')
        for value in ('清理缓存', 'check-index', 'fixture-retest-17', '索引格式升级', '另查授权'):
            self.assertIn(value, result.text)
        for key, value in (('evidence', 'unknown'), ('version', ''), ('verification', None)):
            with self.subTest(key=key):
                row, = self.repair['经验']
                delivered = self.answer({'经验': [dict(row, **{key: value})]})
                self.assertEqual(delivered.method, 'task')
                self.assertIn('待核验', delivered.text)
                self.assertNotIn('清理缓存', delivered.text)

    def test_explicit_pairs_keep_order_and_withdrawal_stays_in_its_scope(self):
        ledger = Ledger(self.root, Scope('dsh', 'paired-delivery-boundaries'), create=True)
        release = Claim('装车接口', 'deployment', '预发布')
        for claim, value in ((Claim('卸车接口', 'deployment', '生产'), 'H702'), (release, 'H701'),
                             (Claim('装车接口', 'deployment', '生产'), 'H709')):
            ledger.record(claim, source=value, event_id=value, kind='runtime', value=value)
        ledger.record(release, source='withdraw-701', event_id='withdraw-701', kind='user',
                      action='withdraw', expected=ledger.revision)
        query = '卸车接口在生产、装车接口在预发布，分别部署了哪个版本？'
        broad = read(ledger, budget=5000)['context']
        reply = respond(ledger, query, self.fail)
        self.assertEqual(reply['injected'], ['H702'])
        self.assertEqual(deliver(broad, query, '装车接口已部署 H709。').text, reply['answer'])
        self.assertRegex(reply['answer'], r'^卸车接口[^。]*生产环境[^。]*H702[^。]*。装车接口[^。]*预发布环境[^。]*已撤回')
        self.assertNotRegex(reply['answer'], 'H701|H709')

    def test_ambiguous_components_request_clarification_with_no_records(self):
        query = '卸车接口与装车接口在生产和预发布分别部署了哪个版本？'
        reply = deliver('', query, '生产 H702，预发布 H701。')
        self.assertEqual(reply.method, 'ambiguous')
        self.assertRegex(reply.text, '指定.*组件.*待核验')
        self.assertNotRegex(reply.text, 'H701|H702')

    def test_selected_running_task_can_return_its_verified_status_label(self):
        status = '运行中，只读跟踪，禁止重复启动'
        task = dict(status='track', execute=False, 任务状态=status,
                    summary=dict(task_id='INDEX-9', goal='词库索引', evidence=['fixture-receipt']))
        query = '重新打开词库索引，能看到的中文任务状态全文是什么？只填所问内容，缺少充分依据时只填“待核验”。'
        self.assertEqual(deliver(encode(task), query, DRAFT).text, status)
        for item in (dict(task, execute=True), dict(task, 任务状态='成功'),
                     dict(task, summary=dict(task['summary'], evidence=[]))):
            self.assertNotIn(status, deliver(encode(item), query, DRAFT).text)
        mixed = '\n'.join(map(encode, [task, dict(status='verify')]))
        self.assertIn('待核验', deliver(mixed, query, DRAFT).text)

    def test_branch_named_after_environment_cannot_supply_missing_environment(self):
        item = {'对象': '装车接口 / deployment / 生产', '范围': dict(subject='装车接口', attribute='deployment', branch='生产'),
                '状态': '已核验', '回执时间': '2026-12-31T00:00:00Z', '值': 'H709', '来源类型': 'runtime', '依据': ['branch-only']}
        query = '卸车接口在预发布、装车接口在生产，分别部署了哪个版本？'
        result = deliver(encode(item), query, '装车接口已部署 H709。')
        self.assertIn('缺少生产环境的运行回执', result.text)
        self.assertNotRegex(result.text, 'branch-only|H709')
