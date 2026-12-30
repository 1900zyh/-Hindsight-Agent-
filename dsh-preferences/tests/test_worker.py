"""Offline control-plane worker checks with disposable registrations and SQLite files."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
from io import BytesIO, StringIO
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
MODULES = tuple(p.stem for p in (ROOT/'dsh_prefs').glob('*.py') if p.stem!='__init__')
FIELDS = {'id', 'version', 'status', 'scope', 'text', 'reason', 'manual', 'localOnly', 'score', 'projects', 'sync'}
LOCAL = r'日志统一保存在 Q:\synthetic\logs'


def save(text, *, scope='通用', local=False, edit=None):
    data = dict(action='save', text=text, scope=scope, localOnly=local)
    if edit is not None:
        data.update(id=edit['id'], version=edit['version'])
    return data


def remove(item):
    return dict(action='remove', id=item['id'], version=item['version'])


class WorkerTests(unittest.TestCase):
    def test_dsh_extract_uses_only_its_registered_backend(self):
        import importlib
        package=self.prefs.__package__
        learning=importlib.import_module(package+'.learning')
        facts=importlib.import_module(package+'.facts')
        manual=importlib.import_module(package+'.manual')
        learning.configure(True)
        facts.activate()
        with patch.object(manual,'request',return_value={}) as request:
            response=self.ok({'action':'extract'})
        request.assert_called_once_with()
        self.assertEqual(response['owner'],'dsh')
        self.assertEqual(response['summary']['extraction']['state'],'idle')

    def test_explicit_full_mode_is_forwarded_and_conflicting_mode_is_rejected(self):
        import importlib
        package=self.prefs.__package__
        learning=importlib.import_module(package+'.learning')
        facts=importlib.import_module(package+'.facts')
        manual=importlib.import_module(package+'.manual')
        learning.configure(True)
        facts.activate()
        with patch.object(manual,'request',return_value={}) as request:
            self.ok({'action':'extract','mode':'full'})
        request.assert_called_once_with(mode='full')
        with patch.object(manual,'request',side_effect=ValueError('extraction_busy')):
            self.rejects({'action':'extract','mode':'incremental'},'extraction_busy')
        self.rejects({'action':'extract','mode':'all'},'invalid')

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='preferences '))).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(sys.modules))
        self.enterContext(patch.object(sys, 'dont_write_bytecode', True))
        for name in tuple(sys.modules):
            if name == '_profile' or name.startswith('_profile.'):
                del sys.modules[name]
        network = self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))
        self.addCleanup(network.assert_not_called)
        self.private = self.home / '.hindsight'
        self.db = self.database('dsh')
        self.allowed = self.db
        connect = sqlite3.connect

        def isolated(database, *args, **kwargs):
            choices = [str(self.allowed)] + [self.allowed.as_uri() + '?mode=' + mode for mode in ('ro', 'rw')]
            self.assertIn(str(database), choices)
            return connect(database, *args, **kwargs)

        self.enterContext(patch.object(sqlite3, 'connect', isolated))
        server = self.home / '模拟管理页'
        server.mkdir()
        shutil.copyfile(ROOT / 'registration.py', server / 'registration.py')
        path = server / 'worker.py'
        shutil.copyfile(ROOT / 'dashboard' / 'worker.py', path)
        spec = importlib.util.spec_from_file_location('fixture_worker', path)
        self.worker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.worker)
        self.profile = self.home / 'desktop'
        self.profile.mkdir()
        self.release = self.private / 'dsh-preferences' / 'releases' / ('a' * 20)
        self.module = self.release / 'dsh_prefs'
        self.module.mkdir(parents=True)
        for name in MODULES:
            shutil.copyfile(ROOT / 'dsh_prefs' / (name + '.py'), self.module / (name + '.py'))
        self.entry = self.release / 'plugin.mjs'
        self.entry.touch()
        self.runtime = dict(python=sys.executable, script=str(self.module / 'hook.py'), apiPort=12345)
        (self.release / 'runtime.json').write_text(json.dumps(self.runtime), encoding='utf8')
        self.register(self.entry)
        self.upsert = Mock(return_value=True)
        self.drop = Mock(return_value=True)
        self.prefs, self.activity = self.worker.backend('dsh', self.profile)
        self.assertEqual(self.prefs.DB, self.db)
        self.enterContext(patch.object(self.prefs.syncer.bank, 'upsert', self.upsert))
        self.enterContext(patch.object(self.prefs.syncer.bank, 'remove', self.drop))

    def database(self, owner):
        return self.private / 'personal-prefs' / owner / 'preferences.sqlite3'

    def register(self, plugin):
        entries = [{'insert': [{'id': 'hindsight-dsh-preferences', 'name': str(plugin)}]}] if plugin else []
        (self.profile / 'cordis.patch.yml').write_text(json.dumps(entries), encoding='utf8')

    def call(self, data, *, owner='dsh', location=None, fresh=False):
        raw = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode('utf8')
        argv = ['worker.py', owner, str(location or self.profile)]
        stdout, stderr = StringIO(), StringIO()
        # Each real request has a fresh interpreter. Explicitly clear module
        # caches here when testing profile loading and identity checks.
        with patch.dict(sys.modules), patch.object(sys, 'argv', argv), \
                patch.object(sys, 'stdin', SimpleNamespace(buffer=BytesIO(raw))), \
                redirect_stdout(stdout), redirect_stderr(stderr):
            if fresh:
                for key in tuple(sys.modules):
                    if key == '_profile' or key.startswith('_profile.'):
                        del sys.modules[key]
                response = self.worker.response()
            else:
                self.assertEqual((owner, location), ('dsh', None))
                with patch.object(self.worker, 'backend', return_value=(self.prefs, self.activity)):
                    response = self.worker.response()
        self.assertEqual((stdout.getvalue(), stderr.getvalue()), ('', ''))
        self.assertNotIn(str(self.home), repr(response))
        self.assertNotIn('private-fixture', repr(response))
        return response

    def ok(self, data, **options):
        result = self.call(data, **options)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['owner'], options.get('owner', 'dsh'))
        expected = {'ok', 'owner', 'summary'}
        if data['action'] != 'summary':
            expected.add('items')
            for row in result['items']:
                self.assertEqual(set(row), FIELDS)
        self.assertEqual(set(result), expected)
        return result

    def rejects(self, data, code, **options):
        self.assertEqual(self.call(data, **options), {'ok': False, 'error': code})

    def test_empty_summary_and_list_do_not_initialize_the_store(self):
        self.assertEqual(self.worker.registered_module(self.profile), self.module)
        self.assertEqual(self.ok({'action': 'list'}, fresh=True)['items'], [])
        counts = self.ok({'action': 'summary'}, fresh=True)['summary']
        self.assertEqual((counts['active'], counts['candidate'], counts['pending']), (0, 0, 0))
        self.assertFalse(self.db.parent.exists())

    def test_summary_hides_text_scope_and_identifiers_but_list_shows_them(self):
        row, = self.ok(save(LOCAL, scope='工作目录', local=True))['items']
        self.assertTrue(row['localOnly'])
        self.assertEqual(self.ok({'action': 'list'}, fresh=True)['items'], [row])
        summary = self.ok({'action': 'summary'}, fresh=True)['summary']
        self.assertEqual((summary['active'], summary['localOnly'], summary['pending']), (1, 1, 0))
        for hidden in ('synthetic', row['id'], row['scope'], row['version'], row['reason']):
            self.assertNotIn(hidden, json.dumps(summary, ensure_ascii=False))
        self.assertEqual(self.ok(remove(row))['items'], [])
        self.assertEqual(self.prefs.pending_count(), 0)
        self.upsert.assert_not_called()
        self.drop.assert_not_called()

    def test_create_edit_remove_reject_duplicates_and_stale_forms(self):
        initial = save('先给出每步的预期结果')
        row, = self.ok(initial)['items']
        self.assertRegex(row['id'], '^[0-9a-f]{32}$')
        self.assertEqual(row['sync'], 'synced')
        self.rejects(initial, 'conflict')
        edit = save('每步先列出预期结果，再解释原理', edit=row)
        with patch.object(self.prefs, '_now', return_value='2031-01-01T00:00:01+00:00'):
            updated, = self.ok(edit)['items']
        self.assertEqual(updated['id'], row['id'])
        self.assertEqual(updated['text'], edit['text'])
        self.assertNotEqual(updated['version'], row['version'])
        self.rejects(edit, 'conflict')
        self.rejects(remove(row), 'conflict')
        self.assertEqual(self.ok({'action': 'list'})['items'], [updated])
        self.assertEqual(self.ok(remove(updated))['items'], [])
        self.rejects(remove(updated), 'conflict')
        self.rejects(save('不恢复已删除的偏好', edit=updated), 'conflict')
        self.assertEqual(self.upsert.call_count, 2)
        self.assertEqual(self.drop.call_count, 1)
        self.assertEqual(self.drop.call_args.args, (row['id'],))

    def test_candidate_requires_versioned_confirmation_and_retains_its_id(self):
        rows = self.prefs.detect.scan('我喜欢简短回答')
        self.assertTrue(self.prefs.stage('session', 'turn', 'b' * 64, rows))
        self.assertFalse(self.prefs.finish('session', 'turn'))
        preview = self.ok({'action': 'list'})
        row, = preview['items']
        self.assertEqual((row['status'], row['manual'], row['projects']), ('candidate', False, 1))
        self.assertEqual(preview['summary']['progress'], [1])
        self.assertNotIn(row['text'], self.prefs.context('解释排序'))
        self.rejects(save(row['text']), 'conflict')
        self.rejects(save('请详细回答'), 'conflict')
        self.upsert.assert_not_called()
        result = self.ok(save(row['text'], edit=row))
        confirmed, = result['items']
        self.assertEqual((confirmed['id'], confirmed['status'], confirmed['manual']), (row['id'], 'active', True))
        self.assertEqual((result['summary']['candidate'], result['summary']['active']), (0, 1))
        self.assertIn(row['text'], self.prefs.context('解释排序'))
        self.upsert.assert_called_once()

    def test_switching_to_local_only_retracts_previous_mirror_by_id_only(self):
        row, = self.ok(save('记录运行摘要'))['items']
        self.upsert.reset_mock()
        self.rejects(save(LOCAL, edit=row), 'local_required')
        result = self.ok(save(LOCAL, local=True, edit=row))
        local, = result['items']
        self.assertEqual((local['id'], local['sync'], local['localOnly']), (row['id'], 'local', True))
        self.assertEqual(self.drop.call_args.args, (row['id'],))
        self.assertNotIn('synthetic', repr(self.drop.call_args))
        self.ok({'action': 'sync'})
        self.ok(remove(local))
        self.drop.assert_called_once()
        self.upsert.assert_not_called()

    def test_pause_hides_preferences_and_discards_an_open_observation(self):
        row, = self.ok(save('先列出结论', local=True))['items']
        self.assertTrue(self.prefs.stage('s', 't', 'a' * 64, self.prefs.detect.scan('以后用中文回答')))
        paused = self.ok({'action': 'toggle', 'enabled': False})
        self.assertFalse(paused['summary']['enabled'])
        self.assertFalse(self.prefs.context('排序'))
        self.assertEqual(paused['items'], [row])
        self.assertTrue(self.ok({'action': 'toggle', 'enabled': True})['summary']['enabled'])
        self.assertFalse(self.prefs.finish('s', 't'))
        self.assertEqual(self.ok({'action': 'list'})['items'], [row])
        self.assertIn(row['text'], self.prefs.context('排序'))

    def test_failed_mirror_preserves_outbox_and_reads_do_not_trigger_retry(self):
        self.upsert.side_effect = OSError('private-fixture')
        result = self.ok(save('先看主要结论'))
        row, = result['items']
        self.assertEqual((row['sync'], result['summary']['pending']), ('pending', 1))
        for action in ('summary', 'list'):
            self.assertEqual(self.ok({'action': action})['summary']['pending'], 1)
        self.upsert.assert_called_once()
        with patch.object(self.prefs.syncer, 'sync', side_effect=RuntimeError('private-fixture')):
            self.rejects({'action': 'sync'}, 'sync_failed')
        self.assertEqual(self.prefs.pending_count(), 1)
        self.upsert.side_effect = None
        retried = self.ok({'action': 'sync'})
        self.assertEqual(retried['summary']['pending'], 0)
        self.assertEqual(retried['items'][0]['sync'], 'synced')
        self.assertEqual(self.upsert.call_count, 2)

    def test_desktop_line_wrap_preserves_dashboard_summary_and_list(self):
        row, = self.ok(save(LOCAL, local=True))['items']
        file = self.profile / 'cordis.patch.yml'
        wrapped = json.dumps(self.entry.as_posix()).replace('plugin.mjs', 'pl\\\n        ugin.mjs')
        raw = ('- insert:\n    - id: hindsight-dsh-preferences\n      name: ' + wrapped + '\n').encode()
        file.write_bytes(raw)
        self.assertEqual(self.ok({'action': 'summary'}, fresh=True)['summary']['active'], 1)
        self.assertEqual(self.ok({'action': 'list'}, fresh=True)['items'], [row])
        self.assertEqual(file.read_bytes(), raw)
        file.write_bytes(raw + raw)
        self.rejects({'action': 'summary'}, 'unavailable', fresh=True)
        self.assertEqual(file.read_bytes(), raw + raw)

    def test_profile_is_rechecked_and_wrong_registration_or_runtime_fails_closed(self):
        for entry in (None, self.home / 'foreign' / 'plugin.mjs', self.release / 'plugin.other'):
            self.register(entry)
            self.rejects({'action': 'list'}, 'unavailable', fresh=True)
        self.register(self.entry)
        for patch_data in ({'python': 'other'}, {'apiPort': True}, {'script': 'foreign.py'}, {'apiPort': 99999}):
            (self.release / 'runtime.json').write_text(json.dumps({**self.runtime, **patch_data}), encoding='utf8')
            self.rejects({'action': 'list'}, 'unavailable', fresh=True)
        self.assertFalse(self.db.exists())

    def test_codex_identity_is_bound_to_both_its_database_and_its_bank(self):
        self.ok(save('仅供本地测试', local=True))
        original = self.db.read_bytes()
        self.rejects({'action': 'list'}, 'unavailable', owner='codex', location=self.module, fresh=True)
        self.rejects({'action': 'list'}, 'unavailable', owner='other', location=self.module, fresh=True)
        # Synthetic Codex profile uses the same tested storage code with only
        # those two identity constants substituted in a temporary copy.
        fixture = self.home / 'codex-fixture'
        shutil.copytree(self.module, fixture)
        self.allowed = self.database('codex')
        with (fixture / 'prefs.py').open('a', encoding='utf8') as stream:
            stream.write("\nDB = DB.parent.parent / 'codex' / DB.name\n")
        args = dict(owner='codex', location=fixture, fresh=True)
        self.rejects({'action': 'summary'}, 'unavailable', **args)
        with (fixture / 'bank.py').open('a', encoding='utf8') as stream:
            stream.write("\nBANK_ID = 'personal-preferences'\n")
        self.assertEqual(self.ok({'action': 'list'}, **args)['items'], [])
        codex, = self.ok(save('另一套偏好', local=True), **args)['items']
        self.assertEqual(self.ok({'action': 'list'}, **args)['items'], [codex])
        self.assertEqual(self.db.read_bytes(), original)
        self.allowed = self.db
        self.assertNotIn('另一套偏好', str(self.ok({'action': 'list'}, fresh=True)))

    def test_invalid_arguments_and_internal_errors_never_echo_input(self):
        for data in (b'{"private-fixture"', b'x' * 8193, [], {'action': 'list', 'owner': 'codex'},
                     {'action': 'toggle', 'enabled': 1}, {'action': 'remove', 'id': 'bad'},
                     save('a\nb'), dict(save('测试'), id='b' * 32), dict(save('测试'), localOnly=0)):
            self.rejects(data, 'invalid')
        self.rejects(save('密码是private-fixture', local=True), 'credentials')
        for exception, expected in ((sqlite3.Error, 'storage'), (OSError, 'unavailable'), (RuntimeError, 'internal')):
            with patch.object(self.activity, 'snapshot', side_effect=exception('private-fixture')):
                self.rejects({'action': 'summary'}, expected)
        self.assertFalse(self.db.exists())


if __name__ == '__main__':
    unittest.main()
