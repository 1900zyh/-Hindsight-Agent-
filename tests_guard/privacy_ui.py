"""Offline M098 test of the real dashboard editor in a fresh Chrome profile.

Run python -B -X utf8 -m tests_guard.privacy_ui with HS_WEB_ROOT pointing to
the localized 1.4.1 web-ui. Only pinned React runtime assets are read from that
installation. Playwright supplies all pages and API responses in memory.
"""
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import unittest

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / 'dsh-preferences' / 'dashboard'
ORIGIN = 'http://127.0.0.1:18961'
# The production JS module numbers below are specific to this control plane.
RUNTIME = {
    '17fms_jsrb1ne.js': 'b4585bb68dab3247a7634563585d368f835276e5d64430e18dabc4bc1d4e8e64',
    '2_1mc84f1ajcg.js': 'bea4782de41ece24867657f52f16246b26e353f1e00977bdf647f2f2924461be',
    'turbopack-2u1d16houkiyo.js': '439be7f075d69bbf510ceca09cbc0856956be6f1268f40948a2566148e13de07',
}


def assets():
    web = Path(os.environ.get('HS_WEB_ROOT', ROOT / 'web-ui'))
    chunks = web / 'node_modules/@vectorize-io/hindsight-control-plane/standalone/.next/static/chunks'
    scripts = {}
    for name, digest in RUNTIME.items():
        data = (chunks / name).read_bytes()
        if sha256(data).hexdigest() != digest:
            raise ValueError('Unexpected dashboard runtime asset ' + name)
        scripts['/_next/static/chunks/' + name] = data
    names = ('client.js', 'manual_extract.js', 'detail.js')
    sources = {name: (DASHBOARD / name).read_bytes() for name in (*names, 'extraction_layout.css')}
    css = sources['extraction_layout.css'].decode('utf8')
    component = '\n'.join(sources[name].decode('utf8') for name in names)
    # Only replace the Next router and server shell. Mount the production
    # component with the control plane's own React, JSX runtime and ReactDOM.
    scripts['/mount.js'] = '\n'.join([
        'TURBOPACK.push([document.currentScript, "editor", mod => {',
        'const s = mod.r(271645), t = mod.r(843476), dom = mod.r(88014);',
        'const hsExtractionCSS = ' + json.dumps(css) + ';',
        component,
        'const bankId = location.pathname.split("/").at(-1);',
        'dom.createRoot(document.querySelector("main")).render(t.jsx(HsPreferences,{bankId}));',
        '}]);',
        'TURBOPACK.push([document.currentScript, {otherChunks:[], runtimeModuleIds:["editor"]}]);',
    ]).encode()
    html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<style>:root{--card:#fff;--border:#ccc;--foreground:#161616;--muted-foreground:#444}</style>'
            '<main></main>' + ''.join(f'<script src="{url}"></script>' for url in scripts) + '</html>')
    return html, scripts, {name: sha256(data).hexdigest() for name, data in sources.items()}


class PrivacyUI(unittest.TestCase):
    evidence = []

    @classmethod
    def setUpClass(cls):
        fixture = DASHBOARD.parent / 'tests/test_dashboard.py'
        spec = importlib.util.spec_from_file_location('dashboard_samples', fixture)
        cls.samples = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.samples)
        cls.html, cls.scripts, cls.source_hashes = assets()
        pw = cls.enterClassContext(sync_playwright())
        cls.browser = pw.chromium.launch(channel='chrome', headless=True, args=[
            '--disable-background-networking', '--disable-component-update', '--no-first-run',
            '--host-resolver-rules=MAP * ~NOTFOUND'])
        cls.addClassCleanup(cls.browser.close)

    def check_editor(self, owner):
        fixture = self.samples.PreferencesFixture()
        bank, title, _, _ = self.samples.PREFERENCES[owner]
        page_url = ORIGIN + '/banks/' + bank
        calls, errors, served = [], [], {}
        context = self.browser.new_context(offline=True, service_workers='block', locale='zh-CN',
                                           viewport={'width': 1280, 'height': 900})
        self.addCleanup(context.close)

        def serve(route):
            request = route.request
            if request.method == 'GET' and request.url == page_url:
                return route.fulfill(body=self.html, content_type='text/html; charset=utf-8')
            path = request.url.removeprefix(ORIGIN)
            script = self.scripts.get(path)
            if request.method == 'GET' and request.url == ORIGIN + path and script is not None:
                served[path.rsplit('/', 1)[-1]] = sha256(script).hexdigest()
                return route.fulfill(body=script, content_type='application/javascript; charset=utf-8')
            if request.url == ORIGIN + '/api/local-preferences/' + owner and request.method == 'POST':
                data = request.post_data_json
                calls.append(data)
                if data['action'] in ('list', 'summary', 'save'):
                    return fixture.handle(route, owner, errors)
            errors.append('Blocked an unexpected request')
            return route.abort()

        context.route('**/*', serve)
        context.route_web_socket('**/*', lambda socket: socket.close())
        page = context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)[:180]))
        page.set_default_timeout(6000)
        page.goto(page_url, wait_until='load')
        self.assertFalse(errors, errors)
        expect(page.get_by_role('heading', name=title)).to_be_visible()
        page.get_by_role('button', name='新增偏好').click()
        dialog = page.get_by_role('dialog')
        check = dialog.get_by_role('checkbox', name='仅本机使用，不同步到 Hindsight')
        note = dialog.locator('.hp-box.hp-note')
        expect(check).not_to_be_checked()
        expect(note).to_contain_text('外部向量化服务')
        initial = note.inner_text()
        text = owner + ' 合成验收样例'
        dialog.locator('textarea').fill(text)
        check.check()
        expect(check).to_be_checked()
        expect(note).to_be_visible()
        expect(note).to_be_in_viewport(ratio=1)
        expect(note).to_contain_text(title.split()[0] + ' 的模型上下文')
        expect(note).to_contain_text('若使用外部模型，模型服务商可能看到偏好内容')
        expect(note).to_contain_text('已同步的旧副本会排队撤下')
        changed = note.inner_text()
        check.uncheck()
        expect(note).to_have_text(initial)
        self.assertFalse(any(call['action'] == 'save' for call in calls))
        check.check()
        dialog.get_by_role('button', name='保存偏好').click()
        expect(dialog).not_to_be_visible()
        row = page.locator('.hp-item').filter(has_text=text)
        expect(row.locator('.hp-local')).to_have_text('仅本机')
        row.get_by_role('button', name='编辑').click()
        expect(check).to_be_checked()
        expect(note).to_have_text(changed)
        expect(note).to_be_in_viewport(ratio=1)
        dialog.get_by_role('button', name='取消').click()
        expect(dialog).not_to_be_visible()
        self.assertFalse(errors, errors)
        self.assertEqual([c for c in calls if c['action'] == 'save'], [
            dict(action='save', scope='通用', text=text, localOnly=True)])
        self.assertTrue(all(key == owner for key, _ in fixture.calls))
        self.assertEqual(served, {**RUNTIME, 'mount.js': sha256(self.scripts['/mount.js']).hexdigest()})
        self.evidence.append(dict(case='M098', client=owner, browser='Chrome', offline=True,
                                  component='HsPreferences', api='synthetic', before=initial, after=changed,
                                  sha256=dict(sources=self.source_hashes, served=served),
                                  reopened=True, localOnly=True, calls=[c['action'] for c in calls]))

    def test_M098_codex_local_only_inference_notice(self):
        self.check_editor('codex')

    def test_M098_dsh_local_only_inference_notice(self):
        self.check_editor('dsh')


if __name__ == '__main__':
    result = unittest.main(verbosity=2, exit=False).result
    if not result.wasSuccessful():
        raise SystemExit(1)
    for observation in PrivacyUI.evidence:
        print('# guard-evidence ' + json.dumps(observation, ensure_ascii=False))
