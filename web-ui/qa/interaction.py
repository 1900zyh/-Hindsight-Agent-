"""Desktop smoke test against the local shell with only fictional API responses."""
import re

from playwright.sync_api import expect, sync_playwright

from check import BASE, page_for
from fixtures import sample


def exercise(browser, width, height, theme):
    context, page, errors, missing = page_for(browser, width, height, theme)
    writes = []

    def guard(route):
        if route.request.method != 'GET':
            writes.append(route.request.method)
            route.abort()
        else:
            # Delegate every read to page_for's restricted routes and fixtures.
            route.fallback()

    context.route('**/*', guard)

    def button(label):
        return page.get_by_role('button', name=label, exact=True)

    def check_width():
        expect(page.locator('html')).to_have_js_property('scrollWidth', width)

    try:
        page.goto(BASE + '/dashboard', wait_until='load', timeout=18000)
        count = sample('/api/banks', '')['total']
        boxes = page.locator('tbody').get_by_role('checkbox')
        expect(boxes).to_have_count(count)
        check_width()

        search = page.get_by_role('textbox', name='搜索记忆库...')
        search.fill('research')
        expect(boxes).to_have_count(1)
        expect(page.locator('tbody a[href="/banks/research"]')).to_be_visible()
        search.clear()
        expect(boxes).to_have_count(count)

        boxes.nth(0).click()
        boxes.nth(1).click()
        checked = page.locator('tbody [aria-checked="true"]')
        expect(checked).to_have_count(2)
        expect(page.get_by_text('已选择 2 个', exact=True)).to_be_visible()
        button('清除').click()
        expect(checked).to_have_count(0)
        expect(button('删除所选')).to_be_hidden()

        button('创建新记忆库').click()
        dialog = page.get_by_role('dialog', name='创建新记忆库')
        expect(dialog.get_by_role('textbox')).to_be_visible()
        expect(dialog.get_by_role('button', name='创建', exact=True)).to_be_disabled()
        dialog.get_by_role('button', name='取消').click()
        expect(dialog).to_be_hidden()

        toggle_theme = {'light': '切换到深色模式', 'dark': '切换到浅色模式'}
        for current in (theme, 'light' if theme == 'dark' else 'dark'):
            button(toggle_theme[current]).click()
            dark = re.compile(r'\bdark\b')
            if current == 'light':
                expect(page.locator('html')).to_have_class(dark)
            else:
                expect(page.locator('html')).not_to_have_class(dark)

        page.locator('tbody a[href="/banks/demo"]').click()
        nav = page.locator('#bank-sidebar-nav')
        toggle = page.locator('[aria-controls="bank-sidebar-nav"]')
        expect(nav).to_be_visible()
        expect(page.locator('main h1')).to_have_text('首页')
        for expanded in (True, False):
            if toggle.get_attribute('aria-expanded') != str(expanded).lower():
                toggle.click()
            expect(toggle).to_have_attribute('aria-expanded', str(expanded).lower())
            page.wait_for_function('open => (document.getElementById("bank-sidebar-nav").offsetWidth > 120) === open', arg=expanded)
            view, label = ('documents', '文档') if expanded else ('data', '记忆')
            link = nav.get_by_role('link', name=label, exact=True)
            link.click()
            expect(page).to_have_url(BASE + '/banks/demo?view=' + view)
            expect(link).to_have_attribute('aria-current', 'page')
            expect(page.locator('main h1')).to_have_text(label)
            if expanded:
                expect(page.locator('main tbody')).to_contain_text('首页导航方案')
            else:
                expect(page.get_by_text('共 6 条记忆', exact=True)).to_be_visible()
            check_width()

        if errors or missing or writes:
            raise AssertionError(f'page errors={errors}, missing mocks={missing}, blocked writes={writes}')
        print(f'PASS {width}x{height} {theme} | search, select/clear, dialog, theme, '
              'sidebar, documents, memories | no writes, page errors or missing mocks')
    finally:
        context.close()


if __name__ == '__main__':
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        try:
            for size in [(1280, 800, 'light'), (1440, 900, 'dark')]:
                exercise(browser, *size)
        finally:
            browser.close()
