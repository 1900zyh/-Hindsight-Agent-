"""Model settings tests use temporary files and a synthetic loopback server."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import sys
import subprocess
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'manager'))
sys.path.insert(0, str(ROOT / 'web-ui'))
settings_spec = importlib.util.spec_from_file_location('model_store', ROOT/'manager/llm_settings.py')
settings = importlib.util.module_from_spec(settings_spec)
settings_spec.loader.exec_module(settings)
spec = importlib.util.spec_from_file_location('ui_install', ROOT/'web-ui/llm_settings.py')
ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ui)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.key = patch.object(settings, 'credential', return_value='synthetic-key')
        self.key.start()
        self.addCleanup(self.key.stop)

    def save(self, scope='retain', profile='zhipu-flash', bank=None, revision=None):
        return settings.save(dict(target='global', bank=bank, scope=scope, profile=profile,
            revision=revision or settings.load(self.root)['revision']), self.root)

    def test_read_does_not_create_configuration(self):
        d = settings.summary('codex-demo', self.root)
        self.assertEqual(d['selection'], dict(retain='default', mental='default', reflect='default'))
        self.assertFalse(settings.state_path(self.root).exists())

    def test_global_projects_share_model_but_operations_stay_independent(self):
        self.save()
        for bank in ['codex-demo','codex-other','dsh-demo','other-project','future-project']:
            self.assertEqual(settings.selected(bank, 'retain', self.root)['model'], 'glm-4.7-flash')
        for bank, scope in [('personal-preferences','retain'), ('personal-preferences-dsh','retain'), ('codex-demo','mental'), ('codex-demo','reflect'), (None,'preferences'), (None,'retain')]:
            self.assertIsNone(settings.selected(bank, scope, self.root))

    def test_each_scope_independent(self):
        for scope, profile in [('retain','zhipu-flash'), ('mental','silicon-glm5'), ('reflect','silicon-glm9')]:
            self.save(scope, profile)
        self.assertEqual(len(set(settings.selected('codex-demo', scope, self.root)['model'] for scope in settings.SCOPES)), 3)

    def test_preferences_shared_without_touching_banks(self):
        self.save('preferences', 'silicon-glm5', None)
        self.assertEqual(settings.load(self.root)['project_models'], {s:'default' for s in settings.SCOPES})
        self.assertEqual(settings.selected(None, 'preferences', self.root)['model'], 'zai-org/GLM-5.3-Flash')

    def test_restore_defaults(self):
        self.save()
        self.save(profile='default')
        self.assertIsNone(settings.selected('codex-demo', 'retain', self.root))
        self.assertIsNone(settings.selected('dsh-demo', 'retain', self.root))

    def test_single_project_choices_upgrade_to_global_and_keep_catalog(self):
        original=dict(version=1,revision='old',profiles={},banks={'codex-demo':dict(retain='zhipu-flash',mental='silicon-glm5',reflect='silicon-glm9')},preferences='zhipu-flash')
        settings.atomic(settings.state_path(self.root),original)
        before=settings.state_path(self.root).read_bytes()
        upgraded=settings.load(self.root)
        self.assertEqual(upgraded['version'],2)
        self.assertEqual(upgraded['project_models'],original['banks']['codex-demo'])
        self.assertEqual(upgraded['preferences'],original['preferences'])
        self.assertEqual(before,settings.state_path(self.root).read_bytes())
        for bank in ['codex-demo','dsh-project','new-project']:
            self.assertEqual(settings.selected(bank,'reflect',self.root)['model'],'THUDM/GLM-4-9B-0414')

    def test_conflicting_legacy_models_wait_for_explicit_global_selection(self):
        original=dict(version=1,revision='old',profiles={},banks={'codex-a':dict(retain='zhipu-flash'),'dsh-b':dict(retain='silicon-glm9')},preferences='default')
        settings.atomic(settings.state_path(self.root),original)
        self.assertIn('retain',settings.summary(None,self.root)['mixed_scopes'])
        self.assertEqual(settings.selected('codex-a','retain',self.root)['model'],'glm-4.7-flash')
        self.assertEqual(settings.selected('dsh-b','retain',self.root)['model'],'THUDM/GLM-4-9B-0414')
        self.save(profile='default')
        for bank in ['codex-a','dsh-b','future-project']:
            self.assertIsNone(settings.selected(bank,'retain',self.root))
        self.assertEqual(settings.summary(None,self.root)['mixed_scopes'],[])

    def test_stale_project_client_cannot_write_global_settings(self):
        for request in [dict(bank='codex-demo'),dict(target='global',bank='codex-demo'),{}]:
            with self.subTest(request=request),self.assertRaisesRegex(settings.SettingsError,'invalid'):
                settings.save(dict(scope='retain',profile='zhipu-flash',revision='initial',**request),self.root)
        self.assertFalse(settings.state_path(self.root).exists())

    def test_summary_on_home_and_project_always_reports_global_selection(self):
        self.save('mental','silicon-glm5')
        home=settings.summary(None,self.root)
        for bank in ['codex-demo','dsh-demo','new-project']:
            project=settings.summary(bank,self.root)
            self.assertEqual(project['selection'],home['selection'])
            self.assertEqual(project['target'],'global')

    def test_save_all_publishes_four_choices_in_one_revision(self):
        choices=dict(retain='zhipu-flash',mental='silicon-glm5',reflect='silicon-glm9',preferences='zhipu-flash')
        result=settings.save_all(dict(target='global',revision='initial',selection=choices),self.root)
        self.assertEqual(result['selection'],{s:choices[s] for s in settings.SCOPES})
        self.assertEqual(result['preferences'],choices['preferences'])
        self.assertNotEqual(result['revision'],'initial')
        for bank in ['codex-one','dsh-two','other-project','future-project']:
            for scope in settings.SCOPES:
                self.assertEqual(settings.selected(bank,scope,self.root)['id'],choices[scope])

    def test_save_all_rejects_incomplete_or_stale_requests_without_partial_write(self):
        choices=dict(retain='zhipu-flash',mental='silicon-glm5',reflect='silicon-glm9',preferences='zhipu-flash')
        self.save()
        before=settings.state_path(self.root).read_bytes()
        revision=settings.load(self.root)['revision']
        for changes in [dict(revision='old'),dict(selection={'retain':'zhipu-flash'}),dict(selection={**choices,'reflect':'missing'}),dict(target='project'),dict(bank='codex-demo')]:
            request=dict(target='global',revision=revision,selection=choices)
            request.update(changes)
            with self.subTest(changes=changes),self.assertRaises(settings.SettingsError):settings.save_all(request,self.root)
            self.assertEqual(before,settings.state_path(self.root).read_bytes())

    def test_save_all_missing_credential_leaves_previous_settings(self):
        self.save()
        before=settings.state_path(self.root).read_bytes()
        with patch.object(settings,'credential',side_effect=settings.SettingsError('credential')):
            with self.assertRaises(settings.SettingsError):
                settings.save_all(dict(target='global',revision=settings.load(self.root)['revision'],
                    selection=dict(retain='zhipu-flash',mental='silicon-glm5',reflect='silicon-glm9',preferences='zhipu-flash')),self.root)
        self.assertEqual(before,settings.state_path(self.root).read_bytes())

    def test_runtime_installer_persists_upgrade_without_changing_profiles(self):
        spec=importlib.util.spec_from_file_location('runtime_upgrade',ROOT/'web-ui/install_llm_runtime.py')
        runtime=importlib.util.module_from_spec(spec);spec.loader.exec_module(runtime)
        for rel in ['manager/api_host.py','personal_prefs/llm.py']:
            target=self.root/rel;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes((ROOT/rel).read_bytes())
        original=dict(version=1,revision='old',profiles={},banks={'codex-demo':dict(retain='zhipu-flash',mental='silicon-glm5',reflect='silicon-glm9')},preferences='zhipu-flash')
        settings.atomic(settings.state_path(self.root),original)
        changes=runtime.plan(self.root)
        self.assertIn(Path('run/llm-settings.json'),changes)
        for rel,(before,after) in changes.items():(self.root/rel).write_bytes(after)
        upgraded=settings.load(self.root)
        self.assertEqual(upgraded['project_models'],original['banks']['codex-demo'])
        self.assertEqual(upgraded['preferences'],original['preferences'])
        self.assertNotEqual(upgraded['revision'],'old')
        self.assertEqual(runtime.plan(self.root),{})

    def test_revision_prevents_lost_update(self):
        self.save()
        before = settings.state_path(self.root).read_bytes()
        with self.assertRaisesRegex(settings.SettingsError, 'conflict'):
            self.save(scope='mental', revision='initial')
        self.assertEqual(before, settings.state_path(self.root).read_bytes())

    def test_invalid_bank_scope_profile(self):
        for kwargs in [dict(bank='../private'), dict(scope='all'), dict(profile='missing')]:
            with self.subTest(kwargs=kwargs), self.assertRaises(settings.SettingsError):
                self.save(**kwargs)

    def test_missing_credential_does_not_write(self):
        with patch.object(settings,'credential',side_effect=settings.SettingsError('credential')):
            with self.assertRaises(settings.SettingsError): self.save()
        self.assertFalse(settings.state_path(self.root).exists())

    def test_corrupt_state_refuses_instead_of_reset(self):
        settings.state_path(self.root).parent.mkdir()
        settings.state_path(self.root).write_text('{')
        with self.assertRaisesRegex(settings.SettingsError, 'storage'): settings.load(self.root)

    def test_custom_local_model_does_not_activate_itself(self):
        d = settings.add_profile(dict(revision='initial', bank='codex-demo', spec=dict(
            label='本机测试', model='synthetic', base_url='http://127.0.0.1:1234/v1',
            credential='none', api_key='', thinking=False)), self.root)
        self.assertEqual(len(d['profiles']), 4)
        self.assertEqual(d['selection']['retain'], 'default')
        self.assertNotIn('api_key', settings.state_path(self.root).read_text())

    def test_no_credential_reuse_to_other_endpoint(self):
        with self.assertRaisesRegex(settings.SettingsError,'invalid'):
            settings.add_profile(dict(revision='initial', spec=dict(label='x', model='x', base_url='https://example.invalid/v1',
                credential='silicon', api_key='', thinking=False)), self.root)

    def test_unsafe_urls(self):
        for url in ['http://example.invalid/v1','https://user:pass@example.invalid/v1','https://example.invalid/v1?api_key=x',
                    'https://example.invalid/v1#x','file:///c:/x', 'https://example.invalid/\n']:
            with self.subTest(url=url), self.assertRaises(settings.SettingsError):settings.endpoint(url)

    def test_operation_mapping(self):
        expected = dict(retain='retain',reflect='reflect',refresh_mental_model='mental',
            dry_run_refresh_mental_model='mental',mental_model_delta_ops='mental',consolidation=None,recall=None)
        for operation, scope in expected.items():self.assertEqual(settings.operation_scope(operation),scope)

    def test_lock_prevents_parallel_write(self):
        with settings.locked(self.root):
            with self.assertRaisesRegex(settings.SettingsError,'busy'):self.save()

    def test_new_key_stored_only_in_credential_manager(self):
        fake=SimpleNamespace(CRED_TYPE_GENERIC=1,CRED_PERSIST_LOCAL_MACHINE=2,CredWrite=lambda record,flags: captured.append(record))
        captured=[]
        with patch.dict(sys.modules,win32cred=fake),patch.object(settings,'credential',return_value='SYNTHETIC_SECRET'):
            settings.add_profile(dict(revision='initial',spec=dict(label='新模型',model='custom',base_url='https://example.invalid/v1',
                credential='new',api_key='SYNTHETIC_SECRET',thinking=False)),self.root)
        self.assertEqual(len(captured),1)
        self.assertNotIn('SYNTHETIC_SECRET',settings.state_path(self.root).read_text())
        self.assertEqual(captured[0]['CredentialBlob'],'SYNTHETIC_SECRET')

    def test_failed_credential_write_reports_safe_specific_error(self):
        fake=SimpleNamespace(CRED_TYPE_GENERIC=1,CRED_PERSIST_LOCAL_MACHINE=2,
            CredWrite=lambda *args: (_ for _ in ()).throw(TypeError('synthetic-internal-error')))
        with patch.dict(sys.modules,win32cred=fake):
            with self.assertRaisesRegex(settings.SettingsError,'^credential$'):
                settings.add_profile(dict(revision='initial',spec=dict(label='test',model='synthetic',base_url='https://example.invalid/v1',
                    credential='new',api_key='SYNTHETIC_SECRET',thinking=False)),self.root)
        self.assertFalse(settings.state_path(self.root).exists())

    def test_failed_credential_readback_cleans_only_created_test_key(self):
        removed=[]
        fake=SimpleNamespace(CRED_TYPE_GENERIC=1,CRED_PERSIST_LOCAL_MACHINE=2,CredWrite=lambda *args:None,
            CredDelete=lambda *args:removed.append(args[0]))
        with patch.dict(sys.modules,win32cred=fake),patch.object(settings,'credential',return_value='WRONG_SYNTHETIC_VALUE'):
            with self.assertRaisesRegex(settings.SettingsError,'^credential$'):
                settings.store_credential('custom-synthetic-test','SYNTHETIC_SECRET')
        self.assertEqual(removed,['Hindsight/llm-settings/custom-synthetic-test'])


class RoutingTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform=='win32','Requires Windows Credential Manager')
    def test_isolated_worker_saves_new_key_with_dashboard_environment(self):
        import win32cred
        identity='custom-'+uuid.uuid4().hex
        target='Hindsight/llm-settings/'+identity
        secret='synthetic-worker-'+uuid.uuid4().hex
        env={key:value for key,value in os.environ.items() if key in ('SystemRoot','WINDIR','SystemDrive','USERPROFILE','HOME','APPDATA','LOCALAPPDATA','TEMP','TMP')}
        code="import importlib.util,sys;from pathlib import Path;from types import SimpleNamespace;s=importlib.util.spec_from_file_location('store',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);m.uuid.uuid4=lambda:SimpleNamespace(hex=sys.argv[3]);m.main(Path(sys.argv[2]))"
        try:
            with tempfile.TemporaryDirectory() as directory:
                payload=dict(action='add',bank=None,revision='initial',spec=dict(label='合成模型',model='qwen3.8-flash',
                    base_url='https://example.invalid/compatible-mode/v1',credential='new',api_key=secret,thinking=False))
                result=subprocess.run([sys.executable,'-I','-B','-X','utf8','-c',code,str(ROOT/'manager/llm_settings.py'),directory,identity.removeprefix('custom-')],
                    input=json.dumps(payload).encode(),capture_output=True,env=env,timeout=20,check=True)
                data=json.loads(result.stdout)
                self.assertTrue(data.get('ok'),data.get('error'))
                self.assertNotIn(secret.encode(),result.stdout+result.stderr)
                self.assertEqual(settings.credential(dict(id=identity,credential='new')),secret)
        finally:
            try:win32cred.CredDelete(target,win32cred.CRED_TYPE_GENERIC,0)
            except Exception as exc:
                if getattr(exc,'winerror',None)!=1168:raise

    @unittest.skipUnless(sys.platform=='win32','Requires Windows Credential Manager')
    def test_real_windows_add_profile_credential_roundtrip(self):
        import win32cred
        identity='custom-'+uuid.uuid4().hex
        target='Hindsight/llm-settings/'+identity
        synthetic='synthetic-integration-'+uuid.uuid4().hex
        try:
            with tempfile.TemporaryDirectory() as directory,patch.object(settings.uuid,'uuid4',return_value=SimpleNamespace(hex=identity.removeprefix('custom-'))):
                root=Path(directory)
                result=settings.add_profile(dict(bank=None,revision='initial',spec=dict(label='本机凭据测试',model='synthetic-model',
                    base_url='https://example.invalid/v1',credential='new',api_key=synthetic,thinking=False)),root)
                self.assertTrue(result['ok'])
                self.assertTrue(next(p for p in result['profiles'] if p['id']==identity)['ready'])
                self.assertEqual(settings.credential(dict(id=identity,credential='new')),synthetic)
                self.assertNotIn(synthetic,settings.state_path(root).read_text())
                self.assertNotIn(synthetic,json.dumps(result))
                self.assertEqual(result['preferences'],'default')
        finally:
            try:win32cred.CredDelete(target,win32cred.CRED_TYPE_GENERIC,0)
            except Exception as exc:
                if getattr(exc,'winerror',None)!=1168:raise
    def test_vision_slot_bypasses_override_and_resets_context(self):
        class Provider:
            model='original-vision'
            async def call(self):
                self_inner.assertTrue(settings._skip_routing.get())
                return 'vision-result'
            async def call_with_tools(self):
                self_inner.assertTrue(settings._skip_routing.get())
                raise ValueError('synthetic')
        self_inner=self
        async def check():
            provider=settings.OriginalModel(Provider())
            self.assertEqual(provider.model,'original-vision')
            self.assertEqual(await provider.call(),'vision-result')
            self.assertFalse(settings._skip_routing.get())
            with self.assertRaises(ValueError):await provider.call_with_tools()
            self.assertFalse(settings._skip_routing.get())
        asyncio.run(check())

    def test_extension_honors_target_and_default(self):
        class Engine:
            def __init__(self):
                self._llm_request_extension=None
                self._ext_ctx=object()
        entry=SimpleNamespace(MemoryEngine=Engine)
        with patch('hindsight_api.schema_context.get_current_schema',return_value='public'):
            settings.install(entry)
            engine=entry.MemoryEngine()
        ext=engine._llm_request_extension
        from hindsight_api.extensions.llm_request import install_llm_request_extension
        self.addCleanup(install_llm_request_extension,None)
        async def check():
            spec=dict(id='synthetic',model='unit-model',base_url='http://127.0.0.1:1/v1',credential='none',thinking=False)
            with patch.object(settings,'selected',return_value=spec) as choose,patch.object(settings,'credential',return_value='test'):
                target=SimpleNamespace(schema='public',bank_id='codex-demo',operation='refresh_mental_model')
                result=await ext.resolve(target)
                self.assertEqual(result.llm.model,'unit-model')
                choose.assert_called_once_with('codex-demo','mental')
                target.schema='other'
                self.assertIsNone(await ext.resolve(target))
                target.schema='public';target.operation='consolidation'
                self.assertIsNone(await ext.resolve(target))
            with patch.object(settings,'selected',return_value=None):
                target.operation='retain';self.assertIsNone(await ext.resolve(target))
        asyncio.run(check())

    def test_synthetic_transport_replaces_model_and_thinking(self):
        records=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                records.append((self.path,json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                payload=json.dumps({'choices':[{'message':{'content':'OK'}}]}).encode()
                self.send_response(200);self.end_headers();self.wfile.write(payload)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            spec=dict(model='synthetic-new',base_url='http://127.0.0.1:'+str(server.server_port)+'/v1',credential='none')
            reply=settings.post(spec,dict(model='old',thinking={'type':'disabled'},messages=[dict(role='user',content='synthetic')]))
            self.assertTrue(reply['choices'])
            self.assertEqual(records[0][0],'/v1/chat/completions')
            self.assertEqual(records[0][1]['model'],'synthetic-new')
            self.assertNotIn('thinking',records[0][1])
        finally:server.shutdown();server.server_close();thread.join()

    def test_ui_patch_and_idempotency(self):
        source=('/* Hindsight local script: 3h9dp9ds9c11w.js */\nchildren:[(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"'
            +'children:[(0,o.jsx)("div",{className:"flex-1"}),(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"').encode()
        with patch.object(ui.subprocess,'run'):
            output=ui.render_client(source)
            self.assertEqual(output,ui.render_client(output))
            self.assertEqual(output.count(b'React:d,jsx:o'),2)

    def test_unsupported_patch_keeps_input(self):
        with self.assertRaises(ValueError):ui.render_client(b'unknown')
        with self.assertRaises(ValueError):ui.render_host(b'unknown')

    def test_live_route_cache_updates_when_templates_already_current(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            base=root/ui.PACKAGE/'standalone/.next/server'
            cached=base/'route-cache/APP_PAGE/sample/dashboard.html'
            cached.parent.mkdir(parents=True)
            old='ad8aa16c87037.js';new='c620e485d63d8.js'
            cached.write_bytes(('<script src="'+old+'"></script>').encode())
            backup=base/'route-cache.before-test/dashboard.html'
            backup.parent.mkdir();backup.write_bytes(cached.read_bytes())
            edits=ui.cached_references(root,{old,new},new)
            self.assertEqual(len(edits),1)
            for rel,(before,after) in edits.items():
                self.assertEqual(len(before),len(after))
                (root/rel).write_bytes(after)
            self.assertEqual(ui.cached_references(root,{old,new},new),{})
            self.assertIn(old.encode(),backup.read_bytes())
            self.assertIn(new.encode(),cached.read_bytes())

    def test_runtime_integrations_preserve_existing_routing(self):
        spec=importlib.util.spec_from_file_location('runtime_install',ROOT/'web-ui/install_llm_runtime.py')
        runtime=importlib.util.module_from_spec(spec);spec.loader.exec_module(runtime)
        original='    from project_retain import install\n    install(entry)\n    main = entry.main\n'
        output=runtime.render_api(original)
        self.assertIn('from project_retain import install',output)
        self.assertEqual(output,runtime.render_api(output))
        self.assertIn('install_model_settings(entry)',output)
        original="        use_chain = (operation == 'retain' and project_bank(bank_id)\n"
        output=runtime.render_project(original)
        self.assertIn('self.original.with_config',output)
        self.assertEqual(output,runtime.render_project(output))

    def test_real_hindsight_binding_uses_selected_endpoint(self):
        from hindsight_api.engine.llm_wrapper import LLMProvider
        from hindsight_api.extensions.llm_request import install_llm_request_extension,bind_llm_request
        class Engine:
            def __init__(self):self._llm_request_extension=None;self._ext_ctx=object()
        entry=SimpleNamespace(MemoryEngine=Engine)
        settings.install(entry);engine=entry.MemoryEngine()
        self.addCleanup(install_llm_request_extension,None)
        caller=LLMProvider(provider='openai',model='synthetic-old',base_url='http://127.0.0.1:1/v1',api_key='synthetic')
        async def check():
            from hindsight_api.engine.llm_trace import operation_trace_context,set_trace_context,reset_trace_context
            chosen=dict(id='unit',model='synthetic-chosen',base_url='http://127.0.0.1:2/v1',credential='none',max_tokens=4096)
            trace=set_trace_context(operation_trace_context('codex-demo','retain',None))
            try:
                with patch.object(settings,'selected',return_value=chosen),patch.object(settings,'credential',return_value='synthetic'):
                    bound=await bind_llm_request(caller)
                    self.assertEqual(bound.llm.model,'synthetic-chosen')
                    self.assertEqual(bound.llm.base_url,'http://127.0.0.1:2/v1')
                    self.assertEqual(bound.llm.extra_body['max_tokens'],4096)
                    bound.reset()
            finally:reset_trace_context(trace);await caller.cleanup()
        asyncio.run(check())


if __name__=='__main__':unittest.main(verbosity=2)
