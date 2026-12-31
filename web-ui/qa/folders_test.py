"""Desktop folder regression checks with a fictional, paginated bank catalog."""
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from agent_fixtures import agent_banks
from check import BASE, page_for


CODEX_ATLAS = 'codex-atlas-10aa20bb30cc40dd50ee'
DSH_ATLAS = 'coding-agent::星图项目'
GROUPS = {
    'codex': [CODEX_ATLAS, 'codex-design-system-112233445566778899aa',
              'codex-release-notes-fedcba9876543210abcd', 'codex-studio-0123456789abcdef0123'],
    'dsh': [DSH_ATLAS, 'dsh-research-bb998877665544332211'],
    'other': ['my-agent', 'archive'],
}


def catalog(paged):
    banks = agent_banks()['banks']
    expected = {key: ids.copy() for key, ids in GROUPS.items()}
    if paged:
        # No DSH bank on the first page. Each folder still fits on one page of 50 rows.
        prefix = []
        for index in range(50):
            folder = 'codex' if index % 2 == 0 else 'other'
            uid = f'{folder}-sample-{index:020x}'
            expected[folder].append(uid)
            prefix.append(dict(banks[-1], bank_id=uid, name=f'样例 {index}'))
        banks = prefix + banks
    return banks, expected


def bank_page(banks, query):
    params = parse_qs(query)
    keyword = params.get('q', [''])[0].strip().casefold()
    offset = int(params.get('offset', ['0'])[0])
    limit = int(params.get('limit', ['50'])[0])
    matches = [bank for bank in banks if any(
        keyword in (bank.get(field) or '').casefold()
        for field in ('bank_id', 'name', 'display_alias'))]
    return dict(banks=matches[offset:offset + limit], total=len(matches), offset=offset, limit=limit)


def exercise(browser, paged=False):
    banks, expected = catalog(paged)
    context, page, errors, missing = page_for(browser, 1440, 900, 'dark' if paged else 'light')
    writes = []

    def intercept(route):
        request = route.request
        if request.method != 'GET':
            writes.append(request.method)
            return route.abort()
        if not request.url.startswith(BASE + '/'):
            return route.abort()
        url = urlsplit(request.url)
        if url.path.rstrip('/') == '/api/banks':
            return route.fulfill(json=bank_page(banks, url.query))
        # page_for serves all other API reads from fixtures and restricts shell assets.
        return route.fallback()

    context.route('**/*', intercept)
    if hasattr(context, 'route_web_socket'):
        context.route_web_socket('**/*', lambda socket: socket.close())
    # The localized shell and the base picker use different ellipses.
    search = page.get_by_role('textbox', name='搜索记忆库')
    select_all = page.locator('thead').get_by_role('checkbox')
    checked = page.locator('tbody [role="checkbox"][aria-checked="true"]')
    delete = page.get_by_role('button', name='删除所选', exact=True)

    def folder(key):
        return page.locator(f'[data-hs-folder="{key}"]')

    def verify(key, ids=None):
        ids = expected[key] if ids is None else ids
        expect(folder(key)).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('[data-hs-folder][aria-pressed="true"]')).to_have_count(1)
        # Names and aliases collide across agents. Compare the actual navigation targets.
        page.wait_for_function('''wanted => {
            const links = [...document.querySelectorAll('tbody a[href^="/banks/"]')];
            const ids = links.filter(a => a.getClientRects().length)
                .map(a => decodeURIComponent(a.pathname.slice('/banks/'.length)));
            return JSON.stringify(ids.sort()) === JSON.stringify(wanted);
        }''', arg=sorted(ids), timeout=8000)
        expect(page.locator('tbody').get_by_role('checkbox')).to_have_count(len(ids))

    def unselected():
        expect(checked).to_have_count(0)
        expect(delete).to_be_hidden()

    def switch(key):
        folder(key).click()
        expect(search).to_have_value('')
        verify(key)
        unselected()

    try:
        page.goto(BASE + '/dashboard', wait_until='load', timeout=18000)
        verify('codex')
        if not paged:
            select_all.click()
            expect(checked).to_have_count(4)
            expect(page.get_by_text('已选择 4 个', exact=True)).to_be_visible()
            delete.click()
            dialog = page.locator('[role="alertdialog"], [role="dialog"]').filter(
                has=page.locator('#bulk-delete-confirm'))
            expect(dialog).to_be_visible()
            expect(dialog.locator('li')).to_have_count(4)
            for uid in expected['codex']:
                expect(dialog.locator(f'li[title="{uid}"]')).to_have_text(uid)
            dialog.get_by_role('button', name='取消', exact=True).click()
            expect(dialog).to_be_hidden()
            expect(checked).to_have_count(4)
            select_all.click()
            unselected()
            verify('codex')

        search.fill('星图')
        verify('codex', [CODEX_ATLAS])
        select_all.click()
        expect(checked).to_have_count(1)
        expect(page.get_by_text('已选择 1 个', exact=True)).to_be_visible()
        switch('dsh')
        search.fill('星图')
        verify('dsh', [DSH_ATLAS])
        search.clear()
        verify('dsh')
        select_all.click()
        expect(checked).to_have_count(2)
        switch('other')
        switch('codex')
        switch('dsh')
        page.reload(wait_until='load', timeout=18000)
        verify('dsh')
        unselected()
        if errors or missing or writes:
            raise AssertionError(f'page errors={errors}, missing mocks={missing}, blocked writes={writes}')
        print(f'PASS folders, {len(banks)} fictional banks | search, selection, switching, reload | no writes')
    finally:
        context.close()


if __name__ == '__main__':
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chrome', headless=True)
        try:
            exercise(browser)
            exercise(browser, paged=True)
        finally:
            browser.close()
