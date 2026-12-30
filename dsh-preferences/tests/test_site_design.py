"""Desktop site UI checks with synthetic API responses and blocked external access."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys
import unittest
from urllib.parse import urlsplit,unquote

import test_dashboard as host
from site_geometry import assert_workspace_layout

PORT=os.environ.get('DSH_SITE_TEST_PORT')
if PORT:
    if not re.fullmatch(r'\d{1,5}',PORT) or not 1<=int(PORT)<=65535:raise ValueError('Expected a local UI port')
    from playwright.sync_api import sync_playwright,expect


class SiteFixture:
    def __init__(self,populated=False):
        self.banks=host.catalog();self.preferences=host.PreferencesFixture();self.calls=[];self.missing=[];self.populated=populated
        self.memory={'id':'synthetic-memory','text':'English fixture content stays unchanged.','fact_type':'world','type':'world',
            'context':'合成来源','tags':[],'entities':[],'chunks':[],'links':[],'history':[],'sources':[],
            'occurred_start':'2025-01-01T00:00:00Z','occurred_end':'2025-01-01T00:00:00Z',
            'mentioned_at':'2025-01-02T00:00:00Z','created_at':'2025-01-02T00:00:00Z','state':'active','proof_count':1}

    def model_summary(self):
        scopes=('retain','mental','reflect','preferences','dsh_preferences')
        return dict(ok=True,csrf='synthetic-model-csrf',revision='synthetic-v1',runtime_ready=True,
            profiles=[dict(id='default',label='原有配置',model='示例模型',provider='default',base_url='',credential='default',thinking=False)],
            selection={scope:'default' for scope in scopes if scope not in ('preferences','dsh_preferences')},
            preferences='default',dsh_preferences='default',defaults={scope:'示例模型' for scope in scopes},mixed_scopes=[])

    def api(self,route,errors):
        request=route.request;url=urlsplit(request.url);path=url.path.rstrip('/');self.calls.append((request.method,path))
        local=re.fullmatch('/api/local-preferences/(codex|dsh)',path)
        if local:return self.preferences.handle(route,local[1],errors)
        if path=='/api/local-llm':
            if request.method!='POST' or request.post_data_json.get('action')!='summary':
                errors.append('Unexpected model operation');return route.abort()
            return route.fulfill(json=self.model_summary())
        if request.method=='POST' and path=='/api/banks/codex-orbit/consolidation-strategies/preview':
            return route.fulfill(json={'strategies':[],'scopes':[],'total_observations':0})
        if request.method!='GET':errors.append('Blocked live API write '+path);return route.abort()
        if path=='/api/version':
            names=('knowledge_banks','observations','worker','sessions','bank_config_api','llm_trace',
                'bank_llm_health','audit_log','file_upload_api','document_export_api','document_import_api')
            return route.fulfill(json={'api_version':'1.4.1','features':dict.fromkeys(names,True)})
        if path in ('/api/observations/tree','/api/pages/tree'):
            return route.fulfill(json={'roots':[],'files':[],'folders':[]})
        if self.populated and path=='/api/list':
            return route.fulfill(json={'items':[self.memory],'total':1,'limit':50,'offset':0})
        if self.populated and path=='/api/graph':
            row={**self.memory,'entities':''}
            node={'data':{'id':self.memory['id'],'label':self.memory['text'],'type':'world','entities':'','context':'合成来源'}}
            return route.fulfill(json={'table_rows':[row],'total_units':1,'nodes':[node],'edges':[]})
        if self.populated and path=='/api/memories/synthetic-memory':
            return route.fulfill(json=self.memory)
        if path=='/api/knowledge-banks/example-manual':
            return route.fulfill(json={'bank_id':'example-manual','name':'示例文档库','document_count':0,
                'passage_count':0,'documents_by_media_type':{},'pending_count':0,'failed_count':0,
                'created_at':'2025-01-01T00:00:00Z','config':{}})
        if path.startswith('/api/knowledge-banks/example-manual/'):
            return route.fulfill(json={'items':[],'documents':[],'total':0,'nodes':[],'edges':[],
                'config':{},'overrides':{},'buckets':[],'trunc':'day'})
        data=host.mock_api(path,url.query,self.banks)
        if data is None:
            self.missing.append(path)
            if path.endswith('/consolidation-strategies'):data={'strategies':[]}
            elif '/llm-requests' in path or '/audit-logs' in path:data={'items':[],'logs':[],'requests':[],'total':0,'stats':{},'by_operation':{},'by_status':{}}
            elif path.endswith('/health/llm'):data={'healthy':True,'providers':[]}
            else:data={'items':[],'total':0,'nodes':[],'edges':[],'entities':[],'sessions':[]}
        return route.fulfill(json=data)


@unittest.skipUnless(PORT,'Set DSH_SITE_TEST_PORT for isolated site UI checks')
class SiteDesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin='http://127.0.0.1:'+str(int(PORT));p=sync_playwright().start();cls.addClassCleanup(p.stop)
        cls.browser=p.chromium.launch(channel='chrome',headless=True);cls.addClassCleanup(cls.browser.close)
        cls.preview={}
        if os.environ.get('DSH_SITE_PREVIEW_ROOT'):
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'dashboard'))
            import site_redesign
            root=Path(os.environ['DSH_SITE_PREVIEW_ROOT'])
            for rel,(_,after) in site_redesign.plan(root).items():
                if rel.parent==site_redesign.CHUNKS:cls.preview[rel.name]=after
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
    def workspace(self,width=1440,theme='light',fixture=None,locale='zh-CN'):
        fixture=fixture or SiteFixture();errors=[]
        context=self.browser.new_context(locale=locale,viewport=dict(width=width,height=1000),
            color_scheme=theme,service_workers='block',reduced_motion='reduce')
        def guard(route):
            request=route.request;url=urlsplit(request.url)
            if not request.url.startswith(self.origin+'/'):return route.abort()
            if url.path.startswith('/api/'):return fixture.api(route,errors)
            if request.method!='GET':errors.append('Unexpected shell write');return route.abort()
            name=url.path.split('/')[-1]
            if name in self.preview:
                return route.fulfill(body=self.preview[name],content_type='text/css' if name.endswith('.css') else 'application/javascript')
            path=unquote(url.path)
            allowed=(path in ('/','/dashboard','/knowledge-banks','/login','/favicon.png','/logo.png') or
                re.fullmatch('/(?:banks|knowledge-banks)/[A-Za-z0-9_.:-]+',path) or host.ASSET.fullmatch(url.path))
            if not allowed:return route.abort()
            response=route.fetch(max_redirects=0,timeout=15000)
            if 300<=response.status<400:errors.append('Unexpected shell redirect '+path);return route.abort()
            return route.fulfill(response=response)
        context.route('**/*',guard);context.route_web_socket('**/*',lambda socket:socket.close())
        page=context.new_page();page.on('pageerror',lambda error:errors.append(str(error)[:200]));page.set_default_timeout(8000)
        try:
            yield page,fixture
            self.assertEqual(errors,[])
        finally:
            for tab in context.pages:tab.close()
            context.close()

    def goto(self,page,path):
        page.goto(self.origin+path,wait_until='load');page.wait_for_timeout(200)
        expect(page.locator('html')).to_have_attribute('data-hs-site-ui','1')

    def capture(self,page,name):
        folder=os.environ.get('DSH_SITE_SCREENSHOT_DIR')
        if folder:
            root=Path(folder);root.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=str(root/(name+'.png')),full_page=True,animations='disabled')

    def no_overflow(self,page):
        self.assertTrue(page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'))

    def test_workspace_home_and_knowledge_have_full_navigation(self):
        for theme in ('light','dark'):
            with self.subTest(theme=theme),self.workspace(theme=theme) as (page,fixture):
                self.goto(page,'/dashboard')
                assert_workspace_layout(self,page)
                expect(page.locator('.hs-workspace-nav')).to_be_visible()
                expect(page.locator('.hs-workspace-nav [aria-current=page]')).to_have_text('记忆库')
                expect(page.locator('.hs-folders')).to_be_visible();self.no_overflow(page);self.capture(page,'home-'+theme)
                page.locator('.hs-workspace-nav a[href="/knowledge-banks"]').click()
                expect(page.locator('h1')).to_have_text('文档库')
                expect(page.locator('.hs-workspace-nav [aria-current=page]')).to_have_text('文档库')
                assert_workspace_layout(self,page)
                self.no_overflow(page);self.capture(page,'knowledge-'+theme)

    def test_directory_layout_after_direct_load_navigation_resize_and_scroll(self):
        for theme in ('light','dark'):
            with self.subTest(theme=theme),self.workspace(theme=theme) as (page,fixture):
                self.goto(page,'/knowledge-banks')
                for width in (960,1100,1280,1440,1920):
                    with self.subTest(width=width):
                        page.set_viewport_size(dict(width=width,height=800))
                        assert_workspace_layout(self,page);self.no_overflow(page)
                page.locator('.hs-workspace-nav a[href="/dashboard"]').click()
                expect(page.locator('h1')).to_have_text('记忆库')
                assert_workspace_layout(self,page)
                page.evaluate('window.scrollTo(0,document.body.scrollHeight)')
                assert_workspace_layout(self,page,at_top=False)
                page.locator('.hs-workspace-nav a[href="/knowledge-banks"]').click()
                expect(page.locator('h1')).to_have_text('文档库')
                page.evaluate('window.scrollTo(0,0)')
                assert_workspace_layout(self,page)
                self.goto(page,'/banks/codex-orbit?view=home')
                expect(page.locator('.hs-workspace-nav')).to_have_count(0)
                expect(page.locator('html')).to_have_attribute('data-hs-site-surface','project')
                self.no_overflow(page)
                self.goto(page,'/dashboard');assert_workspace_layout(self,page)

    def test_every_project_view_uses_the_new_shell(self):
        with self.workspace() as (page,fixture):
            for view in ('home','data','pages','recall','reflect','documents','entities','profile'):
                with self.subTest(view=view):
                    self.goto(page,'/banks/codex-orbit?view='+view)
                    expect(page.locator('#bank-sidebar-nav a[aria-current=page]')).to_have_attribute('href',re.compile('view='+view+'$'))
                    expect(page.locator('#bank-sidebar-nav a').first.locator('span')).to_be_visible()
                    expect(page.locator('main').first).to_be_visible();self.no_overflow(page);self.capture(page,'project-'+view)
            self.assertEqual(fixture.missing,[])

    def test_personal_preference_views_retain_owner_isolation(self):
        with self.workspace() as (page,fixture):
            for owner,uid in (('codex','personal-preferences'),('dsh','personal-preferences-dsh')):
                self.goto(page,'/banks/'+uid)
                expect(page.locator('.hs-preferences[data-owner="'+owner+'"]')).to_be_visible()
                expect(page.locator('.hs-preferences h1')).to_have_text(('Codex' if owner=='codex' else 'DSH')+' 个人偏好')
                self.no_overflow(page);self.capture(page,'preferences-'+owner)

    def test_blue_extraction_controls_keep_mouse_and_keyboard_selection_local(self):
        for theme in ('light','dark'):
            with self.subTest(theme=theme),self.workspace(theme=theme) as (page,fixture):
                for owner,uid in (('codex','personal-preferences'),('dsh','personal-preferences-dsh')):
                    for detail in (False,True):
                        with self.subTest(owner=owner,detail=detail):
                            self.goto(page,'/banks/'+uid if detail else '/dashboard')
                            if not detail:page.locator('[data-hs-folder="'+owner+'"]').click()
                            board=page.locator('.hs-extraction[data-owner="'+owner+'"]')
                            full=board.get_by_role('radio',name='全量提取',exact=True)
                            incremental=board.get_by_role('radio',name='增量提取',exact=True)
                            expect(full).to_be_checked();expect(full).to_be_enabled()
                            expect(board.locator('select')).to_have_count(0)
                            incremental.check();expect(incremental).to_be_checked()
                            incremental.focus();page.keyboard.press('ArrowLeft')
                            expect(full).to_be_checked();expect(full).to_be_focused()
                            page.keyboard.press('ArrowRight');expect(incremental).to_be_checked()
                            page.keyboard.press('Tab')
                            expect(board.locator('[data-start-extraction]')).to_be_focused()
                            expect(board.locator('[data-start-extraction]')).to_have_css('background-color','rgb(37, 99, 235)')
                            dimensions=board.evaluate('''element=>{
                              const group=element.querySelector('.hx-modes').getBoundingClientRect();
                              const button=element.querySelector('[data-start-extraction]').getBoundingClientRect();
                              return {group:group.height,button:button.height};
                            }''')
                            self.assertEqual(dimensions['group'],dimensions['button'])
                            self.no_overflow(page);self.capture(page,owner+'-blue-controls-'+('detail' if detail else 'card')+'-'+theme)
                self.assertTrue(all(action in ('summary','list') for _,action in fixture.preferences.calls))

    def test_blue_sidebar_preserves_navigation_geometry_and_focus(self):
        for theme in ('light','dark'):
            with self.subTest(theme=theme),self.workspace(theme=theme) as (page,fixture):
                for path in ('/dashboard','/knowledge-banks'):
                    self.goto(page,path);assert_workspace_layout(self,page)
                    nav=page.locator('.hs-workspace-nav')
                    active=nav.locator('a[aria-current=page]')
                    expect(active).to_have_css('background-color','rgb(38, 63, 99)')
                    active.focus();expect(active).to_be_focused()
                    self.assertEqual(nav.bounding_box()['width'],216)
                    self.capture(page,('home' if path=='/dashboard' else 'knowledge')+'-blue-sidebar-'+theme)

    def test_extraction_modes_keep_pending_and_paused_rules_at_compact_width(self):
        for state in ('checking','extracting','waiting','paused'):
            fixture=SiteFixture()
            for owner in ('codex','dsh'):
                fixture.preferences.summaries[owner]['extraction'].update(state=state,mode='incremental')
            with self.subTest(state=state),self.workspace(width=1024,fixture=fixture) as (page,_):
                self.goto(page,'/dashboard')
                for owner in ('codex','dsh'):
                    page.locator('[data-hs-folder="'+owner+'"]').click()
                    board=page.locator('.hs-extraction[data-owner="'+owner+'"]')
                    expect(board.locator('[data-start-extraction]')).to_be_disabled()
                    for mode in ('全量提取','增量提取'):
                        radio=board.get_by_role('radio',name=mode,exact=True)
                        if state=='paused':expect(radio).to_be_enabled()
                        else:expect(radio).to_be_disabled()
                    if state!='paused':expect(board.get_by_role('radio',name='增量提取',exact=True)).to_be_checked()
                    self.assertTrue(board.evaluate('element=>element.scrollWidth<=element.clientWidth+1'))
                    self.no_overflow(page)
                self.assertTrue(all(action=='summary' for _,action in fixture.preferences.calls))

    def test_global_model_settings_and_add_model_form(self):
        with self.workspace() as (page,fixture):
            self.goto(page,'/dashboard');page.get_by_role('button',name='大模型设置',exact=True).click()
            expect(page.locator('.hs-llm')).to_be_visible();page.wait_for_timeout(150)
            self.capture(page,'model-settings');self.no_overflow(page)
            expect(page.locator('.hl-count')).to_have_text(str(page.locator('.hl-purpose').count())+' 项配置')
            page.locator('.hl-catalog-heading button').click()
            expect(page.get_by_role('dialog',name='添加模型',exact=True)).to_be_visible()
            self.capture(page,'model-add-form')

    def test_nested_views_and_configuration_panels(self):
        views=[('pages','pagesTab','models'),('pages','pagesTab','tree'),
            ('documents','documentsTab','sessions'),('data','subTab','experience'),('data','subTab','observations')]
        views += [('profile','bankConfigTab',tab) for tab in ('operations','configuration','memory-defense','webhooks','audit-logs','llm-requests')]
        with self.workspace() as (page,fixture):
            for view,param,value in views:
                with self.subTest(view=view,value=value):
                    self.goto(page,'/banks/codex-orbit?view='+view+'&'+param+'='+value)
                    expect(page.locator('main').first).to_be_visible();self.no_overflow(page)
                    self.capture(page,view+'-'+value)

    def test_create_bank_and_add_document_dialogs_close_without_writes(self):
        with self.workspace() as (page,fixture):
            self.goto(page,'/dashboard')
            page.get_by_role('button',name='创建新记忆库',exact=True).click()
            expect(page.get_by_role('dialog')).to_be_visible();self.capture(page,'create-bank')
            page.keyboard.press('Escape');expect(page.get_by_role('dialog')).to_have_count(0)
            self.goto(page,'/banks/codex-orbit?view=documents')
            page.get_by_role('button',name='添加文档',exact=True).first.click()
            expect(page.get_by_role('dialog')).to_be_visible();self.capture(page,'add-document')
            page.keyboard.press('Escape');expect(page.get_by_role('dialog')).to_have_count(0)

    def test_project_theme_toggle_sidebar_and_picker_keep_working(self):
        with self.workspace(theme='dark') as (page,fixture):
            self.goto(page,'/banks/codex-orbit?view=profile')
            self.capture(page,'project-profile-dark')
            page.get_by_role('button',name='收起侧边栏',exact=True).click()
            expect(page.locator('#bank-sidebar-nav a').first.locator('span')).to_have_count(0)
            page.get_by_role('button',name='展开侧边栏',exact=True).click()
            expect(page.locator('#bank-sidebar-nav a').first.locator('span')).to_be_visible()
            page.get_by_role('combobox').first.click()
            expect(page.locator('[cmdk-root]')).to_be_visible();self.capture(page,'bank-picker-dark')
            page.keyboard.press('Escape');expect(page.locator('[cmdk-root]')).to_have_count(0)

    def test_document_library_detail_and_login(self):
        with self.workspace() as (page,fixture):
            self.goto(page,'/knowledge-banks/example-manual')
            expect(page.locator('main').first).to_be_visible();self.no_overflow(page)
            self.capture(page,'knowledge-detail')
            page.goto(self.origin+'/login',wait_until='load');page.wait_for_timeout(200)
            self.capture(page,'login');self.no_overflow(page)

    def test_desktop_compact_width_does_not_clip_content(self):
        with self.workspace(width=1100) as (page,fixture):
            self.goto(page,'/dashboard');self.no_overflow(page);self.capture(page,'home-compact')
            self.goto(page,'/banks/codex-orbit?view=data');self.no_overflow(page);self.capture(page,'data-compact')

    def test_budget_schema_options_and_errors_are_chinese_without_writes(self):
        with self.workspace() as (page,fixture):
            self.goto(page,'/banks/codex-orbit?view=pages&pagesTab=models')
            page.get_by_role('button',name='添加心智模型',exact=True).click()
            dialog=page.get_by_role('dialog');dialog.get_by_role('tab',name='选项',exact=True).click()
            dialog.get_by_role('button',name='高级',exact=True).click()
            dialog.get_by_role('combobox').last.click()
            for value,label in [('low','低'),('mid','中'),('high','高')]:
                expect(page.get_by_role('option',name=label,exact=True)).to_be_visible()
            page.get_by_role('option',name='低',exact=True).click()
            expect(dialog.get_by_role('combobox').last).to_have_text('低')
            self.capture(page,'model-options-chinese')
            dialog.get_by_role('button',name='构建模式',exact=True).click()
            schema=page.get_by_role('dialog');schema.get_by_role('combobox').click()
            for label in ('文本','数字','整数','布尔值','对象','数组'):
                expect(page.get_by_role('option',name=label,exact=True)).to_be_visible()
            page.get_by_role('option',name='对象',exact=True).click()
            schema.get_by_role('tab',name='代码',exact=True).click()
            schema.locator('textarea').fill('[]')
            expect(schema.get_by_text('结构定义必须是 JSON 对象。',exact=True)).to_be_visible()
            self.capture(page,'schema-errors-chinese')
            page.keyboard.press('Escape')
            self.assertFalse(any(method=='POST' and '/mental-models' in path for method,path in fixture.calls))

    def test_all_knowledge_library_views_retain_chinese_shell(self):
        with self.workspace() as (page,fixture):
            for view in ('home','documents','search','settings'):
                self.goto(page,'/knowledge-banks/example-manual?view='+view)
                expect(page.locator('main').first).to_be_visible();self.no_overflow(page)
                self.capture(page,'knowledge-'+view)

    def test_memory_detail_and_edit_type_labels_preserve_original_content(self):
        with self.workspace(fixture=SiteFixture(populated=True)) as (page,fixture):
            self.goto(page,'/banks/codex-orbit?view=data')
            for label in ('语义','时间','实体','因果'):
                expect(page.get_by_role('button',name=label,exact=True)).to_be_visible()
            self.capture(page,'memory-graph-chinese')
            page.get_by_role('button',name='表格',exact=True).click()
            page.get_by_text(fixture.memory['text'],exact=True).first.click()
            dialog=page.get_by_role('dialog')
            expect(dialog).to_be_visible();self.capture(page,'memory-detail-chinese')
            dialog.get_by_role('button',name='编辑',exact=True).click()
            expect(dialog.get_by_role('button',name='世界',exact=True)).to_be_visible()
            expect(dialog.get_by_role('button',name='经历',exact=True)).to_be_visible()
            expect(dialog.locator('textarea').first).to_have_value(fixture.memory['text'])
            self.capture(page,'memory-edit-chinese')
            page.keyboard.press('Escape')

    def test_english_browser_and_old_locale_cookie_still_show_chinese(self):
        with self.workspace(locale='en-US') as (page,fixture):
            page.context.add_cookies([{'name':'NEXT_LOCALE','value':'en','url':self.origin}])
            for route,title in (('/dashboard','记忆库'),('/banks/codex-orbit?view=profile','记忆库配置'),('/knowledge-banks/example-manual','首页')):
                self.goto(page,route)
                expect(page.locator('html')).to_have_attribute('lang','zh-CN')
                expect(page.get_by_role('heading',name=title,exact=True)).to_be_visible()
                controls=page.locator('button,[role=tab],th,h1,h2').all_text_contents()
                for text in controls:
                    self.assertFalse(re.search(r'\b(?:Settings|Options|Delete|Cancel|Create|Loading|Search|Memory|Documents|Refresh|Close|low|mid|high)\b',text),text)


if __name__=='__main__':unittest.main()
