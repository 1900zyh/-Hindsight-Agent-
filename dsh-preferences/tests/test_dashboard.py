"""Opt-in browser checks for the Chinese Hindsight dashboard.

Set DSH_UI_TEST_PORT to the loopback UI port and run this file with a Python
that has Playwright and Chrome. Only UI shells and assets may reach that port.
The catalog and every API response live in memory.
"""

import os
import json
import re
from pathlib import Path
import sys
import unittest
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlsplit

PORT = os.environ.get('DSH_UI_TEST_PORT')
if PORT:
    if not re.fullmatch(r'[0-9]{1,5}', PORT) or not 1 <= int(PORT) <= 65535:
        raise ValueError('DSH_UI_TEST_PORT must be a local port number from 1 through 65535')
    from playwright.sync_api import expect, sync_playwright


PREFERENCES = {
    'codex': ('personal-preferences', 'Codex 个人偏好', '仅在 Codex 项目间共享', 7),
    'dsh': ('personal-preferences-dsh', 'DSH 个人偏好', '仅在 DSH 项目间共享', 3),
}
PROJECTS = {
    'codex': ['codex-orbit', 'codex-library'],
    'dsh': ['coding-agent::orbit', 'dsh::notes', 'dsh-lab'],
    'other': ['archive'],
}
ASSET = re.compile(r'/(?:_next/static/|img/|fonts/)[\w./@+~%-]+|/'
                   r'(?:favicon\.(?:png|ico)|logo\.png|manifest\.json|icon-512\.png|apple-touch-icon\.png)')


def catalog(owners=PREFERENCES, projects=PROJECTS):
    def bank(uid, name, count):
        stamp = '2025-01-01T12:00:00Z'
        return dict(bank_id=uid, name=name, fact_count=count, matched_aliases=[], mission='',
                    created_at=stamp, updated_at=stamp, last_document_at=stamp, last_write_at=stamp)

    # The two Orbit projects deliberately collide by display name. Localized
    # preference titles are absent from the API, just as for an ID-only bank.
    rows = [bank(uid, '星图示例' if uid.endswith('orbit') else uid, 2)
            for ids in projects.values() for uid in ids]
    for owner in owners:
        uid, _, _, count = PREFERENCES[owner]
        rows.append(bank(uid, uid, count))
    return rows


def mock_api(path, query, banks):
    params = parse_qs(query)
    args = {key: values[0] for key, values in params.items()}
    offset, limit = int(args.get('offset', 0)), int(args.get('limit', 50))
    resource, *tail = path.removeprefix('/api/').split('/')
    uid = tail[0] if tail else args.get('bank_id')
    sub = '/'.join(tail[1:])
    empty = dict(items=[], total=0, limit=limit, offset=offset)
    if path == '/api/version':
        return dict(api_version='1.4.1', features=dict(knowledge_banks=True, observations=True, worker=True))
    if path == '/api/banks':
        term = args.get('q', '').strip().casefold()
        matches = [row for row in banks if any(term in row[field].casefold() for field in ('bank_id', 'name'))]
        return dict(banks=matches[offset:offset + limit], total=len(matches), limit=limit, offset=offset)
    if resource == 'banks':
        if not sub:
            return next((row for row in banks if row['bank_id'] == uid), None)
        if sub == 'config':
            return dict(bank_id=uid, config={}, overrides={}, defaults={})
        if sub == 'sessions/activity':
            return dict(turns=[], thoughts=[])
        if sub in ('aliases', 'mental-models', 'directives', 'observations', 'observations/scopes',
                   'webhooks', 'sessions', 'tags'):
            return {**empty, sub.split('/')[-1]: []}
    if resource == 'stats':
        if sub == 'memories-timeseries':
            return dict(trunc='day', buckets=[])
        return dict(bank_id=uid, total_nodes=0, total_documents=0, total_links=0, total_observations=0,
                    nodes_by_fact_type={}, links_by_link_type={}, operations_by_status={},
                    pending_consolidation=0, failed_consolidation=0, last_consolidated_at=None)
    if resource in ('operations', 'documents', 'entities', 'knowledge-banks'):
        return {**empty, 'banks' if resource == 'knowledge-banks' else resource: [], 'nodes': [], 'edges': []}
    if resource == 'graph':
        return dict(table_rows=[], total_units=0, nodes=[], edges=[])
    if resource == 'list':
        return empty
    if path in ('/api/pages/tree', '/api/observations/tree'):
        return dict(roots=[])
    return None


class PreferencesFixture:
    """Isolated mutable owners. No request, even an invalid one, goes to a live API."""

    def __init__(self):
        self.calls = []
        self.items = {owner: [] for owner in PREFERENCES}
        self.summaries = {}
        self.serial = 0
        self.csrf = {'codex': 'a' * 64, 'dsh': 'b' * 64}
        self.unavailable = set()
        for owner, active, candidates in (('codex', 2, 1), ('dsh', 4, 2)):
            for i in range(active):
                self.add(owner, f'{owner} 生效样例 {i}', local=i == 0, pending=i == 1)
            for i in range(candidates):
                self.add(owner, f'{owner} 候选样例 {i}', candidate=True, projects=i + 1)
            event = dict(at=1700000000000, event='stop', result='ok', label='候选已更新', ms=17)
            self.summaries[owner] = dict(version=1, enabled=True, updatedAt=event['at'], recent=[event],
                extraction=dict(version=1,state='completed',requestedAt=1700000000000,retryAt=0,
                                total=0,pending=0,processed=0,newCandidates=0,newActive=0,error='',
                                mode='incremental',defaultMode='full',scanned=0,reviewCount=0,reviewItems=[]))
            self.count(owner)

    def version(self):
        self.serial += 1
        return f'2025-01-01T12:00:00.{self.serial:06d}+00:00'

    def add(self, owner, text, *, local=False, pending=False, candidate=False, projects=1):
        version = self.version()
        item = dict(id=f'{self.serial:032x}', version=version, text=text, scope='通用',
                    reason='合成偏好依据', status='candidate' if candidate else 'active',
                    manual=not candidate, score=68 if candidate else 100, projects=projects,
                    localOnly=local, sync='local' if local or candidate else 'pending' if pending else 'synced')
        self.items[owner].append(item)
        return item

    def count(self, owner):
        items = self.items[owner]
        pending = sum(row['sync'] == 'pending' for row in items)
        progress = [row['projects'] for row in items if row['status'] == 'candidate']
        self.summaries[owner].update(active=len(items) - len(progress), candidate=len(progress), progress=progress,
                                     pending=pending, localOnly=sum(row['localOnly'] for row in items))

    def apply(self, owner, data, headers):
        action = data['action']
        payload = {k: v for k, v in data.items() if k != 'action'}
        items = self.items[owner]
        if headers.get('x-preferences-client') != 'dashboard-v3':
            raise ValueError('client')
        if action not in ('summary', 'list') and headers.get('x-preferences-csrf') != self.csrf[owner]:
            raise ValueError('csrf')
        if action in ('summary', 'list', 'sync') and payload:
            raise ValueError('extra parameters')
        if action in ('save', 'remove'):
            fields = {'text', 'scope', 'localOnly'} if action == 'save' else set()
            existing = 'id' in payload or action == 'remove'
            if existing:
                fields.update(('id', 'version'))
            if set(payload) != fields:
                raise ValueError('item fields')
            if existing:
                row = next((r for r in items if r['id'] == data['id'] and r['version'] == data['version']), None)
                if row is None:
                    raise ValueError('stale or wrong owner')
            if action == 'remove':
                items.remove(row)
            else:
                local = data['localOnly']
                if type(local) is not bool or not all(isinstance(data[k], str) and data[k].strip()
                                                      for k in ('text', 'scope')):
                    raise ValueError('invalid preference')
                if not existing:
                    row = self.add(owner, data['text'], local=local)
                row.update(text=data['text'], scope=data['scope'], localOnly=local, version=self.version(),
                           sync='local' if local else 'pending', status='active', manual=True, score=100)
        elif action == 'toggle':
            if set(payload) != {'enabled'} or type(data['enabled']) is not bool:
                raise ValueError('toggle')
            self.summaries[owner]['enabled'] = data['enabled']
        elif action == 'sync':
            for row in items:
                if row['sync'] == 'pending':
                    row['sync'] = 'synced'
        elif action not in ('summary', 'list'):
            raise ValueError('unknown action')
        if action not in ('summary', 'list'):
            self.count(owner)
        self.calls.append((owner, action))
        result = dict(ok=True, owner=owner, csrf=self.csrf[owner], summary=self.summaries[owner])
        if action != 'summary':
            result['items'] = items
        return result

    def handle(self, route, owner, errors):
        request = route.request
        if request.method != 'POST' or urlsplit(request.url).query:
            errors.append('Invalid local preferences request')
            return route.abort()
        if owner in self.unavailable:
            return route.fulfill(status=503, json={'ok': False})
        try:
            result = self.apply(owner, request.post_data_json, request.headers)
        except (ValueError, KeyError, TypeError, AttributeError):
            errors.append('Unexpected local preferences payload or headers for ' + owner)
            return route.fulfill(status=400, json={'ok': False})
        return route.fulfill(json=result)


def guard(origin, banks, errors, fixture, replacements=None):
    shells = {'/dashboard', *('/banks/' + bank['bank_id'] for bank in banks)}

    def handle(route):
        request = route.request
        if not request.url.startswith(origin + '/'):
            return route.abort()
        url = urlsplit(request.url)
        path = unquote(url.path).rstrip('/')
        local = re.fullmatch(r'/api/local-preferences/(codex|dsh)', path)
        if local:
            return fixture.handle(route, local[1], errors)
        if request.method != 'GET':
            errors.append('Blocked ' + request.method)
            return route.abort()
        name=url.path.rsplit('/',1)[-1]
        if replacements and name in replacements:
            return route.fulfill(body=replacements[name],content_type='application/javascript')
        if path.startswith('/_next/static/dsh-preferences/'):
            errors.append('Obsolete static preferences request')
            return route.abort()
        if path == '/api' or path.startswith('/api/'):
            data = mock_api(path, url.query, banks)
            if data is None:
                errors.append('Missing fixture for ' + path)
                return route.fulfill(status=404, json={})
            return route.fulfill(json=data)
        if ('..' in path.split('/') or '\\' in path or '%' in path
                or (path not in shells and not ASSET.fullmatch(url.path))):
            return route.abort()
        # Intercept even the first redirect instead of following it to an API
        # or another origin. The local dashboard has direct, stable shell URLs.
        response = route.fetch(max_redirects=0, timeout=15000)
        if 300 <= response.status < 400:
            errors.append('Blocked redirect for ' + path)
            return route.abort()
        return route.fulfill(response=response)

    return handle


@unittest.skipUnless(PORT, 'Set DSH_UI_TEST_PORT to run the isolated browser tests')
class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = 'http://127.0.0.1:' + str(int(PORT))
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(channel='chrome', headless=True)
        cls.addClassCleanup(cls.browser.close)
        cls.preview={}
        if os.environ.get('DSH_EXTRACTION_PREVIEW_ROOT'):
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'dashboard'))
            import ui_layout
            root=Path(os.environ['DSH_EXTRACTION_PREVIEW_ROOT'])
            state=json.loads((root/'build.json').read_bytes())
            for key in ui_layout.ASSETS:
                name=state['scripts'][key]['file']
                data=ui_layout.render((root/ui_layout.CHUNKS/name).read_bytes(),key)
                cls.preview[name]=data
                alias=state.get('preferences_ui',{}).get('runtimeAliases',{}).get(key)
                if alias:cls.preview[alias]=data

    @contextmanager
    def dashboard(self, banks, width=1440, fixture=None, theme=None):
        errors = []
        context = self.browser.new_context(locale='zh-CN', viewport=dict(width=width, height=900),
                                           color_scheme=theme or ('dark' if width < 960 else 'light'),
                                           service_workers='block', reduced_motion='reduce')
        try:
            context.route('**/*', guard(self.origin, banks, errors, fixture or PreferencesFixture(),self.preview))
            context.route_web_socket('**/*', lambda socket: socket.close())
            page = context.new_page()
            page.on('pageerror', lambda exc: errors.append(str(exc)[:200]))
            page.set_default_timeout(8000)
            page.set_default_navigation_timeout(20000)
            page.goto(self.origin + '/dashboard', wait_until='load')
            yield page
        finally:
            # Quiesce Next.js prefetch before closing Playwright's request
            # context. Keep the mock in place until the page has gone away.
            for tab in context.pages:
                tab.close()
            context.unroute_all(behavior='wait')
            context.close()
        self.assertEqual(errors, [])

    def rows(self, page, expected):
        page.wait_for_function('''ids => {
            const links = [...document.querySelectorAll('tbody a[href^="/banks/"]')];
            const actual = links.map(a => decodeURIComponent(a.pathname.slice(7)));
            return JSON.stringify(actual.sort()) === JSON.stringify(ids);
        }''', arg=sorted(expected))
        expect(page.locator('tbody [role="checkbox"]')).to_have_count(len(expected))

    def folder(self, page, key, owners=PREFERENCES, projects=PROJECTS):
        expect(page.locator(f'[data-hs-folder="{key}"]')).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('[data-hs-folder][aria-pressed="true"]')).to_have_count(1)
        for folder, ids in projects.items():
            expect(page.locator(f'[data-hs-folder="{folder}"] .hs-folder-info > span')).to_have_text(
                f'{len(ids)} 个项目')
        self.rows(page, projects.get(key, []))
        expect(page.locator('tbody [aria-checked="true"]')).to_have_count(0)
        expect(page.locator('[data-hs-personal]')).to_have_count(int(key in owners))
        if key in owners:
            uid, title, scope, count = PREFERENCES[key]
            card = page.locator(f'[data-hs-personal="{uid}"][data-hs-owner="{key}"]')
            expect(card).to_be_visible()
            expect(card).to_have_attribute('href', '/banks/' + uid)
            expect(card.locator('strong')).to_have_text(title)
            expect(card.locator('.hs-personal-scope')).to_have_text(scope)
            expect(card.locator('.hs-personal-count')).to_have_text(f'{count} 条记忆')
            expect(card.locator('[role="checkbox"], input[type="checkbox"]')).to_have_count(0)
            page.evaluate('document.fonts.ready')
            self.assertTrue(page.evaluate('''() => document.documentElement.scrollWidth <= innerWidth &&
                [...document.querySelectorAll('.hs-folders button, [data-hs-personal]')].every(el => {
                    const box = el.getBoundingClientRect();
                    return box.left >= -1 && box.right <= innerWidth + 1 && el.scrollWidth <= el.clientWidth + 1;
                })'''))

    def test_search_selection_and_switching(self):
        for width in (1440, 390):
            with self.subTest(width=width), self.dashboard(catalog(), width) as page:
                for key, label in (('codex', 'Codex'), ('dsh', 'DSH'), ('other', '其他')):
                    page.locator(f'[data-hs-folder="{key}"]').click()
                    self.folder(page, key)
                    search = page.locator(f'input[title="{label}"]')
                    expect(search).to_have_value('')
                    if key in PREFERENCES:
                        search.fill('星图')
                        self.rows(page, PROJECTS[key][:1])
                        # The directory briefly clears rows during its debounce.
                        # Wait for a real (intercepted) search before checking an empty result.
                        with page.expect_response(lambda response: (
                                urlsplit(response.url).path.rstrip('/') == '/api/banks'
                                and parse_qs(urlsplit(response.url).query).get('q') == ['personal-preferences'])):
                            search.fill('personal-preferences')
                        self.rows(page, [])
                        expect(page.locator(f'[data-hs-personal][data-hs-owner="{key}"]')).to_be_visible()
                        search.clear()
                        self.rows(page, PROJECTS[key])
                    page.locator('thead [role="checkbox"]').click()
                    total = len(PROJECTS[key])
                    expect(page.locator('tbody [aria-checked="true"]')).to_have_count(total)
                    expect(page.get_by_text(f'已选择 {total} 个', exact=True)).to_be_visible()
                page.locator('[data-hs-folder="dsh"]').click()
                page.locator('input[title="DSH"]').fill('星图')
                self.rows(page, PROJECTS['dsh'][:1])
                page.locator('[data-hs-folder="codex"]').click()
                expect(page.locator('input[title="Codex"]')).to_have_value('')
                self.folder(page, 'codex')
                page.locator('[data-hs-folder="dsh"]').click()
                page.reload(wait_until='load')
                self.folder(page, 'dsh')

    @staticmethod
    def panel(page, owner):
        return page.locator(f'.hs-dsh-panel[data-owner="{owner}"]')

    def test_status_summary_is_desktop_only_and_separate_from_bank_count(self):
        fixture = PreferencesFixture()
        with self.dashboard(catalog(), fixture=fixture) as page:
            for owner, active, candidate in (('codex', 2, 1), ('dsh', 4, 2)):
                if owner == 'dsh':
                    page.locator('[data-hs-folder="dsh"]').click()
                self.folder(page, owner)
                panel = self.panel(page, owner)
                expect(page.locator('.hs-dsh-panel')).to_have_count(1)
                expect(panel.locator('[data-metric="active"]')).to_contain_text(f'已生效 {active} · 其中 1 条仅本机')
                prefix = '最高进度' if candidate > 1 else '进度'
                expect(panel.locator('[data-metric="candidate"]')).to_contain_text(
                    f'候选 {candidate} · {prefix} {candidate}/3 个项目')
                expect(panel.locator('[data-metric="pending"]')).to_have_text('待同步 1')
                expect(panel.locator('.dsh-state')).to_have_text('学习已开启')
                expect(panel.locator('.dsh-last')).to_contain_text('回合结束 · 成功 · 候选已更新')
                expect(panel.locator('[data-open-prefs]')).to_have_text('管理偏好')
                expect(panel.locator('[data-open-prefs]')).to_have_attribute('href', '/banks/' + PREFERENCES[owner][0])
                expect(panel).not_to_contain_text('开始菜单')
                expect(panel.locator('ol')).to_be_hidden()
                panel.get_by_role('button', name='运行记录').click()
                expect(panel.locator('ol')).to_be_visible()
                expect(panel.locator('ol li')).to_have_count(1)
                expect(panel.locator('ol li')).to_contain_text('17 毫秒')
                expect(panel.locator('ol time')).to_have_attribute('datetime', '2023-11-14T22:13:20.000Z')
                panel.get_by_role('button', name='收起记录').click()
                expect(panel.locator('ol')).to_be_hidden()
                self.assertIn((owner, 'summary'), fixture.calls)
            page.locator('[data-hs-folder="codex"]').click()
            expect(self.panel(page, 'dsh')).to_have_count(0)
            expect(self.panel(page, 'codex').locator('[data-metric="active"]')).to_contain_text('已生效 2')
            page.locator('[data-hs-folder="other"]').click()
            expect(page.locator('.hs-dsh-panel')).to_have_count(0)
            self.assertEqual(set(fixture.calls), {('codex', 'summary'), ('dsh', 'summary')})
        fixture.calls.clear()
        with self.dashboard(catalog(), width=390, fixture=fixture) as page:
            page.locator('[data-hs-folder="dsh"]').click()
            self.folder(page, 'dsh')
            expect(page.locator('.hs-dsh-panel')).to_have_count(0)
            self.assertEqual(fixture.calls, [])

    def test_summary_missing_paused_and_runtime_failure(self):
        fixture = PreferencesFixture()
        fixture.unavailable.add('dsh')
        with self.dashboard(catalog(), width=1000, fixture=fixture, theme='dark') as page:
            page.locator('[data-hs-folder="dsh"]').click()
            panel = self.panel(page, 'dsh')
            refresh = panel.get_by_role('button', name='刷新状态')
            last = panel.locator('.dsh-last')
            expect(last).to_contain_text('本机状态暂不可用')
            expect(panel.locator('[data-metric]')).to_have_count(0)
            fixture.unavailable.remove('dsh')
            summary = fixture.summaries['dsh']
            summary['enabled'] = False
            refresh.click()
            expect(panel.locator('.dsh-state')).to_have_text('已暂停')
            expect(last).to_contain_text('候选已更新')
            summary['enabled'] = True
            summary['recent'].insert(0, dict(at=1700000001000, event='prompt', result='error',
                                             label='运行超时', ms=3000, trace='PRIVATE_FIXTURE'))
            refresh.click()
            expect(last).to_contain_text('提问 · 失败 · 运行超时')
            expect(panel.locator('.dsh-state')).to_have_text('学习已开启')
            expect(panel.locator('[data-hs-history-summary]')).to_contain_text('历史事件')
            panel.get_by_role('button', name='运行记录').click()
            expect(panel.locator('ol li')).to_have_count(2)
            expect(panel.locator('ol li').first).to_contain_text('3000 毫秒')
            expect(panel).not_to_contain_text('PRIVATE_FIXTURE')
            self.assertTrue(panel.evaluate('(el) => el.scrollWidth <= el.clientWidth + 1'))
            summary['unavailable'] = True
            refresh.click()
            expect(last).to_contain_text('本机状态暂不可用')
            expect(panel.locator('[data-metric]')).to_have_count(0)
            del summary['unavailable']
            summary.update(active=0, candidate=0, localOnly=0, pending=0, recent=[], progress=[])
            refresh.click()
            expect(last).to_contain_text('暂无运行记录')
            expect(panel.locator('[data-metric="active"]')).to_have_text('已生效 0')
            expect(panel.locator('[data-metric="candidate"]')).to_have_text('候选 0')
            expect(panel.locator('ol')).to_have_count(0)

    def detail(self, page, owner):
        uid = PREFERENCES[owner][0]
        page.wait_for_function('id => location.pathname === "/banks/" + id', arg=uid)
        editor = page.locator(f'.hs-preferences[data-owner="{owner}"]')
        expect(editor).to_be_visible()
        expect(editor.locator('h1')).to_have_text(PREFERENCES[owner][1])
        expect(page.locator('.hs-preferences')).to_have_count(1)
        editor.locator('[data-tab="all"]').click()
        expect(editor).to_contain_text(f'{owner} 生效样例 0')
        other = 'dsh' if owner == 'codex' else 'codex'
        expect(editor).not_to_contain_text(f'{other} 生效样例')
        expect(editor).not_to_contain_text(f'{other} 候选样例')
        return editor

    @staticmethod
    def action(page, node, owner, action, request_action=None):
        def accepted(response):
            return (urlsplit(response.url).path == '/api/local-preferences/' + owner
                    and response.request.method == 'POST'
                    and response.request.post_data_json.get('action') == (request_action or action))
        with page.expect_response(accepted) as result:
            node.locator(f'[data-action="{action}"]').click()
        if result.value.status != 200:
            raise AssertionError('Unexpected mock response for ' + action)

    def test_desktop_github_link_on_dashboard_detail_and_reload(self):
        target = 'https://github.com/1900zyh/-Hindsight-Agent-'
        intercepted = []

        def repository(route):
            request = route.request
            intercepted.append((request.url, request.method, request.headers.get('referer')))
            return route.fulfill(status=200, content_type='text/html', body='<title>Offline repository</title>')

        with self.dashboard(catalog(), width=1440) as page:
            # The popup's first request is visible only at context level. Fulfill
            # this exact URL in memory and leave the existing network guard intact.
            page.context.route(target, repository)

            def check_link():
                link = page.get_by_role('link', name='GitHub', exact=True)
                expect(link).to_have_count(1)
                expect(link).to_be_visible()
                expect(link).to_have_attribute('href', target)
                expect(link).to_have_attribute('target', '_blank')
                self.assertTrue({'noopener', 'noreferrer'} <= set((link.get_attribute('rel') or '').split()))
                previous = page.url
                with page.context.expect_page() as opened:
                    link.click()
                popup = opened.value
                expect(popup).to_have_url(target)
                expect(popup).to_have_title('Offline repository')
                self.assertTrue(popup.evaluate('window.opener === null'))
                popup.close()
                self.assertEqual(page.url, previous)
                expect(link).to_be_visible()

            self.folder(page, 'codex')
            check_link()
            page.locator('[data-hs-personal="personal-preferences"]').click()
            self.detail(page, 'codex')
            check_link()
            page.reload(wait_until='load')
            self.detail(page, 'codex')
            check_link()
            self.assertEqual(intercepted, [(target, 'GET', None)] * 3)

    def test_desktop_link_card_reload_and_owner_switch(self):
        fixture = PreferencesFixture()
        with self.dashboard(catalog(), fixture=fixture) as page:
            for owner in ('codex', 'dsh'):
                page.locator(f'[data-hs-folder="{owner}"]').click()
                self.panel(page, owner).locator('[data-open-prefs]').click()
                editor = self.detail(page, owner)
                self.assertIn((owner, 'list'), fixture.calls)
                search = editor.get_by_role('searchbox', name='搜索偏好或场景')
                search.fill('候选样例 0')
                expect(editor.locator('li[data-pref-id]')).to_have_count(1)
                expect(editor.locator('li[data-pref-id]')).to_contain_text(f'{owner} 候选样例 0')
                search.fill('未命中样例')
                expect(editor).to_contain_text('没有匹配的偏好')
                editor.locator('[data-tab="activity"]').click()
                log = editor.locator('[data-pref-log] tbody tr')
                expect(log).to_have_count(1)
                expect(log.first).to_contain_text('候选已更新')
                page.reload(wait_until='load')
                editor = self.detail(page, owner)
                self.action(page, editor, owner, 'refresh', 'list')
                page.goto(self.origin + '/dashboard', wait_until='load')
                page.locator(f'[data-hs-folder="{owner}"]').click()
                page.locator(f'[data-hs-personal="{PREFERENCES[owner][0]}"]').click()
                self.detail(page, owner)
                page.goto(self.origin + '/dashboard', wait_until='load')
            # Navigation through the switcher must discard the previous owner's editor.
            self.picker_groups(page)
            for owner in ('codex', 'dsh'):
                page.locator(f'[data-hs-agent="personal"][data-hs-owner="{owner}"] [cmdk-item]').click()
                self.detail(page, owner)
                self.picker_groups(page)
            page.locator('[data-hs-agent="other"] [cmdk-item]').click()
            page.wait_for_function('() => location.pathname === "/banks/archive"')
            expect(page.locator('.hs-preferences, .hs-dsh-panel')).to_have_count(0)
            self.assertTrue(all(action in ('list', 'summary') for _, action in fixture.calls))

    def test_confirm_candidates_and_toggle_independently(self):
        fixture = PreferencesFixture()
        with self.dashboard(catalog(), fixture=fixture) as page:
            for owner in PREFERENCES:
                page.goto(self.origin + '/banks/' + PREFERENCES[owner][0], wait_until='load')
                editor = self.detail(page, owner)
                editor.locator('[data-tab="candidate"]').click()
                candidates = editor.locator('li[data-pref-id]')
                count = fixture.summaries[owner]['candidate']
                expect(candidates).to_have_count(count)
                target = next(r for r in fixture.items[owner] if r['status'] == 'candidate')
                row = editor.locator(f'li[data-pref-id="{target["id"]}"]')
                expect(row).to_contain_text('1/3 个项目')
                dialog = page.locator('dialog[open]')
                row.locator('[data-action="confirm"]').click()
                expect(dialog.locator('[data-action="save"]')).to_have_text('确认并保存')
                expect(dialog.locator('textarea[name="text"]')).to_have_value(target['text'])
                self.assertEqual(target['status'], 'candidate')
                dialog.locator('[data-action="cancel"]').click()
                expect(dialog).to_have_count(0)
                self.assertEqual(target['status'], 'candidate')
                row.locator('[data-action="confirm"]').click()
                self.action(page, dialog, owner, 'save')
                expect(dialog).to_have_count(0)
                self.assertEqual(target['status'], 'active')
                self.assertEqual(fixture.summaries[owner]['candidate'], count - 1)
                editor.locator('[data-tab="active"]').click()
                expect(row).to_contain_text(target['text'])
                self.action(page, editor, owner, 'toggle')
                self.assertFalse(fixture.summaries[owner]['enabled'])
                expect(editor.locator('[data-action="toggle"]')).to_have_text('恢复学习')
                if owner == 'codex':
                    self.assertTrue(fixture.summaries['dsh']['enabled'])
                    self.assertEqual(fixture.summaries['dsh']['candidate'], 2)
                self.action(page, editor, owner, 'toggle')
                self.assertTrue(fixture.summaries[owner]['enabled'])
                expect(editor.locator('[data-action="toggle"]')).to_have_text('暂停学习')
                self.action(page, editor, owner, 'sync')
                self.assertEqual(fixture.summaries[owner]['pending'], 0)
                expect(editor.locator('.hp-msg[role="status"]')).to_contain_text('同步完成')
            for owner in PREFERENCES:
                self.assertEqual(fixture.calls.count((owner, 'save')), 1)

    def test_create_edit_cancel_and_remove_local_preference(self):
        for owner in PREFERENCES:
            fixture = PreferencesFixture()
            other = 'codex' if owner == 'dsh' else 'dsh'
            with self.subTest(owner=owner), self.dashboard(catalog(), fixture=fixture) as page:
                page.goto(self.origin + '/banks/' + PREFERENCES[owner][0], wait_until='load')
                editor = self.detail(page, owner)
                dialog = page.locator('dialog[open]')
                editor.locator('[data-action="new"]').click()
                expect(dialog.locator('[data-action="save"]')).to_be_disabled()
                text = f'{owner} 测试文本'
                dialog.locator('[name="scope"]').fill('摄影|拍照')
                dialog.locator('textarea[name="text"]').fill(text)
                dialog.locator('input[name="localOnly"]').check()
                self.action(page, dialog, owner, 'save')
                expect(dialog).to_have_count(0)
                created = next(r for r in fixture.items[owner] if r['text'] == text)
                self.assertTrue(created['localOnly'])
                self.assertEqual(created['scope'], '摄影|拍照')
                editor.locator('[data-tab="all"]').click()
                row = editor.locator(f'li[data-pref-id="{created["id"]}"]')
                expect(row).to_contain_text(text)
                expect(row).to_contain_text('仅本机')
                row.locator('[data-action="edit"]').click()
                expect(dialog.locator('input[name="localOnly"]')).to_be_checked()
                dialog.locator('textarea[name="text"]').fill(text + '修改')
                self.action(page, dialog, owner, 'save')
                expect(dialog).to_have_count(0)
                expect(row).to_contain_text(text + '修改')
                row.locator('[data-action="remove"]').click()
                dialog.locator('[data-action="cancel"]').click()
                expect(dialog).to_have_count(0)
                expect(row).to_be_visible()
                row.locator('[data-action="remove"]').click()
                self.action(page, dialog, owner, 'delete', 'remove')
                expect(dialog).to_have_count(0)
                expect(row).to_have_count(0)
                self.assertNotIn(created, fixture.items[owner])
                self.assertFalse(any(r['text'].startswith(text) for r in fixture.items[other]))
                self.assertEqual([(agent, action) for agent, action in fixture.calls if action not in ('summary', 'list')],
                                 [(owner, 'save'), (owner, 'save'), (owner, 'remove')])

    def picker_groups(self, page, owners=PREFERENCES):
        page.locator('button[role="combobox"]').first.click()
        expect(page.locator('[data-hs-agent="personal"]')).to_have_count(len(owners))
        for owner in owners:
            _, title, scope, _ = PREFERENCES[owner]
            group = page.locator(f'[data-hs-agent="personal"][data-hs-owner="{owner}"]')
            expect(group.locator('[cmdk-group-heading]')).to_have_text(scope)
            expect(group.locator('[cmdk-item]')).to_have_count(1)
            expect(group.locator('[cmdk-item]')).to_contain_text(title)

    def test_picker_and_card_navigation(self):
        for width in (1440, 390):
            with self.subTest(width=width), self.dashboard(catalog(), width) as page:
                self.folder(page, 'codex')
                for owner in ('dsh', 'codex'):
                    uid, title, _, _ = PREFERENCES[owner]
                    self.picker_groups(page)
                    for key, ids in PROJECTS.items():
                        expect(page.locator(f'[data-hs-agent="{key}"] [cmdk-item]')).to_have_count(len(ids))
                    page.locator('[cmdk-input]').fill(title)
                    expect(page.locator('[data-hs-agent] [cmdk-item]')).to_have_count(1)
                    page.locator(f'[data-hs-agent="personal"][data-hs-owner="{owner}"] [cmdk-item]').click()
                    page.wait_for_function('id => location.pathname === "/banks/" + id', arg=uid)
                    expect(page.locator('button[role="combobox"]').first).to_contain_text(title)
                    page.goto(self.origin + '/dashboard', wait_until='load')
                    self.folder(page, owner)
                    page.locator(f'[data-hs-personal="{uid}"]').click()
                    page.wait_for_function('id => location.pathname === "/banks/" + id', arg=uid)
                    expect(page.locator('button[role="combobox"]').first).to_contain_text(title)
                    page.goto(self.origin + '/dashboard', wait_until='load')
                    self.folder(page, owner)

    def test_one_or_neither_preference_bank(self):
        for owners in (('codex',), ('dsh',), ()):
            with self.subTest(owners=owners), self.dashboard(catalog(owners)) as page:
                for key in PROJECTS:
                    page.locator(f'[data-hs-folder="{key}"]').click()
                    self.folder(page, key, owners)
                self.picker_groups(page, owners)
                expect(page.locator('[data-hs-agent="other"] [cmdk-item]')).to_have_count(1)
                expect(page.locator('[data-hs-agent="personal"]')).to_have_count(len(owners))

    def test_mobile_without_preferences_and_empty_catalog(self):
        with self.dashboard(catalog(()), 390) as page:
            self.rows(page, [uid for ids in PROJECTS.values() for uid in ids])
            expect(page.locator('[data-hs-personal], [data-hs-folder]')).to_have_count(0)
        with self.dashboard([]) as page:
            expect(page.get_by_text('请创建第一个记忆库', exact=False)).to_be_visible()
            expect(page.locator('[data-hs-personal], [data-hs-folder]')).to_have_count(0)

    def test_only_dsh_preferences(self):
        projects = {'codex': [], 'dsh': []}
        with self.dashboard(catalog(('dsh',), projects), 390) as page:
            self.folder(page, 'dsh', ('dsh',), projects)
            expect(page.locator('[data-hs-folder="other"]')).to_have_count(0)
            self.picker_groups(page, ('dsh',))

    def test_preferences_after_first_page(self):
        projects = {key: ids.copy() for key, ids in PROJECTS.items()}
        for key in ('codex', 'dsh'):
            projects[key].extend(f'{key}-sample-{n}' for n in range(25))
        with self.dashboard(catalog(projects=projects)) as page:
            self.folder(page, 'codex', projects=projects)
            page.locator('[data-hs-folder="dsh"]').click()
            self.folder(page, 'dsh', projects=projects)
            self.picker_groups(page)


if __name__ == '__main__':
    unittest.main(verbosity=2)
