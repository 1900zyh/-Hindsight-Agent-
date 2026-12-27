"""Render the actual UI shell with isolated, fictional responses only."""
from pathlib import Path
from urllib.parse import urlsplit
import os, sys, json, re
from playwright.sync_api import sync_playwright

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
BASE='http://127.0.0.1:'+os.environ.get('HS_PORT','19999')
try:
    from fixtures import sample
except ImportError:
    def sample(path,query):
        return {'/api/banks':{'banks':[dict(bank_id=id,display_alias=name,name=name,fact_count=count,created_at='2026-05-01T00:00:00Z',last_write_at='2026-12-26T07:50:00Z') for id,name,count in [('demo','设计系统',1472),('atlas','知识图谱',826),('codex-demo','项目手记',152)]],'total':3},'/api/version':{'api_version':'1.4.1','features':{'knowledge_banks':True}}}.get(path)

def page_for(browser, width=1440, height=900, theme='light', lang='zh-CN', custom=False, case='default'):
    ctx=browser.new_context(locale=lang,viewport=dict(width=width,height=height),color_scheme=theme,service_workers='block',device_scale_factor=1)
    ctx.add_init_script('localStorage.setItem("theme",'+json.dumps(theme)+');')
    errors=[]
    missing=set()
    def route(r):
        url=urlsplit(r.request.url)
        if not r.request.url.startswith(BASE+'/'):
            return r.abort()
        if url.path.startswith('/api/'):
            value=sample(url.path,url.query)
            if url.path=='/api/banks' and case=='empty': value={'banks':[],'total':0}
            if url.path=='/api/version' and case=='plain': value={'api_version':'1.4.1','features':{}}
            if value is None:
                missing.add(url.path)
                value={}
            return r.fulfill(json=value)
        if r.request.method=='GET' and (url.path.startswith(('/_next/static/','/img/')) or url.path in ('/favicon.png','/logo.png','/favicon.ico','/manifest.json','/icon-512.png') or re.fullmatch(r'/(?:[a-z]{2}(?:-[A-Za-z]+)?/)?(?:dashboard|knowledge-banks(?:/guide)?|banks/demo|login)?',url.path)):
            return r.continue_()
        return r.abort()
    ctx.route('**/*',route)
    page=ctx.new_page()
    page.on('pageerror',lambda e: errors.append(str(e)[:200]))
    page.set_default_timeout(4000)
    return ctx,page,errors,missing

def snap(browser,spec):
    name,path,w,h,theme,*extra=spec.split(',')
    ctx,page,errors,missing=page_for(browser,int(w),int(h),theme,'en-US' if 'en' in extra else 'zh-CN','css' in extra, 'empty' if 'empty' in extra else 'plain' if 'plain' in extra else 'default')
    page.goto(BASE+'/'+path,wait_until='load',timeout=18000)
    if 'css' in extra: page.add_style_tag(content=(ROOT/'theme.css').read_text('utf-8'))
    page.wait_for_timeout(850)
    if 'expand' in extra: page.locator('[aria-controls=bank-sidebar-nav]').click()
    if 'select' in extra: page.locator('tbody [role=checkbox]').first.click()
    if 'create' in extra: page.locator('.mb-6.mt-4 > button').first.click()
    if 'nav' in extra: page.locator('button:has(svg.lucide-menu)').first.click()
    page.wait_for_timeout(280)
    print(name,page.url, page.locator('html').get_attribute('lang'),page.evaluate('document.documentElement.scrollWidth'), 'missing',missing, 'errors',errors,flush=True)
    page.screenshot(path=HERE/(name+'.png'),animations='disabled',full_page='full' in extra)
    if 'tree' in extra:
        tree=page.evaluate(r'''()=>{let rows=[];function look(n,d){if(!n.tagName||['SCRIPT','path','STYLE','TEMPLATE','NOSCRIPT'].includes(n.tagName))return;let r=n.getBoundingClientRect();let s=[...n.children].length;rows.push(' '.repeat(d)+n.tagName.toLowerCase()+ (n.id?'#'+n.id:'')+' '+(n.getAttribute('class')||'')+' '+['aria-label','title','aria-current','role','data-state','href','style'].map(k=>n.getAttribute(k)||'').filter(Boolean).join(' ')+' '+([r.x,r.y,r.width,r.height].map(Math.round).join(','))+' '+(s?'':n.textContent.slice(0,45))); if(n.tagName!='svg'&&n.tagName!='TBODY'||n.tagName=='TBODY'&&false)for(let c of n.children)look(c,d+1);if(n.tagName=='TBODY'&&n.children[0])look(n.children[0],d+1)}look(document.body,0);return rows.join('\n')}''')
        (HERE/(name+'.txt')).write_text(tree,'utf-8')
    ctx.close()
if __name__=='__main__':
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='chrome',headless=True)
        for arg in sys.argv[1:]: snap(browser,arg)
        browser.close()
