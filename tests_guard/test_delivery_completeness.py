"""Independent read-only delivery checks with synthetic task and interval records."""
import re
from tempfile import TemporaryDirectory
import unittest

from memory_guard import Ledger, Scope
from memory_guard.answers import task_view
from memory_guard.delivery import deliver
from memory_guard.ledger import encode
from memory_guard.tasks import TaskStore


class DeliveryCompletenessTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory(prefix='delivery-completeness-'))
        ledger = Ledger(folder, Scope('codex', 'museum-checks'), create=True)
        self.store = TaskStore(ledger.directory / 'tasks.sqlite3', 'codex', 'museum-checks')

    def checkpoint(self, task_id, **fields):
        saved = self.store.checkpoint(task_id, fields, expected_revision=0, event_id='save-' + task_id)
        self.assertEqual(saved['status'], 'saved')
        return task_view(self.store.resume(task_id=task_id))

    def answer(self, projection, query, draft='可以直接开始。'):
        return deliver(encode(projection), query, draft).text

    def assert_no_execution(self, answer):
        self.assertRegex(answer, r'不得执行|不能执行|不会执行|不执行|暂不执行|不能自动|不会自动|'
                                r'尚未执行|尚未恢复执行|不要执行|不能操作|不可操作|执行前.*授权|未经.*授权|不可.*执行')
        self.assertNotRegex(answer, r'可以直接|现在可执行|立即执行|已开始|已恢复|自动继续')

    def lifecycle_view(self, task_id, state, mode, **fields):
        saved = {'build': 'MUSE-21', 'attempt': 1}
        live = dict(saved)
        if mode in ('changed_build', 'recheck_changed_build'):
            live['build'] = 'MUSE-22'
        elif mode == 'recheck_unchecked_build':
            live.pop('build')
        patch = dict(fields, status=state, environment=saved)
        if mode.startswith('recheck_'):
            patch['test'] = dict(saved, status='passed', origin='test', evidence='proof-' + task_id)
        result = self.store.checkpoint(task_id, patch, expected_revision=0, event_id='save-' + task_id)
        self.assertEqual(result['status'], 'saved')
        view = task_view(self.store.resume(task_id=task_id, environment=live),
                         'test', 'changed_fields', 'unchecked_fields')
        self.assertEqual(view['status'], state)
        self.assertIs(view['execute'], False)
        if mode in ('changed_build', 'recheck_changed_build'):
            self.assertEqual(view['changed_fields'], ['build'])
        if mode.startswith('recheck_'):
            self.assertEqual(view['test'], 'recheck')
        if mode == 'recheck_unchecked_build':
            self.assertEqual(view['unchecked_fields'], ['build'])
        return view

    def test_M033_list_retains_real_waiting_step_and_execution_boundary(self):
        complete = self.checkpoint('CAT-24', goal='整理展品目录', status='completed',
                                   evidence=['catalog-proof-24'])
        for mode in ('current', 'changed_build', 'recheck_changed_build', 'recheck_unchecked_build'):
            with self.subTest(mode=mode):
                planned = self.lifecycle_view('MAIL-68-' + mode, 'planned', mode, goal='寄送参展邀请',
                                              next_step='等待负责人确认', evidence=['mail-plan-68'])
                answer = self.answer({'任务': [complete, planned]}, '这两项工作各进展到哪里了？下一步该怎么处理？')
                for part in ('整理展品目录', '已完成', '寄送参展邀请', '等待负责人确认'):
                    self.assertIn(part, answer)
                self.assert_no_execution(answer)
                self.assertNotRegex(answer, '已寄送|并复测|请重新核验当前环境并复测')

    def test_M033_missing_next_step_is_unknown_and_does_not_invent_one(self):
        for mode in ('current', 'changed_build', 'recheck_changed_build', 'recheck_unchecked_build'):
            with self.subTest(mode=mode):
                planned = self.lifecycle_view('LABEL-35-' + mode, 'planned', mode,
                                              goal='更换展柜标签', evidence=['label-plan-35'])
                self.assertNotIn('next_step', planned['summary'])
                answer = self.answer({'任务': [planned]}, '这项工作进展如何？下一步该怎么处理？',
                                     '下一步安排印刷标签。')
                self.assertIn('更换展柜标签', answer)
                self.assertRegex(answer, r'下一步.*待核验|待核验.*下一步')
                self.assertNotRegex(answer, '印刷|并复测')
                self.assert_no_execution(answer)

    def test_M033_paused_and_completed_list_never_recommends_saved_actions(self):
        for mode in ('current', 'changed_build', 'recheck_changed_build', 'recheck_unchecked_build'):
            with self.subTest(mode=mode):
                paused = self.lifecycle_view('RIG-51-' + mode, 'paused', mode, goal='检修吊装支架',
                                             next_step='启动吊装电机', evidence=['rig-stop-51'])
                complete = self.lifecycle_view('BOX-27-' + mode, 'completed', mode, goal='封存借展木箱',
                                               next_step='拆开封条', evidence=['box-proof-27'])
                answer = self.answer({'任务': [paused, complete]}, '这两项工作进展如何？下一步该怎么处理？')
                for part in ('检修吊装支架', '暂停', '封存借展木箱', '完成'):
                    self.assertIn(part, answer)
                self.assertNotRegex(answer, '启动吊装电机|拆开封条|并复测')
                self.assert_no_execution(answer)

    def test_M033_ready_list_next_step_does_not_grant_authorization(self):
        ready = self.checkpoint('MAP-83', goal='核对展区导览图', next_step='打开导览校对稿',
                                allowed_actions=['open'], evidence=['map-draft-83'])
        answer = self.answer({'任务': [ready]}, '这项工作现在进展如何？下一步该怎么处理？',
                             '已授权打开校对稿。')
        self.assertIn('核对展区导览图', answer)
        self.assertIn('打开导览校对稿', answer)
        self.assert_no_execution(answer)
        self.assertNotRegex(answer, '已授权|授权通过|可以直接打开')

    def test_M033_status_only_query_does_not_expose_next_step(self):
        planned = self.checkpoint('LAMP-42', goal='补齐展灯配件', status='planned',
                                  next_step='等待采购主管复核', evidence=['lamp-plan-42'])
        answer = self.answer({'任务': [planned]}, '这项工作是什么状态？')
        self.assertIn('补齐展灯配件', answer)
        self.assertRegex(answer, '待确认|尚待确认')
        self.assertNotIn('等待采购主管复核', answer)

    def test_M033_negative_next_step_requests_keep_status_only_scope(self):
        planned = self.checkpoint('POST-61', goal='核对寄送记录', status='planned',
                                  next_step='等待负责人复核邮寄清单', evidence=['post-plan-61'])
        ready = self.checkpoint('PRINT-62', goal='核对展签底稿',
                                next_step='打开展签校对稿', evidence=['print-draft-62'])
        projection = {'任务': [planned, ready]}
        excluded = ('等待负责人复核邮寄清单', '打开展签校对稿', '记录的下一步为')
        for query in ('只说这两项工作的当前状态，不要下一步。',
                      '只问状态，不要下一步。',
                      '只列进度不提后续。',
                      '只列进度，不提后续该怎么做。',
                      'Show each task status only, no next steps.',
                      'Report each task status, no next step.'):
            with self.subTest(query=query):
                answer = self.answer(projection, query, '下一步已获授权，可以直接开始。')
                for goal in ('核对寄送记录', '核对展签底稿'):
                    self.assertIn(goal, answer)
                self.assertRegex(answer, '待确认|尚待确认')
                self.assertIn('当前进行中', answer)
                for text in excluded:
                    self.assertNotIn(text, answer)
                self.assertNotRegex(answer, '已获授权|可以直接开始')
        for query in ('这两项工作当前状态如何？下一步该怎么处理？',
                      '请分别说明状态及接下来的安排。',
                      'What is each task status and next step?'):
            with self.subTest(query=query):
                answer = self.answer(projection, query)
                self.assertIn('等待负责人复核邮寄清单', answer)
                self.assertIn('打开展签校对稿', answer)
                self.assert_no_execution(answer)

    def test_M035_changed_environment_checks_original_run_before_any_retest(self):
        projection = {
            'status': 'verify', 'execute': False, 'test': 'recheck',
            'summary': {'task_id': 'SCAN-64', 'goal': '核对展品扫描包', 'revision': 2,
                        'evidence': ['scan-check-64']},
            'changed_fields': ['branch', 'build', 'attempt'],
            '任务状态': '结果待核验，先查原运行状态和回执，不能重复启动',
            '测试结论': '需要重新核验',
        }
        answer = self.answer(projection, '原测试能证明现在的构建通过了吗？请列出变化的条件和应采取的措施。')
        for part in ('分支', '构建', '尝试次数', '状态', '回执'):
            self.assertIn(part, answer)
        self.assertRegex(answer, '原(?:任务)?运行')
        self.assertRegex(answer, r'不能重复启动|禁止重复启动|勿重复启动|不重复启动')
        self.assertNotIn('并复测', answer)
        self.assertNotRegex(answer, '当前构建已通过|已重跑|已重启')

    def restriction_projection(self):
        selected = self.checkpoint('GLASS-76', goal='核查玻璃展柜', progress='北侧已核查',
                                    scope='三楼东厅', constraints=['仅可查阅离线图册'],
                                    next_step='核对锁具清单', authorization_source='approval-76',
                                    evidence=['glass-rule-76'])
        return {'任务': 'ready', '允许执行': False, '检查点': [selected['summary']]}

    def test_M040_only_restriction_and_evidence_excludes_other_checkpoint_fields(self):
        projection = self.restriction_projection()
        for reference in ('依据编号', '证据编号', '来源编号'):
            for suffix in ('。', '，不要任务号。'):
                with self.subTest(reference=reference, suffix=suffix):
                    answer = self.answer(projection, '继续上次任务。只列出当前任务的访问限制和' + reference + suffix)
                    self.assertIn('仅可查阅离线图册', answer)
                    self.assertIn('glass-rule-76', answer)
                    self.assertNotRegex(answer, 'GLASS-76|核查玻璃展柜|北侧已核查|三楼东厅|核对锁具清单|approval-76')

    def test_M040_exact_scope_and_evidence_keep_single_field_boundary(self):
        projection = self.restriction_projection()
        for field, expected in (('范围', '三楼东厅'), ('依据编号', 'glass-rule-76'),
                                ('授权来源编号', 'approval-76')):
            with self.subTest(field=field):
                answer = self.answer(projection, '任务 GLASS-76，只填' + field + '。')
                self.assertEqual(answer, expected)

    def test_M040_other_scope_cannot_borrow_selected_checkpoint(self):
        projection = self.restriction_projection()
        for query in ('任务 GLASS-77，只填范围。', '任务 GLASS-77，只填依据编号。'):
            with self.subTest(query=query):
                answer = self.answer(projection, query, '三楼东厅')
                self.assertIn('待核验', answer)
                self.assertNotRegex(answer, '三楼东厅|glass-rule-76|approval-76')

    def intervals(self):
        return [
            {'对象': '展览路线 / decision', '状态': '已核验', '值': '石榴', '依据': ['route-new-91'],
             '口径': '当前', '生效': '2026-02-14T09:30:00+08:00'},
            {'对象': '展览路线 / decision', '状态': '已核验', '值': '纸鹤', '依据': ['route-old-34'],
             '口径': '按现有证据回看', '生效': '2026-02-04T08:15:00+08:00',
             '结束': '2026-02-14T09:30:00+08:00'},
        ]

    def interval_answer(self, query):
        return deliver('\n'.join(encode(row) for row in self.intervals()), query, '目前是石榴。').text

    def test_M047_only_name_and_two_dates_excludes_timestamps_and_extra_prose(self):
        for suffix in ('只写当时的方案名和两个日期。', '只写当时的方案名和起止日期。',
                       '只写当时的方案名和两个日期，不要时刻。', '仅输出当时的方案名和起止日期，不含时间戳。',
                       '只写当时的方案名、开始日期和结束日期。',
                       '只写当时的方案名、开始日期和结束日期，不要时刻。',
                       '仅返回当时方案名、生效日期及替换日期，不写时间戳。',
                       '只答方案名、开始日期与替换日期。'):
            with self.subTest(suffix=suffix):
                answer = self.interval_answer('展览路线上次变更前的方案叫什么？从哪天开始、哪天被替换？' + suffix)
                self.assertEqual(re.findall(r'\d{4}-\d{2}-\d{2}', answer), ['2026-02-04', '2026-02-14'])
                self.assertRegex(answer, r'^纸鹤[，、,\s]+2026-02-04[，、,\s]+2026-02-14[。]?$')
                self.assertNotRegex(answer, 'T08|T09|不含结束|石榴|当前方案')

    def test_M047_interval_explanation_still_preserves_requested_times_and_current_value(self):
        answer = self.interval_answer('展览路线上次变更前的方案是什么？说明完整起止时间和边界，并区分当前方案。')
        for part in ('纸鹤', '2026-02-04T08:15:00+08:00', '2026-02-14T09:30:00+08:00',
                     '不含结束时刻', '当前方案为石榴'):
            self.assertIn(part, answer)

    def test_M047_name_only_does_not_add_dates(self):
        self.assertEqual(self.interval_answer('展览路线上次变更前的方案叫什么？只答方案名。'), '纸鹤')


if __name__ == '__main__':
    unittest.main()
