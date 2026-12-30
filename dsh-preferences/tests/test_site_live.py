"""Opt-in live page checks with read-only requests and no model operations."""
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import unittest
from urllib.parse import quote,urlsplit
from urllib.request import urlopen
from site_geometry import assert_workspace_layout

PORT=os.environ.get("DSH_SITE_LIVE_PORT")
WEB_ROOT=os.environ.get("DSH_SITE_LIVE_ROOT")
if PORT:
    if not re.fullmatch(r"[0-9]{1,5}",PORT) or not 1<=int(PORT)<=65535:
        raise ValueError("Expected a local web port")
    from playwright.sync_api import sync_playwright,expect


@unittest.skipUnless(PORT,"Set DSH_SITE_LIVE_PORT to check real local pages")
class LiveSiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin="http://127.0.0.1:"+str(int(PORT))
        with urlopen(cls.origin+"/api/banks?limit=100",timeout=15) as response:
            banks=json.load(response)["banks"]
        project=next((b["bank_id"] for b in banks if b["bank_id"].startswith("codex-")),None)
        cls.paths=["/dashboard","/knowledge-banks"]
        if project:
            cls.paths.extend("/banks/"+quote(project,safe="")+"?view="+view for view in ("home","data"))
        for owner in ("personal-preferences","personal-preferences-dsh"):
            if any(b["bank_id"]==owner for b in banks):cls.paths.append("/banks/"+owner)
        playwright=sync_playwright().start();cls.addClassCleanup(playwright.stop)
        cls.browser=playwright.chromium.launch(channel="chrome",headless=True)
        cls.addClassCleanup(cls.browser.close)

    def check_pages(self,replacements=None):
        replacements=replacements or {};errors=[];failures=[];blocked=[];used=set()
        context=self.browser.new_context(locale="zh-CN",viewport={"width":1440,"height":1000},service_workers="block")
        self.addCleanup(context.close)
        def guard(route):
            request=route.request;url=urlsplit(request.url)
            if url.scheme!="http" or url.netloc!=urlsplit(self.origin).netloc:return route.abort()
            if request.method!="GET":
                read=(request.method=="POST" and url.path in
                    ("/api/local-preferences/codex","/api/local-preferences/dsh","/api/local-llm")
                    and (request.post_data_json or {}).get("action") in ("summary","list"))
                if not read:
                    blocked.append(request.method+" "+url.path);return route.abort()
            name=url.path.rsplit("/",1)[-1]
            if name in replacements:
                used.add(name);return route.fulfill(body=replacements[name],content_type="application/javascript")
            return route.continue_()
        context.route("**/*",guard);context.route_web_socket("**/*",lambda socket:socket.close())
        page=context.new_page()
        page.on("pageerror",lambda error:errors.append(str(error)))
        page.on("response",lambda response:failures.append(response.status) if response.status>=400 else None)
        for index,path in enumerate(self.paths):
            with self.subTest(page=index):
                response=page.goto(self.origin+path,wait_until="networkidle",timeout=30000)
                expect(page.locator("html")).to_have_attribute("data-hs-site-ui","1")
                self.assertEqual(response.status,200)
                self.assertNotEqual(page.locator("html").get_attribute("id"),"__next_error__")
                self.assertEqual(errors,[]);self.assertEqual(failures,[]);self.assertEqual(blocked,[])
                if path in ('/dashboard','/knowledge-banks'):
                    assert_workspace_layout(self,page)
                    expect(page.locator('.hs-workspace-nav a[aria-current=page]')).to_have_css('background-color','rgb(38, 63, 99)')
                if path=='/dashboard' or path in ('/banks/personal-preferences','/banks/personal-preferences-dsh'):
                    boards=page.locator('.hs-extraction')
                    expect(boards.first).to_be_visible()
                    for board in boards.all():
                        expect(board.get_by_role('radio',name='全量提取',exact=True)).to_have_count(1)
                        expect(board.get_by_role('radio',name='增量提取',exact=True)).to_have_count(1)
                        expect(board.locator('select')).to_have_count(0)
                        expect(board.locator('[data-start-extraction]')).to_have_css('background-color','rgb(37, 99, 235)')
        if replacements:self.assertEqual(used,set(replacements))

    def test_real_pages_open_without_errors_or_writes(self):
        self.check_pages()

    @unittest.skipUnless(WEB_ROOT,"Set DSH_SITE_LIVE_ROOT to preview regenerated model controls")
    def test_real_pages_after_model_control_regeneration(self):
        root=Path(__file__).resolve().parents[1]
        spec=importlib.util.spec_from_file_location("preview_model_controls",root/"model_settings/install.py")
        models=importlib.util.module_from_spec(spec);spec.loader.exec_module(models)
        web=Path(WEB_ROOT);state=json.loads((web/"build.json").read_bytes())
        name=state["scripts"][models.ASSET]["file"]
        before=(web/models.CHUNKS/name).read_bytes();after=models.render_client(before)
        self.assertEqual(after.count(b"function HsWorkspaceNav"),1)
        self.check_pages({name:after})

    @unittest.skipUnless(WEB_ROOT,"Set DSH_SITE_LIVE_ROOT to preview the installed generator")
    def test_real_pages_after_installed_model_generator_update(self):
        web=Path(WEB_ROOT);sys.path.insert(0,str(web))
        spec=importlib.util.spec_from_file_location("installed_model_controls",web/"llm_settings.py")
        models=importlib.util.module_from_spec(spec);spec.loader.exec_module(models)
        state=json.loads((web/"build.json").read_bytes());name=state["scripts"][models.ASSET]["file"]
        after=models.render_client((web/models.CHUNKS/name).read_bytes())
        self.assertEqual(after.count(b"function HsWorkspaceNav"),1)
        self.check_pages({name:after})


if __name__=="__main__":unittest.main()
