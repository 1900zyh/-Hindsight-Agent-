"""Bounded full-field reads through real task checkpoints and host delivery."""
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from memory_guard import Ledger, Scope
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.task_resume import TaskResumeRequest
from memory_guard.tasks import TaskStore


class TaskFieldExpansionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix='task-field-expansion-')
        self.addCleanup(self.temp.cleanup)
        self.scope = Scope('codex', 'task-field-expansion')
        self.ledger = Ledger(self.temp.name, self.scope, create=True)
        self.store = TaskStore(self.ledger.directory / 'tasks.sqlite3', self.scope.client, self.scope.project)
        self.environment = dict(branch='release', build='B42', attempt=1, environment='isolated')
        self.selected = 'UI-42'
        self.sources = SimpleNamespace(scope=self.scope, bank='synthetic', engine=object(), request=object(),
                                       bank_generation=None, timeout=2)
        self.constraints = ['只使用本地合成材料，禁止发布、重启后台或修改生产配置。']
        self.saved = self.store.checkpoint('UI-42', dict(title='桌面导航', goal='验证导航', phase='待验收',
            progress='代码已修改', next_step='核对构建并验证入口', scope='仅本地界面评估',
            constraints=self.constraints, evidence=['synthetic-evidence-42'], environment=self.environment),
            expected_revision=0, event_id='open-42')

    def lookup(self, query):
        return TaskResumeRequest(scope=self.scope, task_id=self.selected, session='new',
                                 environment=dict(self.environment))

    def host(self):
        return VerifiedHostReader(self.ledger, self.sources, (), branch='release', task_lookup=self.lookup)

    async def context(self, host, query):
        return await host.request(self.scope.client, self.scope.project, 'context', query, branch='release')

    async def confirm(self, host):
        return await host.request(self.scope.client, self.scope.project, 'revision', branch='release')

    async def send(self, query):
        written = []
        success = await self.host().send_answer(self.scope.client, self.scope.project, query,
                                               written.append, branch='release')
        return success, written

    def update(self, changes, event):
        current = self.store.resume(task_id='UI-42', environment=self.environment)['task']
        return self.store.checkpoint('UI-42', changes, expected_revision=current['revision'], event_id=event)

    async def test_ready_requested_fields_expand_within_budget_and_send_full_text(self):
        for field, label, cap in [('next_step', '下一步', 70), ('goal', '目标', 85),
                                  ('progress', '进度', 70), ('phase', '阶段', 30)]:
            with self.subTest(field=field):
                full = '本地合成验证记录' * ((cap // 8) + 2) + '完整字段末尾'
                self.assertGreater(len(full), cap)
                self.update({field: full}, 'full-' + field)
                query = '任务 UI-42 ' + label + '是什么，只填' + label
                host = self.host()
                response = await self.context(host, query)
                row = json.loads(response['context'])
                self.assertEqual(row['任务'], 'ready')
                self.assertLessEqual(len(response['context'].encode()), 1800)
                self.assertEqual(row['检查点'][0]['constraints'], self.constraints)
                self.assertEqual(row['检查点'][0][field], full)
                self.assertEqual(response['answer'], full)
                await self.confirm(host)
                success, written = await self.send(query)
                self.assertTrue(success)
                self.assertEqual(written, [full])

    async def test_default_continue_still_uses_bounded_summary(self):
        full = '仅用于测试的合成长步骤记录' * 9 + '完整末尾'
        self.update(dict(next_step=full), 'long-default')
        host = self.host()
        response = await self.context(host, '继续')
        row = json.loads(response['context'])
        value = row['检查点'][0]['next_step']
        self.assertLessEqual(len(value), 70)
        self.assertTrue(value.endswith('…'))
        self.assertEqual(row['检查点'][0]['constraints'], self.constraints)
        await self.confirm(host)

    async def test_oversize_requested_field_uses_full_checkpoint_fallback(self):
        full = '合成下一步内容' * 300 + '不可丢失的完整末尾'
        self.update(dict(next_step=full), 'oversize')
        host = self.host()
        query = '任务 UI-42 下一步是什么，只填下一步'
        response = await self.context(host, query)
        row = json.loads(response['context'])
        self.assertLessEqual(len(response['context'].encode()), 1800)
        self.assertEqual(row['任务'], 'degraded')
        self.assertEqual(row['检查点'], [])
        self.assertIn('完整检查点和限制', row['提示'])
        self.assertNotIn(full[:40], response['context'] + response['answer'])
        await self.confirm(host)
        success, written = await self.send(query)
        self.assertTrue(success)
        self.assertEqual(written, [response['answer']])

    async def test_pause_and_binding_mismatch_do_not_reveal_requested_next_step(self):
        secret = '暂停后不得披露的合成下一步' * 9
        self.update(dict(next_step=secret, status='paused'), 'pause')
        query = '任务 UI-42 下一步是什么，只填下一步'
        host = self.host()
        response = await self.context(host, query)
        self.assertNotIn(secret[:20], response['context'] + response['answer'])
        await self.confirm(host)
        success, written = await self.send(query)
        self.assertTrue(success)
        self.assertNotIn(secret[:20], ''.join(written))
        self.assertIn('暂停', ''.join(written))
        self.selected = 'API-43'
        host = self.host()
        response = await self.context(host, query)
        self.assertNotIn(secret[:20], response['context'] + response['answer'])
        self.assertEqual(json.loads(response['context'])['检查点'], [])
        await self.confirm(host)
        success, written = await self.send(query)
        self.assertTrue(success)
        self.assertNotIn(secret[:20], ''.join(written))

    async def test_changed_suffix_invalidates_pending_requested_field_read(self):
        prefix = '合成步骤固定前缀' * 12
        self.update(dict(next_step=prefix + '后缀甲'), 'before-suffix')
        host = self.host()
        await self.context(host, '任务 UI-42 下一步是什么，只填下一步')
        self.update(dict(next_step=prefix + '后缀乙'), 'after-suffix')
        with self.assertRaisesRegex(RuntimeError, 'task environment changed'):
            await self.confirm(host)


if __name__ == '__main__':
    unittest.main()
