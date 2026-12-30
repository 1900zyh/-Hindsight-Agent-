"""Headless desktop checks. Every API response is synthetic and stays in memory."""
import os
from pathlib import Path
import unittest

import test_dashboard as host


@unittest.skipUnless(host.PORT,'Set DSH_UI_TEST_PORT for isolated UI checks')
class ExtractionVisualTests(unittest.TestCase):
    dashboard=host.DashboardTests.dashboard

    @classmethod
    def setUpClass(cls):
        host.DashboardTests.setUpClass.__func__(cls)

    def fixture(self,state='waiting'):
        fixture=host.PreferencesFixture()
        for owner in ('codex','dsh'):
            fixture.summaries[owner]['extraction'].update(state=state,mode='full',total=196,
                processed=195,pending=1 if state=='waiting' else 0,scanned=578,
                retryAt=1700003600000 if state=='waiting' else 0,retryReason='transport_error',
                reviewCount=1 if state=='review' else 0,
                reviewItems=[dict(id='a'*64,detail='local_only_required',entries=4)] if state=='review' else [])
            if state=='completed':fixture.summaries[owner]['extraction']['total']=195
        return fixture

    def capture(self,page,name):
        folder=os.environ.get('DSH_UI_SCREENSHOT_DIR')
        if folder:
            root=Path(folder);root.mkdir(parents=True,exist_ok=True)
            panel=page.locator('.hs-dsh-panel')
            target=panel if panel.count() else page.locator('.hs-preferences')
            host.expect(target.locator('[data-hx-metric="scanned"] b')).to_have_text('578')
            target.screenshot(path=str(root/(name+'.png')),animations='disabled')
            host.expect(target.locator('[data-hx-metric="scanned"] b')).to_have_text('578')

    def test_both_owner_cards_have_distinct_state_progress_and_history(self):
        fixture=self.fixture()
        for width,theme in ((1440,'light'),(1440,'dark'),(1024,'light')):
            with self.subTest(width=width,theme=theme),self.dashboard(host.catalog(),width=width,theme=theme,fixture=fixture) as page:
                for owner in ('codex','dsh'):
                    page.locator('[data-hs-folder="'+owner+'"]').click()
                    panel=page.locator('.hs-dsh-panel[data-owner="'+owner+'"]')
                    board=panel.locator('.hs-extraction')
                    host.expect(board).to_be_visible()
                    host.expect(board.locator('.hx-status-title strong')).to_have_text('等待重试')
                    host.expect(board.locator('.hx-description').first).to_contain_text('网络连接异常')
                    host.expect(board.locator('[role="progressbar"]')).to_have_attribute('aria-valuenow','99')
                    host.expect(board.locator('[data-hx-metric="scanned"] b')).to_have_text('578')
                    host.expect(board.locator('[data-hx-metric="processed"] b')).to_have_text('195')
                    host.expect(board.locator('[data-start-extraction]')).to_be_disabled()
                    host.expect(board.get_by_role('radio',name='全量提取')).to_be_disabled()
                    host.expect(board.get_by_role('radio',name='增量提取')).to_be_disabled()
                    self.assertTrue(board.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1'))
                    self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth'))
                    board.get_by_role('button',name='运行记录').click()
                    host.expect(panel.locator('ol')).to_be_visible()
                    self.capture(page,owner+'-waiting-'+theme+'-'+str(width))
        self.assertTrue(all(action=='summary' for _,action in fixture.calls))

    def test_review_is_collapsed_for_both_owners_and_contains_only_fixed_reasons(self):
        fixture=self.fixture('review')
        for owner in ('codex','dsh'):
            with self.subTest(owner=owner),self.dashboard(host.catalog(),fixture=fixture) as page:
                page.locator('[data-hs-folder="'+owner+'"]').click()
                board=page.locator('.hs-dsh-panel[data-owner="'+owner+'"] .hs-extraction')
                details=board.locator('details')
                host.expect(details).to_be_visible()
                self.assertIsNone(details.get_attribute('open'))
                host.expect(board.locator('.hx-status-title strong')).to_have_text('有任务待审核')
                details.locator('summary').click()
                host.expect(details.locator('.hx-review-item')).to_contain_text('需要人工确认仅本机保存')
                self.capture(page,owner+'-review-light')
        self.assertTrue(all(action=='summary' for _,action in fixture.calls))

    def test_detail_page_reuses_the_same_extraction_board(self):
        fixture=self.fixture('completed')
        with self.dashboard(host.catalog(),fixture=fixture) as page:
            page.locator('[data-hs-personal="personal-preferences"]').click()
            board=page.locator('.hs-preferences .hs-extraction')
            host.expect(board).to_be_visible()
            host.expect(board.locator('.hx-status-title strong')).to_have_text('本次提取已完成')
            host.expect(page.locator('.hs-preferences [data-action="refresh"]')).to_have_count(1)
            self.assertTrue(board.evaluate('(el)=>el.scrollWidth<=el.clientWidth+1'))
            self.capture(page,'codex-detail-light')

    def test_checking_has_no_guessed_percentage(self):
        fixture=self.fixture('checking')
        with self.dashboard(host.catalog(),fixture=fixture) as page:
            board=page.locator('.hs-extraction')
            host.expect(board.locator('[role="progressbar"]')).not_to_have_attribute('aria-valuenow','99')
            host.expect(board).to_contain_text('总数确认中')


if __name__=='__main__':unittest.main()
