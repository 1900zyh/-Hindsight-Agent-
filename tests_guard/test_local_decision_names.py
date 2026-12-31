"""Explicit current decision names must stay scoped even without a remote manifest."""
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock

from memory_guard import Claim, Ledger, Scope
from memory_guard.delivery import deliver, respond
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import VerifiedHostReader


class LocalDecisionNames(IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('dsh', 'ceramic-studio')
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: 100)
        self.sources = HindsightSources(object(), object(), self.scope, 'local-only')

    def save(self, subject, value, branch='', **kwargs):
        ref = 'kiln-proof-' + str(self.ledger.revision)
        self.ledger.record(Claim(subject, 'decision', branch=branch), value=value, source=ref, event_id=ref,
                           kind='decision' if value is not None else 'user', expected=self.ledger.revision, **kwargs)
        return ref

    async def host_answer(self, query, branch='', labels=()):
        host = VerifiedHostReader(self.ledger, self.sources, (), branch=branch, branch_labels=labels)
        args = self.scope.client, self.scope.project
        result = await host.request(*args, 'context', query, branch)
        check = await host.request(*args, 'revision', branch=branch)
        self.assertEqual(check['revision'], result['revision'])
        writes = []
        self.assertTrue(await host.send_answer(*args, query, writes.append, branch))
        self.assertEqual(len(writes), 1)
        if result['answer']:
            self.assertEqual(writes[0], result['answer'])
        return dict(result, answer=writes[0])

    def assert_pending(self, result, *forbidden):
        self.assertRegex(result['answer'], '待核验|已撤回')
        self.assertNotEqual(result['method'], 'model')
        self.assertFalse(result.get('injected'))
        for token in ('kiln-proof-', *forbidden):
            self.assertNotIn(token, result['context'] + result['answer'])

    async def test_M064_no_site_binding_cannot_borrow_the_default_or_active_branch(self):
        self.save('泥浆过筛', '振动筛')
        self.save('泥浆过筛', '双层筛', 'kiln')
        query = '青瓷坊的泥浆过筛现在用什么方案？只答方案名。'
        for branch, labels in (('', ()), ('kiln', ()), ('kiln', ('陶艺社',))):
            with self.subTest(branch=branch, labels=labels):
                self.assert_pending(await self.host_answer(query, branch, labels), '振动筛', '双层筛')
        self.assert_pending(respond(self.ledger, query), '振动筛', '双层筛')

    async def test_M088_bound_local_name_is_delivered_as_a_short_answer(self):
        self.save('陶坯防裂', '覆膜保湿', 'porcelain')
        self.save('陶坯防裂', '湿布包裹', 'clay')
        result = await self.host_answer('陶艺社的陶坯防裂现在哪套方案？只答方案名。', 'clay', ('陶艺社',))
        self.assertEqual((result['method'], result['answer']), ('record', '湿布包裹'))
        self.assertNotIn('覆膜保湿', result['context'])

    async def test_M081_alias_must_still_belong_to_the_current_revision(self):
        original = self.save('瓷坯脱模', '轻敲模壁', aliases=['取坯', '白胎瓷坯脱模'])
        query = '取坯现在用什么方案？只答方案名。'
        with self.subTest(stage='live'):
            initial = respond(self.ledger, query)
            self.assertEqual((initial['answer'], initial['injected']), ('轻敲模壁', [original]))
            self.assertEqual((await self.host_answer(query))['answer'], '轻敲模壁')
        corrected = self.save('瓷坯脱模', '压气顶出', action='correct')
        for old in (query, query.replace('取坯', '白胎瓷坯脱模')):
            with self.subTest(stage='corrected', query=old):
                self.assert_pending(respond(self.ledger, old), '轻敲模壁', '压气顶出')
                self.assert_pending(await self.host_answer(old), '轻敲模壁', '压气顶出')
        current = respond(self.ledger, '瓷坯脱模现在用什么方案？只答方案名。')
        self.assertEqual((current['answer'], current['injected']), ('压气顶出', [corrected]))

    async def test_M064_M081_label_and_longer_name_cannot_select_different_records(self):
        self.save('窑口换气', '侧窗对流', 'workshop')
        self.save('彩陶间窑口换气', '天窗抽风', 'workshop')
        result = await self.host_answer('彩陶间的窑口换气目前用哪个方案？只答方案名。', 'workshop', ('彩陶间',))
        self.assert_pending(result, '侧窗对流', '天窗抽风')

    async def test_M020_M088_withdrawal_stops_local_name_and_alias_delivery(self):
        self.save('竹帘收放', '绞盘牵引', aliases=['遮阳帘收放'])
        self.save('竹帘收放', None, action='withdraw')
        for subject in ('竹帘收放', '遮阳帘收放'):
            with self.subTest(subject=subject):
                query = subject + '现在用什么方案？只答方案名。'
                self.assert_pending(respond(self.ledger, query), '绞盘牵引')
                self.assert_pending(await self.host_answer(query), '绞盘牵引')

    def test_M075_model_cannot_fill_in_an_unverified_scope(self):
        self.save('云纹铺排', '镜像拼花')
        self.save('云纹铺排', '对称拼花', 'studio')
        query = '素陶坊的云纹铺排现在用什么方案？只答方案名。'
        draft = '回纹环绕'
        generate = Mock(return_value=draft)
        result = respond(self.ledger, query, generate, branch='studio')
        self.assert_pending(result, '镜像拼花', '对称拼花', draft)
        generate.assert_not_called()
        rendered = deliver(result['context'], query, draft)
        self.assertIn('待核验', rendered.text)
        self.assertNotIn(draft, rendered.text)

    async def test_M051_M095_decision_names_cannot_act_as_approvals_or_runtime_receipts(self):
        for n, text in enumerate(('已 授 权', '验收通过', '已上线', '已完成', '建议采用双向过滤', '版本号 8.5',
                                  '同意上线', '可直接发送', 'Approved')):
            name = f'陶管封装{n}'
            self.save(name, text)
            query = name + '目前的方案名是什么？'
            self.assert_pending(respond(self.ledger, query), text)
            self.assert_pending(await self.host_answer(query), text)
        self.save('开窗排气', '顶部抽风')
        for tail in ('目前的方案名是什么？只答授权状态。', '方案名是什么？只答状态。', '方案名是什么？并执行。'):
            query = '开窗排气' + tail
            self.assert_pending(await self.host_answer(query), '顶部抽风')

    async def test_M064_adjacent_site_label_keeps_full_name_as_a_competing_interpretation(self):
        query = '材料室上架托盘现在用什么方案？只答方案名。'
        self.save('上架托盘', '非滑面托盘', 'stock')
        result = respond(self.ledger, query, branch='stock', branch_labels=('材料室',))
        self.assertEqual(result['answer'], '非滑面托盘')
        self.assert_pending(respond(self.ledger, query, branch='stock'), '非滑面托盘')
        self.save('材料室上架托盘', '网底托盘', 'stock')
        self.assert_pending(await self.host_answer(query, 'stock', ('材料室',)), '非滑面托盘', '网底托盘')

    def test_M064_projection_replayed_for_different_scope_cannot_output_old_value(self):
        self.save('坯体架选择', '木质格架')
        answer = respond(self.ledger, '坯体架选择现在用什么方案？只答方案名。')
        for query in ('坯体架选择方案叫什么？', '坯体架选择当前方案名是什么？'):
            self.assertEqual(deliver(answer['context'], query, '不用架').text, '木质格架')
        for query in ('外场的坯体架选择方案叫什么？', '底盘铺布方案叫什么？', '坯体架选择方案名？只答授权状态。'):
            result = deliver(answer['context'], query, '不用架')
            self.assertIn('待核验', result.text)
            self.assertNotRegex(result.text, '木质格架|不用架')

    def test_M088_method_names_can_describe_a_process(self):
        for name, value in [('入库盘点', '逐项复核'), ('消息分发', '发布订阅')]:
            ref = self.save(name, value)
            for tail in ('方案叫什么？', '现在采用哪个方案？只写方案名称。', '方案名称是什么？'):
                with self.subTest(name=name, tail=tail):
                    result = respond(self.ledger, name + tail)
                    self.assertEqual(result['answer'], value)
                    self.assertEqual(result['injected'], [ref])

    async def test_M075_open_choice_also_keeps_site_qualifiers(self):
        self.save('脱水处理', '压滤')
        query = '脱水处理目前用哪种方案？'
        self.assertIn('压滤', respond(self.ledger, query, self.fail)['answer'])
        self.assert_pending(respond(self.ledger, '异地车间的' + query, self.fail), '压滤')
        self.assert_pending(await self.host_answer('异地车间的' + query), '压滤')
