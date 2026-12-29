"""Browser checks with synthetic models. All write requests are intercepted locally.

Set HS_PORT to a local, patched preview, then run with a Playwright-enabled Python.
"""
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
import os
import re
import sys

from playwright.sync_api import sync_playwright,expect
sys.path.insert(0,str(Path(__file__).resolve().parent))
import fixtures

BASE='http://127.0.0.1:'+os.environ.get('HS_PORT','19985')
fixtures._PROJECTS[:]=[('codex-demo','批量刷新样例',3,6),('codex-next','第二记忆库',1,9)]


@contextmanager
def session(browser,scenario):
    context=browser.new_context(locale='en-US',viewport={'width':1600,'height':940},service_workers='block')
    if hasattr(context,'route_web_socket'):context.route_web_socket('**/*',lambda ws:ws.close())
    records={bank:[dict(id='mm-'+str(i),bank_id=bank,name='样例模型 '+str(i),source_query='归纳设计要求',content='原有内容 '+str(i),tags=['样例'],is_page=i==2,trigger={'mode':'delta'} if i==1 else None,last_refreshed_at='2024-01-01T00:00:00Z',is_stale=True)for i in range(3 if bank=='codex-demo'else 1)]for bank in ['codex-demo','codex-next']}
    posts=[];ops={};errors=[];reads={}
    def route(r):
        req=r.request;url=urlsplit(req.url);path=url.path.rstrip('/');args=parse_qs(url.query)
        if not req.url.startswith(BASE+'/'):return r.abort()
        refresh=re.fullmatch(r'/api/banks/(codex-demo|codex-next)/mental-models/(mm-\d+)/refresh',path)
        if req.method=='POST' and refresh:
            bank,mid=refresh.groups();assert req.post_data is None
            posts.append((bank,mid));nth=posts.count((bank,mid));op='op-'+bank+'-'+mid+'-'+str(nth)
            ops[op]=dict(id=op,operation_id=op,mental_model_id=mid,status='pending',created_at='2099-01-01T00:00:00Z')
            if scenario=='uncertain' and mid=='mm-1' and nth==1:return r.abort()
            return r.fulfill(json={'operation_id':op,'status':'pending'})
        if req.method!='GET':errors.append('unexpected write');return r.abort()
        if path.startswith('/api/'):
            model_list=re.fullmatch('/api/banks/(codex-demo|codex-next)/mental-models',path)
            model=re.fullmatch(r'/api/banks/(codex-demo|codex-next)/mental-models/(mm-\d+)',path)
            operations=re.fullmatch('/api/operations/(codex-demo|codex-next)',path)
            operation=re.fullmatch('/api/banks/(codex-demo|codex-next)/operations/(op-.+)',path)
            if model_list:
                values=records[model_list[1]]
                if args.get('exclude_pages')==['true']:values=[m for m in values if not m['is_page']]
                offset=int(args.get('offset',['0'])[0]);limit=int(args.get('limit',['100'])[0])
                return r.fulfill(json={'items':values[offset:offset+limit],'total':len(values),'offset':offset,'limit':limit})
            if model:
                return r.fulfill(json=next(m for m in records[model[1]] if m['id']==model[2]))
            if operations:
                values=[op for op in ops.values() if op['id'].startswith('op-'+operations[1])]
                return r.fulfill(json={'operations':values,'total':len(values),'offset':0,'limit':100})
            if operation:
                op=ops[operation[2]];reads[op['id']]=reads.get(op['id'],0)+1
                done=reads[op['id']]>=2
                failed=scenario=='failed' and op['mental_model_id']=='mm-1' and op['id'].endswith('-1')
                op['status']=('failed'if failed else 'completed')if done else 'processing'
                if done and not failed:
                    m=next(m for m in records[operation[1]]if m['id']==op['mental_model_id'])
                    m.update(content='新内容 '+m['id'],is_stale=False,last_refreshed_at='2025-01-01T10:00:00Z')
                return r.fulfill(json=op)
            bank_profile=re.fullmatch('/api/banks/(codex-demo|codex-next)',path)
            if bank_profile:
                data=next(b for b in fixtures.sample('/api/banks','')['banks']if b['bank_id']==bank_profile[1])
            elif path.startswith('/api/graph'):
                data={'nodes':[],'edges':[],'table_rows':[],'total_units':0}
            else:data=fixtures.sample(path,url.query)
            if data is None:data={}
            return r.fulfill(json=data)
        if path.startswith(('/_next/static/','/img/','/fonts/')) or re.fullmatch('/(?:banks/(?:codex-demo|codex-next)|dashboard|favicon.ico|favicon.png|manifest.json|logo.png|icon-512.png)',path):
            response=r.fetch(max_redirects=0,timeout=15000)
            if response.status>=400:errors.append(str(response.status)+' '+path)
            return r.fulfill(response=response)
        return r.abort()
    context.route('**/*',route)
    page=context.new_page();page.set_default_timeout(10000)
    page.on('pageerror',lambda e:errors.append(str(e)))
    try:
        yield page,posts
        assert not errors,errors
    finally:
        context.unroute_all(behavior='wait');context.close()


def enter(page,bank='codex-demo'):
    page.goto(BASE+'/banks/'+bank+'?view=pages&pagesTab=models')
    expect(page.get_by_role('button',name='刷新全部',exact=True)).to_be_visible()


def progress(page):return page.locator('[data-hs-bulk-refresh] [role=status]')


def main():
    with sync_playwright() as p:
        b=p.chromium.launch(channel='chrome',headless=True,args=['--disable-background-networking','--no-first-run'])
        try:
            with session(b,'success') as (page,posts):
                enter(page)
                page.locator('label').filter(has_text='隐藏页面').locator('[role=switch]').click()
                page.get_by_placeholder(re.compile('过滤心智模型')).fill('样例模型 0')
                page.get_by_role('button',name='刷新全部',exact=True).evaluate('el=>{el.click();el.click()}')
                expect(page.get_by_role('button',name=re.compile('刷新中'))).to_be_disabled()
                page.get_by_role('button',name='仪表盘',exact=True).click()
                expect(progress(page)).to_have_text('共 3 个，已完成 3 个',timeout=20000)
                assert sorted(posts)==[('codex-demo','mm-'+str(i))for i in range(3)],posts
                expect(page.locator('main')).to_contain_text('新内容 mm-0')
                page.get_by_role('button',name='列表',exact=True).click()
                expect(page.locator('[data-hs-bulk-refresh]')).to_have_count(1)
                if os.environ.get('HS_SCREENSHOT'):page.screenshot(path=os.environ['HS_SCREENSHOT'],full_page=True)
                print('PASS hidden models, search, list/dashboard, duplicate click, updated content')
            with session(b,'failed') as (page,posts):
                enter(page);page.get_by_role('button',name='刷新全部',exact=True).click()
                expect(progress(page)).to_have_text('共 3 个，已完成 2 个，失败 1 个',timeout=20000)
                page.get_by_role('button',name='重试失败项',exact=True).click()
                expect(progress(page)).to_have_text('共 3 个，已完成 3 个',timeout=20000)
                assert len(posts)==4 and posts[-1]==('codex-demo','mm-1'),posts
                print('PASS terminal failure and retry only the failed model')
            with session(b,'uncertain') as (page,posts):
                enter(page);page.get_by_role('button',name='刷新全部',exact=True).click()
                expect(page.get_by_role('button',name='继续查看进度',exact=True)).to_be_visible(timeout=20000)
                page.get_by_role('button',name='继续查看进度',exact=True).click()
                expect(progress(page)).to_have_text('共 3 个，已完成 3 个',timeout=20000)
                assert len(posts)==3,posts
                print('PASS lost receipt reconciles with operation list without another POST')
            with session(b,'switch') as (page,posts):
                enter(page);page.get_by_role('button',name='刷新全部',exact=True).click()
                expect(progress(page)).to_contain_text('共 3 个')
                enter(page,'codex-next');assert page.locator('[data-hs-bulk-refresh]').get_attribute('data-hs-bulk-refresh')=='codex-next'
                expect(page.locator('[data-hs-bulk-refresh] [role=status]')).to_have_count(0)
                page.wait_for_timeout(4500)
                assert len(posts)==3 and all(bank=='codex-demo' for bank,mid in posts),posts
                enter(page)
                # Full document navigation discards browser-only counters. The
                # three accepted operations remain in the original bank.
                expect(page.get_by_role('button',name='刷新全部',exact=True)).to_be_enabled()
                print('PASS document navigation keeps all accepted tasks in the original bank')
        finally:b.close()


if __name__=='__main__':main()
