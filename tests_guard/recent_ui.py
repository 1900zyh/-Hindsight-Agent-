"""Optional M063 browser regression. Run python -B -m tests_guard.recent_ui.

HS_WEB_ROOT points to an existing localized 1.4.1 web-ui installation. A fresh
Chrome profile loads a temporary copy of its Next UI with synthetic GET results.
Document titles show the status read from two disposable project ledgers.
DesktopHeader.js is real. A test bridge maps its WebView2 messages to Chromium
history. The application has no separate recent-banks list. The two final
visits start at the actual history page of this disposable browser profile.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.parse import parse_qs, unquote, urlsplit

from playwright.sync_api import expect, sync_playwright
from memory_guard import Claim, Ledger, Scope

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'web-ui'
sys.path[:0] = [str(WEB / 'qa'), str(WEB)]
import check
import folders
import site_redesign
from folders_test import agent_banks, bank_page


# Next uses its hostname for locale rewrites. Bind only to an ephemeral IPv4
# loopback socket, with no outgoing connections, even from server components.
PREVIEW = """
const net = require('node:net');
const listen = net.Server.prototype.listen;
net.Server.prototype.listen = function(port, host, ...args) {
    if (host !== 'localhost') throw Error('Unexpected host');
    this.once('listening', () => require('node:fs').writeFileSync('qa-port', String(this.address().port)));
    return listen.call(this, 0, '127.0.0.1', ...args);
};
net.Socket.prototype.connect = function() { throw Error('Outbound connection blocked'); };
require('./server.js');
"""

# Observe both the rendered bank ID and the document list, including intermediate
# states. A final-state-only assertion misses the old picker setting the ID early.
MONITOR = """
(() => {
  let receive;
  const update = () => receive?.({data: {type:'hs-desktop-history',
      back: navigation.canGoBack, forward: navigation.canGoForward}});
  window.chrome.webview = {
    addEventListener(type, handler) { if(type === 'message') receive = handler; },
    postMessage(message) {
      if (message === 'hs-desktop:header-ready') update();
      if (message === 'hs-desktop:back') history.back();
      if (message === 'hs-desktop:forward') history.forward();
    }
  };
  navigation.addEventListener('currententrychange', update);
  const markers = __MARKERS__;
  const stats = window.qaStats = {frames:0, mutations:0, pendingHistory:0, mismatches:[], seen:[]};
  function inspect(kind) {
    stats[kind]++;
    const active = document.querySelector('button[role=combobox] span[title]')?.title;
    const text = document.querySelector('main')?.innerText || '';
    const path = decodeURIComponent(location.pathname.slice('/banks/'.length));
    for (const [bank, marker] of Object.entries(markers)) {
      if (!text.includes(marker)) continue;
      // History changes location before the router commits its DOM updates. Keep
      // those events separate. No rendered frame may retain the old contents.
      if (kind === 'mutations' && path !== bank) stats.pendingHistory++;
      if (active !== bank || (kind === 'frames' && path !== bank)) {
        if (stats.mismatches.length < 10) stats.mismatches.push({kind, path, active, bank});
      } else if (kind === 'frames' && stats.seen.at(-1) !== bank) stats.seen.push(bank);
    }
  }
  new MutationObserver(() => inspect('mutations')).observe(document, {subtree:true, childList:true,
    characterData:true, attributes:true, attributeFilter:['title']});
  requestAnimationFrame(function scan() { inspect('frames'); requestAnimationFrame(scan); });
})();
"""


def copy_ui(target, *, digests=None):
    package = Path(os.environ['HS_WEB_ROOT']) / 'node_modules/@vectorize-io/hindsight-control-plane'
    if json.loads((package / 'package.json').read_bytes())['version'] != '1.4.1':
        raise ValueError('Expected the Hindsight 1.4.1 control plane')
    src = package / 'standalone'
    # Allowlist runtime files. Do not copy route caches, .env or local APIs.
    for name in ('package.json', 'server.js'):
        shutil.copyfile(src / name, target / name)
    for name in ('node_modules', 'public', '.next/static/chunks', '.next/static/media',
                 '.next/server/app/[locale]', '.next/server/app/zh-CN', '.next/server/chunks',
                 '.next/server/pages', '.next/server/edge'):
        shutil.copytree(src / name, target / name)
    for folder in ('.next', '.next/server'):
        for file in (src / folder).iterdir():
            if file.is_file() and (file.name == 'BUILD_ID' or file.suffix in {'.js', '.json'}):
                shutil.copyfile(file, target / folder / file.name)
    for file in (src / '.next/server/app').glob('_*'):
        copy = shutil.copytree if file.is_dir() else shutil.copyfile
        copy(file, target / '.next/server/app' / file.name)

    # Exercise the initial install and the idempotent localized upgrade. Locate
    # the active chunk from static HTML, without loading local build settings.
    chunks = target / '.next/static/chunks'
    stock_source = (chunks / site_redesign.SHELL).read_bytes()
    stock = folders.picker(stock_source.decode('utf8'))
    dashboard = (target / '.next/server/app/zh-CN/dashboard.html').read_bytes()
    html = dashboard.decode('utf8')
    names = set(re.findall(r'/_next/static/chunks/([\w-]+\.js)', html))
    shell, = [chunks / name for name in names if b'hsPickerGroups(tx,' in (chunks / name).read_bytes()]
    original = shell.read_bytes()
    upgraded = site_redesign.render_shell(original)
    if upgraded != site_redesign.render_shell(upgraded):
        raise RuntimeError('Unstable shell upgrade')
    for source in (stock, upgraded.decode()):
        if 'R(e),J(!1);let t=l.get("view")' in source or 'J(!1);let t=l.get("view")' not in source:
            raise RuntimeError('Unsupported bank selection flow')
    shell.write_bytes(upgraded)
    if digests is not None:
        digests.update(stockShell=sha256(stock_source).hexdigest(), dashboard=sha256(dashboard).hexdigest(),
                       localizedShell=sha256(original).hexdigest(), upgradedShell=sha256(upgraded).hexdigest())
    return shell.name


class RecentUI(unittest.TestCase):
    def preview(self, root):
        env = {k: v for k, v in os.environ.items() if k.upper() in ('PATH', 'WINDIR', 'SYSTEMROOT', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
        env.update(HOSTNAME='localhost', NEXT_TELEMETRY_DISABLED='1', HINDSIGHT_CP_DATAPLANE_API_URL='http://127.0.0.1:1')
        env.update(dict.fromkeys(('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP'), str(root)))
        server = subprocess.Popen(['node', '-e', PREVIEW], cwd=root, env=env, stdout=subprocess.DEVNULL)

        def close():
            if server.poll() is None:
                server.terminate()
            server.wait(timeout=8)
        self.addCleanup(close)
        port = root / 'qa-port'
        deadline = time.monotonic() + 15
        while server.poll() is None and time.monotonic() < deadline:
            if port.is_file() and port.stat().st_size:
                return 'http://localhost:' + str(int(port.read_text()))
            time.sleep(.04)
        self.fail('Could not start isolated Next preview')

    def test_M063_same_name_picker_and_history(self):
        root = Path(self.enterContext(TemporaryDirectory(prefix='guard-recent-')))
        digests = {}
        shell = copy_ui(root, digests=digests)
        shell_url = '/_next/static/chunks/' + shell
        base = self.preview(root)
        pw = self.enterContext(sync_playwright())
        # A new_context() session is incognito and cannot populate History.
        # Only this test owns the profile. Do not open an existing browser.
        profile = self.enterContext(TemporaryDirectory(prefix='guard-history-'))
        ctx = pw.chromium.launch_persistent_context(
            profile, channel='chrome', headless=True, locale='zh-CN', viewport=dict(width=1440, height=900),
            color_scheme='light', service_workers='block', device_scale_factor=1,
            args=['--disable-background-networking', '--disable-component-update', '--no-first-run',
                  '--disable-sync', '--host-resolver-rules=MAP * ~NOTFOUND'])
        self.addCleanup(ctx.close)
        ctx.set_offline(True)
        ctx.route_web_socket('**/*', lambda sock: sock.close())
        errors, missing = [], set()
        page = ctx.pages[0]
        page.set_default_timeout(5000)
        page.on('pageerror', lambda e: errors.append(str(e)[:200]))
        banks = agent_banks()['banks'][:2]
        banks[1]['bank_id'] = 'codex-atlas-45aa55bb65cc75dd85ee'
        a, b = [bank['bank_id'] for bank in banks]
        markers = {a: '评估完成-SPRUCE-145', b: '等待复测-JASPER-728'}
        home = root / 'guard-ledgers'
        claim = Claim('星图', '项目状态')
        for bank, status in markers.items():
            ledger = Ledger(home, Scope('codex', bank), create=True)
            ledger.record(claim, value=status, event_id='assessment', kind='world', source='status-' + bank)
        reads, assets = [], set()

        def route(r):
            request = r.request
            url = urlsplit(request.url)
            path = unquote(url.path)
            if not request.url.startswith(base + '/') or request.method != 'GET':
                errors.append('Unexpected external or write request')
                return r.abort()
            if path == '/api/banks':
                return r.fulfill(json=bank_page(banks, url.query))
            if path == '/api/documents':
                bank, = parse_qs(url.query)['bank_id']
                state = Ledger(home, Scope('codex', bank)).resolve(claim)
                if state.get('status') != 'verified' or state.get('evidence') != ['status-' + bank]:
                    errors.append('Expected a verified status in the requested project')
                    return r.abort()
                reads.append(bank)
                data = check.sample(path, url.query)
                for n, row in enumerate(data['documents']):
                    title = state['value'] + '-' + str(n)
                    row.update(id=title, filename=title + '.md', document_id=title)
                return r.fulfill(json=data)
            if path.startswith('/api/'):
                value = check.sample(path, url.query)
                if value is None:
                    missing.add(path)
                    value = {}
                return r.fulfill(json=value)
            if (path.startswith(('/_next/static/', '/img/')) or path in ('/favicon.png', '/favicon.ico',
                    '/manifest.json', '/logo.png', '/icon-512.png', '/banks/' + a, '/banks/' + b)):
                assets.add(path)
                response = r.fetch(max_redirects=0, timeout=12000)
                if not response.ok:
                    errors.append((path, response.status))
                if path == shell_url:
                    # Compare the actual response with the patched file, including
                    # later navigations. A URL by itself cannot prove its content.
                    digest = sha256(response.body()).hexdigest()
                    if digest != digests['upgradedShell']:
                        errors.append('Loaded shell differs from upgraded copy')
                    digests['servedShell'] = digest
                return r.fulfill(response=response)
            errors.append(path)
            return r.abort()

        ctx.route('**/*', route)
        header = (ROOT / 'manager/DesktopHeader.js').read_bytes()
        digests['desktopHeader'] = sha256(header).hexdigest()
        init = ('if (location.origin === ' + json.dumps(base) + ') {\n' +
                'localStorage.setItem("theme","light");\n' +
                MONITOR.replace('__MARKERS__', json.dumps(markers)) +
                header.decode('utf8').replace('__HS_DESKTOP_ORIGIN__', json.dumps(base)) + '\n}')
        # This digest also covers the test shim and the run-specific loopback port.
        digests['injectedScript'] = sha256(init.encode('utf8')).hexdigest()
        page.add_init_script(init)
        sequence = [a, b, a, b, a]
        page.goto(base + '/banks/' + a + '?view=documents', timeout=18000)
        for index, bank in enumerate(sequence):
            if index in (1, 2):
                page.get_by_role('combobox').first.click()
                options = page.locator('[data-hs-agent="codex"] [cmdk-item]')
                expect(options).to_have_count(2)
                expect(options).to_contain_text(['星图', '星图'])
                page.locator(f'[cmdk-item][data-value="{bank}"]').click()
            elif index > 2:
                page.locator('#hs-desktop-' + ('back' if index == 3 else 'forward')).click()
            expect(page).to_have_url(base + '/banks/' + bank + '?view=documents')
            expect(page.locator('main tbody')).to_contain_text(markers[bank])
            page.wait_for_function('bank => window.qaStats.seen.at(-1) === bank', arg=bank)
        stats = page.evaluate('window.qaStats')
        self.assertIn(shell_url, assets)
        self.assertEqual(digests['servedShell'], digests['upgradedShell'])
        self.assertEqual(stats['seen'], sequence)
        self.assertEqual(reads, sequence)
        self.assertFalse(errors or missing, (errors, missing))
        self.assertFalse(stats['mismatches'], stats)
        self.assertGreater(stats['mutations'], 0)
        self.assertGreaterEqual(stats['frames'], len(sequence))
        # Chrome can collapse two equal titles on one host. Use its history
        # search to disambiguate each prior URL. No link is constructed in DOM.
        visits = []
        for bank in (b, a):
            url = base + '/banks/' + bank + '?view=documents'
            page.goto('chrome://history/?q=' + bank)
            link = page.locator(f'history-item a[href="{url}"]')
            expect(link).to_have_count(1)
            expect(link).to_be_visible()
            before = len(reads)
            link.click()
            expect(page).to_have_url(url)
            expect(page.locator('main tbody')).to_contain_text(markers[bank])
            page.wait_for_function('bank => window.qaStats.seen.at(-1) === bank', arg=bank)
            visit = page.evaluate('window.qaStats')
            self.assertEqual(visit['seen'], [bank])
            self.assertEqual(reads[before:], [bank])
            self.assertFalse(visit['mismatches'], visit)
            self.assertGreater(visit['mutations'], 0)
            visits.append(dict(entry='chrome://history/', bank=bank, reads=reads[before:], **visit))
        self.assertFalse(errors or missing, (errors, missing))
        self.evidence.append(dict(case='M063', sameName='星图', banks=[a, b],
            actions=['open', 'picker', 'picker', 'back', 'forward'], reads=reads[:len(sequence)], **stats,
            client='Chrome + temporary Next 1.4.1', api='synthetic', desktop='DesktopHeader.js + history shim',
            recentMenu=False, statusByBank=markers, browserHistory=visits, sha256=digests))

    evidence = []


if __name__ == '__main__':
    result = unittest.main(verbosity=2, exit=False).result
    if not result.wasSuccessful():
        raise SystemExit(1)
    for evidence in RecentUI.evidence:
        print('# guard-evidence ' + json.dumps(evidence, ensure_ascii=False))
