"""Exercise the real installation CLI with a disposable profile and local HTTP fixture."""

from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import yaml


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = 'hindsight-dsh-preferences'
BANK = 'personal-preferences-dsh'
PREFIX = '/v1/default/banks/' + BANK
ORIGINAL = (b'# preserve this comment\r\n- insert:\r\n    - id: existing-extension\r\n'
            b'      name: "unrelated-extension"\r\n      config: {mode: "preserve"}\r\n')


class ConfigurationServer(BaseHTTPRequestHandler):
    """Only the DSH preference bank configuration exists in this test service."""

    def log_message(self, *args):
        pass

    def respond(self, status, **data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def handle_api(self):
        size = int(self.headers.get('Content-Length', 0))
        data = json.loads(self.rfile.read(size)) if size else {}
        service = self.server
        service.calls.append((self.command, self.path))
        if self.command == 'PUT' and self.path == PREFIX and not service.config:
            service.config.update(data)
            return self.respond(200, bank_id=BANK, name=data['name'])
        if self.path == PREFIX + '/config' and self.command in ('GET', 'PATCH'):
            if not service.config:
                return self.respond(404, detail=f"Bank '{BANK}' not found")
            if self.command == 'PATCH':
                service.config.update(data['updates'])
            return self.respond(200, bank_id=BANK, config=service.config, overrides=service.config)
        service.unexpected.append((self.command, self.path))
        return self.respond(403, detail='Outside fixture scope')

    do_GET = do_PATCH = do_PUT = do_POST = do_DELETE = handle_api


# The fresh Python process runs the real parser and __main__ branch. Prevent
# even a regression in port selection from reaching a different local service.
RUN_CLI = r"""
import runpy, sys
from pathlib import Path

home, port, script = sys.argv[1:4]
if Path.home().resolve() != Path(home) or int(port) == 8888:
    raise SystemExit('Test isolation failed')

def guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        address = args[1] if event == 'socket.connect' else args[:2]
        if address != ('127.0.0.1', int(port)):
            print('Unexpected network destination', file=sys.stderr)
            raise PermissionError('Only the test fixture is allowed')

sys.addaudithook(guard)
sys.argv = [script, *sys.argv[4:]]
runpy.run_path(script, run_name='__main__')
"""


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='dsh-installer-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / '临时用户 #1'
        self.profile = self.home / '.dsh' / 'profiles' / 'desktop'
        self.profile.mkdir(parents=True)
        self.package = self.profile / 'package.json'
        self.package.write_bytes(b'{"name":"desktop", "private": true, "dependencies":{}}\n')
        self.patch = self.profile / 'cordis.patch.yml'
        self.patch.write_bytes(ORIGINAL)
        self.releases = self.home / '.hindsight' / 'dsh-preferences' / 'releases'
        self.db = self.home / '.hindsight' / 'personal-prefs' / 'dsh' / 'preferences.sqlite3'
        self.env = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR', 'SystemDrive') if key in os.environ}
        for key in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'XDG_CONFIG_HOME',
                    'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'TEMP', 'TMP', 'TMPDIR'):
            self.env[key] = str(self.home)
        self.env['PATH'] = str(Path(sys.executable).parent)

        self.api = HTTPServer(('127.0.0.1', 0), ConfigurationServer)
        self.addCleanup(self.api.server_close)
        self.port = self.api.server_port
        self.assertNotEqual(self.port, 8888)
        self.api.calls, self.api.unexpected, self.api.config = [], [], {}
        worker = Thread(target=self.api.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.api.shutdown)
        self.addCleanup(self.assertEqual, self.api.unexpected, [])

    def cli(self, command, *args, ok=True):
        result = subprocess.run(
            [sys.executable, '-I', '-B', '-X', 'utf8', '-c', RUN_CLI, str(self.home), str(self.port),
             str(ROOT / 'setup_dsh.py'), command, *args],
            cwd=self.root, env=self.env, capture_output=True, text=True, encoding='utf8', timeout=30,
        )
        output = result.stdout + result.stderr
        for forbidden in ('Unexpected network destination', 'Test isolation failed', 'Traceback', 'private-fixture'):
            self.assertNotIn(forbidden, output)
        self.assertEqual(result.returncode == 0, ok, output)
        return output

    def install(self, *, ok=True):
        return self.cli('install', '--api-port', str(self.port), '--no-shortcut', ok=ok)

    def registered(self):
        data = self.patch.read_bytes()
        self.assertTrue(data.startswith(ORIGINAL))
        self.assertEqual(data.count(PLUGIN.encode()), 1)
        before, new = yaml.safe_load(data)
        self.assertEqual(before, yaml.safe_load(ORIGINAL)[0])
        entry, = new['insert']
        self.assertEqual(entry['id'], PLUGIN)
        plugin = Path(entry['name'])
        self.assertEqual(plugin.parent.parent, self.releases)
        self.assertEqual(plugin.name, 'plugin.mjs')
        self.assertEqual(plugin.read_bytes(), (ROOT / 'plugin.mjs').read_bytes())
        config = json.loads((plugin.parent / 'runtime.json').read_bytes())
        self.assertEqual(config['apiPort'], self.port)
        self.assertEqual(Path(config['python']).resolve(), Path(sys.executable).resolve())
        script = plugin.parent / 'dsh_prefs' / 'hook.py'
        self.assertEqual(Path(config['script']), script)
        self.assertTrue(script.is_file())
        self.assertTrue((script.parent / 'manager.py').is_file())
        self.assertFalse(list(self.home.rglob('*.lnk')))
        self.assertFalse((self.profile / 'package.json.lock').exists())
        return plugin

    def test_install_reinstall_check_uninstall(self):
        package = self.package.read_bytes()
        self.cli('check', ok=False)
        self.install()
        plugin = self.registered()
        installed = self.patch.read_bytes()
        self.assertEqual(self.api.config['name'], 'DSH 个人偏好')
        self.assertEqual(self.api.config['mcp_enabled_tools'], [])
        self.assertIs(self.api.config['enable_auto_consolidation'], False)
        self.assertEqual(self.api.calls.count(('PUT', PREFIX)), 1)
        self.assertFalse((plugin.parent / 'status.json').exists())
        output = self.cli('check')  # No DSH process, so no loaded marker exists.
        self.assertIn(str(self.port), output)
        self.assertIn(BANK, output)
        self.install()
        self.assertEqual(self.registered(), plugin)
        self.assertEqual(self.patch.read_bytes(), installed)
        self.assertEqual(self.api.calls.count(('PUT', PREFIX)), 1)
        # Uninstall only removes the extension registration. Existing settings
        # and both local preferences and the remote preference bank survive.
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript("""
                CREATE TABLE settings (id INTEGER PRIMARY KEY, enabled INTEGER);
                INSERT INTO settings VALUES (1, 0);
                CREATE TABLE items (status TEXT, text TEXT);
                INSERT INTO items VALUES ('active', 'private-fixture'), ('candidate', 'private-fixture');
                CREATE TABLE outbox (id TEXT);
                INSERT INTO outbox VALUES ('pending');
            """)
        original_db = self.db.read_bytes()
        self.cli('check')
        self.assertEqual(self.db.read_bytes(), original_db)
        config = self.api.config.copy()
        calls = len(self.api.calls)
        self.cli('uninstall')
        self.cli('uninstall')
        self.assertEqual(self.patch.read_bytes(), ORIGINAL)
        self.assertEqual(self.package.read_bytes(), package)
        self.assertEqual(self.db.read_bytes(), original_db)
        self.assertTrue(plugin.is_file())
        self.assertEqual(self.api.config, config)
        self.assertEqual(self.api.calls[calls:], [])
        self.cli('check', ok=False)
        self.assertFalse(list(self.home.rglob('*.lnk')))

    def test_dashboard_and_shutdown_work_even_when_offline(self):
        self.install()
        web = self.home / 'web'
        files = web / 'node_modules/@vectorize-io/hindsight-control-plane/standalone/.next/static/dsh-preferences'
        files.parent.mkdir(parents=True)
        self.api.calls.clear()
        self.cli('dashboard', '--web-root', str(web), ok=False)
        self.assertFalse(files.exists())
        (web / 'build.json').write_text('{"version":"1.4.1","zh_ui":{"locale":"zh-CN"}}', encoding='utf8')
        self.cli('dashboard', '--web-root', str(web))
        self.assertTrue(json.loads((files / 'status.json').read_bytes())['enabled'])
        self.assertEqual(json.loads((files / 'bridge.json').read_bytes()), {})
        self.assertFalse(self.db.exists())
        self.cli('dashboard', '--disconnect')
        self.assertTrue(json.loads((files / 'status.json').read_bytes())['unavailable'])
        self.cli('dashboard', '--web-root', str(web))
        self.cli('uninstall')
        self.assertTrue(json.loads((files / 'status.json').read_bytes())['unavailable'])
        self.assertFalse((self.db.parent / 'dashboard.json').is_file())
        self.assertEqual(self.api.calls, [])

    def test_invalid_profile_patch_keeps_existing_settings(self):
        raw = b'- insert: [private-fixture\n'
        self.patch.write_bytes(raw)
        self.install(ok=False)
        self.assertEqual(self.patch.read_bytes(), raw)
        self.assertFalse((self.profile / 'package.json.lock').exists())
        self.assertEqual(self.api.calls, [])

    def test_config_file_dry_run_and_custom_home(self):
        alternate = self.home / 'custom profile'
        profile = alternate / 'profiles' / 'desktop'
        profile.mkdir(parents=True)
        (profile / 'package.json').write_bytes(self.package.read_bytes())
        path = profile / 'cordis.patch.yml'
        path.write_bytes(ORIGINAL)
        config = self.root / 'settings.json'
        config.write_text(json.dumps(dict(dshHome=str(alternate), apiPort=self.port, shortcut=False)),
                          encoding='utf8')
        self.cli('install', '--config', str(config), '--dry-run')
        self.assertEqual(self.api.calls, [('GET', PREFIX + '/config')])
        self.assertEqual(self.api.config, {})
        self.assertFalse(self.releases.exists())
        self.assertEqual(path.read_bytes(), ORIGINAL)
        self.cli('install', '--config', str(config))
        self.assertEqual(path.read_bytes().count(PLUGIN.encode()), 1)
        self.assertFalse(list(self.home.rglob('*.lnk')))
        self.cli('check', '--dsh-home', str(alternate))
        self.cli('uninstall', '--config', str(config))
        self.assertEqual(path.read_bytes(), ORIGINAL)
        self.assertEqual(self.patch.read_bytes(), ORIGINAL)

    def test_invalid_configuration_leaves_existing_installation_intact(self):
        self.install()
        plugin = self.registered()
        before = self.patch.read_bytes()
        runtime = (plugin.parent / 'runtime.json').read_bytes()
        self.api.calls.clear()
        config = self.root / 'invalid.json'
        for value in ('{private-fixture', '[]', '{"unknown":"private-fixture"}', '{"apiPort":true}',
                      '{"shortcut":"false"}', '{"apiPort":-1}', '{"dshHome":false}', '{"modelDir":0}',
                      '{"dshHome":"  "}', '{"modelDir":[]}', '{"apiPort":8888,"apiPort":8889}'):
            with self.subTest(value=value):
                config.write_text(value, encoding='utf8')
                self.cli('install', '--config', str(config), '--no-shortcut', ok=False)
                self.assertEqual(self.api.calls, [])
                self.assertEqual(self.patch.read_bytes(), before)
                self.assertEqual((plugin.parent / 'runtime.json').read_bytes(), runtime)
        self.cli('check')

    def test_shortcut_failure_restores_the_exact_prior_registration(self):
        import setup_dsh as cli
        if os.name != 'nt' or not Path(sys.executable).with_name('pythonw.exe').exists():
            self.skipTest('Windows and pythonw required')
        self.enterContext(patch.object(cli, 'RELEASES', self.releases))
        self.enterContext(patch.object(cli, 'check_project_config'))
        self.enterContext(patch.object(cli.bank, 'api_port'))
        self.enterContext(patch.object(cli.bank, 'ensure', return_value=True))
        self.enterContext(patch.object(cli.windows_shortcut, 'install',
                                     side_effect=cli.windows_shortcut.ShortcutError('test failure')))
        for prior in (False, True):
            if prior:
                self.install()
                self.registered()
            before = self.patch.read_bytes()
            options = cli.Options(self.profile.parents[1], 18182, None, True)
            with self.assertRaises(cli.windows_shortcut.ShortcutError):
                cli.install(options)
            self.assertEqual(self.patch.read_bytes(), before)
            self.assertFalse((self.profile / 'package.json.lock').exists())

    def test_damaged_config_and_unreadable_marker_do_not_guess_port_or_status(self):
        self.install()
        folder = self.registered().parent
        marker = folder / 'status.json'
        marker.write_bytes(b'not-json')
        self.assertIn('加载记录无效', self.cli('check'))
        marker.write_bytes(b'{"version":1,"pid":12,"loadedAt":1000000}')
        self.assertIn('进程号 12', self.cli('check'))
        self.api.calls.clear()
        config = folder / 'runtime.json'
        config.unlink()
        self.assertIn('运行配置', self.cli('check', ok=False))
        config.write_bytes(b'{"apiPort":8888}')
        self.cli('history', '--apply', ok=False)
        self.assertEqual(self.api.calls, [])
        self.assertFalse(self.db.exists())

    def test_locally_modified_release_is_preserved_and_not_accepted(self):
        self.install()
        plugin = self.registered()
        before = self.patch.read_bytes()
        plugin.write_bytes(b'// private-fixture')
        self.api.calls.clear()
        self.cli('check', ok=False)
        self.install(ok=False)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(plugin.read_bytes(), b'// private-fixture')
        self.assertEqual(self.patch.read_bytes(), before)

    def test_project_mapping_conflict_stops_before_bank_creation(self):
        config = self.home / '.hindsight' / 'coding-agent.json'
        config.parent.mkdir()
        data = json.dumps({'harnesses': {'dsh': {'bankId': BANK}}}).encode()
        config.write_bytes(data)
        self.install(ok=False)
        self.assertEqual(self.api.calls, [])
        self.assertEqual(config.read_bytes(), data)
        self.assertEqual(self.patch.read_bytes(), ORIGINAL)
        self.assertFalse(self.releases.exists())

    def test_foreign_bank_is_not_claimed(self):
        self.api.config.update(retain_mission='private-fixture')
        self.install(ok=False)
        self.assertIn(('GET', PREFIX + '/config'), self.api.calls)
        self.assertTrue(all(verb == 'GET' for verb, _ in self.api.calls))
        self.assertEqual(self.api.config, {'retain_mission': 'private-fixture'})
        self.assertEqual(self.patch.read_bytes(), ORIGINAL)

    def test_invalid_api_port_fails_before_install(self):
        for port in ('0', '65536', 'invalid'):
            with self.subTest(port=port):
                self.cli('install', '--api-port', port, '--no-shortcut', ok=False)
                self.assertEqual(self.api.calls, [])
                self.assertEqual(self.patch.read_bytes(), ORIGINAL)
                self.assertFalse(self.releases.exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
