"""Bound candidate writes and independent readbacks share status checks."""
from dataclasses import replace
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.pages import Pages
from memory_guard import validator


class BoundStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 100
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), Scope('codex', 'fixture'),
                             create=True, clock=lambda: self.now)
        self.pages = Pages(self.ledger)

    def add(self, claim, kind, value, **options):
        page = f'page-{self.ledger.revision}'
        self.pages.register(page, [claim])
        self.ledger.record(claim, kind=kind, event_id=page, source='proof-' + page, value=value, **options)
        return page

    def verify(self, page, name, expected):
        draft = replace(self.pages.draft(page, name), refreshed='time')
        self.assertEqual(self.pages.verify(draft, replace(draft)), expected, name)
        current = self.pages.current(draft)
        self.assertEqual(current['verified'], expected == 'verified')
        self.assertEqual(current['context'], draft.content)
        return draft

    async def test_M041_M086_registry_title_conflict_rejected_before_and_after_write(self):
        page = self.add(Claim('导航', 'initiative'), 'registration', '菜单和快捷键')
        draft = self.verify(page, '没有名为「导航」的独立专项记录', 'contradiction')
        self.assertEqual(self.pages.pending()[0]['reason'], 'contradiction')
        self.verify(page, '导航已立项', 'verified')
        # The operation extension is optional on read-only installations.
        if hasattr(validator, 'CandidateValidator'):
            hook = validator.CandidateValidator({})
            hook.bind_page('fixture', page, self.pages)
            ctx = SimpleNamespace(bank_id='fixture', mental_model_id=page, name=draft.name,
                                  candidate_content=draft.content, attempt=0)
            for attempt in (0, 1):
                ctx.attempt = attempt
                result = await hook.validate_mental_model_candidate(ctx)
                self.assertFalse(result.allowed)
                self.assertEqual(result.retry, attempt == 0)
                self.assertNotIn('导航', result.reason)
            ctx.name = '导航已立项'
            self.assertTrue((await hook.validate_mental_model_candidate(ctx)).allowed)
            ctx.attempt = 0
            ctx.name = '导航'
            ctx.candidate_content = '导航尚未立项。'
            stale = await hook.validate_mental_model_candidate(ctx)
            self.assertFalse(stale.allowed)
            self.assertFalse(stale.retry)
            self.assertIn('修订', stale.reason)

    def test_M042_M043_name_environment_build_attempt_and_time_are_independent(self):
        page = self.add(Claim('桌面导航', 'initiative'), 'registration', '已登记')
        self.verify(page, '桌面导航尚未立项', 'contradiction')
        for title in ('此前未立项，后来已立项', '“网页改版”尚未立项', '网页没有独立专项记录', '是否已经立项？'):
            self.verify(page, title, 'verified')
        page = self.add(Claim('前端', 'deployment', environment='prod', branch='main'), 'runtime', '7')
        self.verify(page, '生产环境 v7 未部署', 'contradiction')
        self.verify(page, 'main 分支未部署', 'contradiction')
        self.verify(page, 'dev 分支未部署', 'verified')
        for title in ('测试环境未部署', '生产环境 v6 未部署', '后端未部署', '上周未部署', '2025-02-10 未部署'):
            self.verify(page, title, 'verified')
        page = self.add(Claim('前端', 'acceptance', build='B72', attempt='2'), 'test', '通过')
        self.verify(page, '前端验收失败', 'contradiction')
        self.verify(page, '前端 B72 第2次验收失败', 'contradiction')
        self.verify(page, '前端 B72 第1次验收失败', 'verified')
        self.verify(page, '前端 B71 第2次验收失败', 'verified')

    def test_M043_M086_negative_receipt_expiry_and_unrelated_records(self):
        page = self.add(Claim('离线导出', 'acceptance', build='7', attempt='1'), 'test', '失败', until=101)
        self.verify(page, '已通过验收', 'contradiction')
        draft = self.verify(page, '未通过验收', 'verified')
        self.now = 101
        self.assertIsNone(self.pages.draft(page, '已通过验收'))
        self.assertEqual(self.pages.verify(draft, draft), 'missing_evidence')
        page = self.add(Claim('导出', 'deployment', environment='prod'), 'runtime', '部署失败')
        self.verify(page, '生产环境已部署', 'contradiction')
        self.verify(page, '生产环境未部署', 'verified')
        page = self.add(Claim('导出', 'version'), 'world', '7')
        self.verify(page, '未部署', 'verified')
        page = self.add(Claim('导出', 'initiative'), 'registration', '此前未立项，后来已立项')
        self.verify(page, '当前已立项', 'verified')
