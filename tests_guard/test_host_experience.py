"""Exercise the two-part host read with synthetic local task evidence."""
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from memory_guard import Ledger, Scope
from memory_guard.delivery import deliver
from memory_guard.experience import ExperienceRequest
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.ledger import encode
from memory_guard.tasks import TaskStore
from tests_guard.test_experience_chain import ACTION, CHECK, DIRECTION, ISSUE, PROOF


QUERY = ISSUE + '，如何解决？'
ENV = dict(build='B17', branch='release', attempt=2)


class HostExperienceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('dsh', 'lab')
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True)
        self.store = TaskStore(self.ledger.directory / 'tasks.sqlite3', 'dsh', 'lab')
        self.sources = SimpleNamespace(scope=self.scope, bank='bound', engine=object(), request=object())
        self.request = ExperienceRequest(scope=self.scope, issue=ISSUE, component='编辑器', version='B17',
                                         direction=DIRECTION, environment=dict(ENV))
        self.lookup = Mock(side_effect=lambda q: self.request if q == QUERY else None)
        self.host = VerifiedHostReader(self.ledger, self.sources, (), branch='release',
                                       experience_lookup=self.lookup, allow_mixed_recall=self.fail)

    def save(self, **changes):
        data = dict(component='编辑器', version='B17', direction='立刻删除缓存并重启', attempt=ACTION,
                    verification=CHECK, evidence=PROOF, result='success', environment=ENV, origin='test')
        return self.store.record_experience(ISSUE, **(data | changes))

    async def read(self, op='context'):
        return await self.host.request('dsh', 'lab', op, QUERY if op == 'context' else '', branch='release')

    async def pair(self, status):
        first = await self.read()
        row = json.loads(first['context'])['排障参考']
        self.assertIs(row['允许执行'], False)
        self.assertEqual(row['状态'], status)
        self.assertEqual(first['method'], 'task')
        self.assertNotIn('立刻删除', str(first))
        if status != '已验证':
            self.assertNotIn(ACTION, str(first))
            self.assertNotIn(CHECK, str(first))
            self.assertNotIn(PROOF, str(first))
            self.assertIn('不得执行', first['answer'])
        self.assertEqual(first['revision'], (await self.read('revision'))['revision'])
        return first

    async def test_M021_M029_missing_noisy_failed_and_changed(self):
        await self.pair('待核验')
        self.assertFalse(self.store.path.exists())
        self.save()
        for i in range(20):
            self.save(origin='assistant', attempt=f'猜测{i}')
        known = await self.pair('已验证')
        for item in (ACTION, CHECK, PROOF, '另查授权'):
            self.assertIn(item, known['answer'])
        self.save(result='failure', evidence=ACTION + CHECK)
        await self.pair('复测失败')
        self.request = replace(self.request, component='预览器')
        await self.pair('仅排查')

    async def test_M035_changed_binding_is_rechecked_even_without_a_database_write(self):
        self.save()
        initial = self.request
        for changed in (None, replace(initial, version='B18'), replace(initial, issue='另一个故障'),
                        replace(initial, environment=dict(ENV, attempt=3))):
            self.request = initial
            self.assertIn(ACTION, (await self.read())['context'])
            self.request = changed
            with self.assertRaisesRegex(RuntimeError, 'before delivery'):
                await self.read('revision')
            with self.assertRaises(PermissionError):
                await self.read('revision')

    async def test_M029_condition_review_is_per_record_and_per_request(self):
        condition = '缓存格式改变'
        uid = self.save(invalid_when=condition)
        await self.pair('仅排查')
        self.request = replace(self.request, valid_conditions=((uid, condition),))
        self.assertIn(PROOF, (await self.read())['context'])
        self.request = replace(self.request, valid_conditions=())
        with self.assertRaises(RuntimeError):
            await self.read('revision')
        await self.pair('仅排查')

    async def test_M070_cross_project_wrong_branch_or_untyped_bindings_never_lookup_other_stores(self):
        self.save()
        initial = self.request
        for wrong in (replace(initial, scope=Scope('codex', 'lab')), replace(initial, scope=Scope('dsh', 'other')),
                      replace(initial, environment=dict(ENV, branch='dev')), True, dict(issue=ISSUE)):
            self.request = wrong
            with self.assertRaises((PermissionError, ValueError)):
                await self.read()
        await self.host.request('dsh', 'lab', 'context', '', branch='release')
        await self.read('revision')
        self.assertEqual(self.lookup.call_count, 5)

    async def test_M029_excessive_payload_and_untrusted_draft(self):
        self.save(evidence='过长' * 380)
        row = await self.pair('待核验')
        self.assertLessEqual(len(row['context'].encode()), 1800)
        for extra in ({'允许执行': True}, {'复测': ''}, {'依据': '未知'}, {'不相关': 'y'}):
            data = dict(状态='已验证', 方向=DIRECTION, 方法=ACTION, 复测=CHECK, 依据=PROOF, 允许执行=False)
            result = deliver(encode({'排障参考': data | extra}), QUERY, ACTION)
            self.assertIn('待核验', result.text)
            self.assertNotIn(ACTION, result.text)
