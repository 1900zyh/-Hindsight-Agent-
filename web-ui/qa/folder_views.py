"""Screenshot and exercise the desktop agent folders without any real bank data."""
from urllib.parse import urlsplit, unquote
from playwright.sync_api import sync_playwright, expect
from check import BASE, page_for
from folders_test import agent_banks, bank_page, GROUPS


def verify(browser, width, theme, group, lang='zh-CN'):
    ctx, page, errors, missing = page_for(browser, width, 900 if width>1024 else 760, theme, lang)
    writes=[]
    def intercept(route):
        request=route.request
        if request.method!='GET':
            writes.append(request.method)
            return route.abort()
        if not request.url.startswith(BASE+'/'): return route.abort()
        url=urlsplit(request.url)
        if url.path.rstrip('/')=='/api/banks':
            return route.fulfill(json=bank_page(agent_banks()['banks'],url.query))
        # The direct bank shell serves the same client for every bank. Restrict to fictional IDs.
        if unquote(url.path) in {'/banks/'+uid for ids in GROUPS.values() for uid in ids}:
            return route.continue_()
        return route.fallback()
    ctx.route('**/*',intercept)
    if hasattr(ctx,'route_web_socket'):
        ctx.route_web_socket('**/*',lambda sock:sock.close())
    try:
        page.goto(BASE+'/dashboard',wait_until='load',timeout=18000)
        page.locator(f'[data-hs-folder="{group}"]').click()
        expect(page.locator('tbody tr')).to_have_count(len(GROUPS[group]))
        page.wait_for_timeout(590)
        def check_size():
            assert page.evaluate('''() => document.documentElement.scrollWidth === innerWidth &&
                [...document.querySelectorAll('.hs-folders button, .mb-4 input, .mb-4 button')].every(el => el.getBoundingClientRect().right<=innerWidth)''')
        check_size()
        if width==1440:
            page.screenshot(path=__import__('pathlib').Path(__file__).with_name('agents-'+group+'.png'), animations='disabled')
        page.locator('thead [role=checkbox]').click()
        check_size()
        page.locator('thead [role=checkbox]').click()
        page.locator('.mb-6.mt-4 > button').first.click()
        dialog=page.get_by_role('dialog')
        dialog.get_by_role('textbox').first.fill('coding-agent::测试')
        expect(dialog.locator('.hs-folder-hint')).to_contain_text('DSH')
        page.keyboard.press('Escape')
        expect(dialog).to_be_hidden()
        page.get_by_role('combobox').first.click()
        for key,ids in GROUPS.items():
            root=page.locator(f'[data-hs-agent="{key}"]')
            expect(root.locator('[cmdk-group-heading]')).to_be_visible()
            expect(root.locator('[cmdk-item]')).to_have_count(len(ids))
        page.locator('[data-hs-agent="dsh"] [cmdk-item]').first.click()
        page.wait_for_function('id=>decodeURIComponent(location.pathname)==="/banks/"+id',arg=GROUPS['dsh'][0],timeout=8000)
        expect(page.get_by_role('combobox').first).to_contain_text('DSH')
        expect(page.locator('#bank-sidebar-nav')).to_be_visible()
        page.locator('button:has(img[src*="favicon"])').first.click()
        expect(page.locator('[data-hs-folder="dsh"]')).to_have_attribute('aria-pressed','true')
        assert not (errors or writes or missing),(errors,writes,missing)
        print('PASS',width,theme,lang,'| layout, grouped switcher, DSH routing, creation hint and return')
    finally: ctx.close()

if __name__ == '__main__':
    with sync_playwright() as pw:
        b=pw.chromium.launch(channel='chrome',headless=True)
        try:
            verify(b,1440,'light','codex')
            verify(b,1440,'dark','dsh')
            verify(b,960,'light','other','en-US')
        finally:b.close()
