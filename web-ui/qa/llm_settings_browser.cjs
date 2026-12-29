// Synthetic browser regression. Every API call is intercepted before the live server.
const fs=require('node:fs')
const path=require('node:path')
const assert=require('node:assert/strict')
const {execFileSync}=require('node:child_process')
const {createRequire}=require('node:module')
const requireRuntime=process.env.HS_NODE_MODULES?createRequire(path.join(process.env.HS_NODE_MODULES,'package.json')):require
const {chromium}=requireRuntime('playwright')
const base=process.env.HS_BASE||'http://127.0.0.1:9999'
const web=process.env.HS_WEB_ROOT
if(!web)throw new Error('Set HS_WEB_ROOT to the pinned UI installation')
const report=JSON.parse(fs.readFileSync(path.join(web,'build.json'),'utf8'))
const asset=report.scripts['3h9dp9ds9c11w.js'].file
const installer=path.resolve(__dirname,'../llm_settings.py')
const render=`import importlib.util,sys;from pathlib import Path;s=importlib.util.spec_from_file_location('ui',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);sys.stdout.buffer.write(m.render_client(Path(sys.argv[2]).read_bytes()))`
const client=execFileSync(process.env.HS_PYTHON||'python',['-I','-B','-c',render,installer,
  path.join(web,'node_modules/@vectorize-io/hindsight-control-plane/standalone/.next/static/chunks',asset)],{maxBuffer:4*1024*1024})
async function main(){
  const browser=await chromium.launch({channel:process.env.HS_BROWSER||'chrome',headless:true})
  try{
    const context=await browser.newContext({viewport:{width:1600,height:1000},locale:'en-US',serviceWorkers:'block'})
    const errors=[],writes=[],external=[],banks={},profiles=[{id:'synthetic-one',label:'合成模型一',model:'synthetic-1',base_url:'https://example.invalid/v1',ready:true},
      {id:'synthetic-two',label:'合成模型二',model:'synthetic-2',base_url:'https://example.invalid/v1',ready:true}]
    let revision=0,preferences='default'
    await context.route('**/*',async route=>{
      const request=route.request(),url=new URL(request.url()),p=url.pathname
      if(url.origin!==base){external.push(request.url());return route.abort()}
      if(p.endsWith('/'+asset)&&!process.env.HS_LIVE_READONLY)return route.fulfill({body:client,contentType:'application/javascript'})
      if(p==='/api/local-llm'){
        if(process.env.HS_LIVE_READONLY){assert.equal(request.postDataJSON().action,'summary');return route.continue()}
        const body=request.postDataJSON(),selection=banks[body.bank]||{retain:'default',mental:'default',reflect:'default'}
        if(body.action!=='summary'){
          assert.equal(request.headers()['x-llm-csrf'],'synthetic-token');writes.push(body)
          if(body.action==='save'){if(body.scope==='preferences')preferences=body.profile;else banks[body.bank]={...selection,[body.scope]:body.profile};revision++}
          if(body.action==='test')return route.fulfill({json:{ok:true,elapsed_ms:12,csrf:'synthetic-token'}})
          if(body.action==='add'){assert.equal(body.spec.api_key,'SYNTHETIC_SECRET');profiles.push({id:'custom-synthetic',...body.spec,ready:true});revision++}
        }
        return route.fulfill({json:{ok:true,revision:String(revision),csrf:'synthetic-token',bank:body.bank,runtime_ready:true,
          selection:banks[body.bank]||selection,preferences,profiles:profiles.map(({api_key,...p})=>p),defaults:{retain:'原项目提取',mental:'原心智模型',reflect:'原反思',preferences:'原偏好模型'}}})
      }
      if(p.startsWith('/api/')){
        assert.equal(request.method(),'GET','Unexpected live write '+p)
        const bankList=['codex-demo','codex-next'].map(bank_id=>({bank_id,name:bank_id==='codex-demo'?'合成项目一':'合成项目二',fact_count:0,created_at:'2026-01-01T00:00:00Z'}))
        let data={items:[],total:0,limit:100,offset:0}
        if(p==='/api/banks')data={banks:bankList,total:2}
        else if(p==='/api/version')data={api_version:'1.4.1',features:{observations:true,knowledge_banks:true,bank_config_api:true}}
        else if(/^\/api\/banks\/[^/]+$/.test(p))data=bankList.find(b=>p.endsWith(b.bank_id))||bankList[0]
        else if(p.includes('/stats'))data={total_nodes:0,total_units:0,total_links:0,total_documents:0,total_entities:0,total_observations:0,nodes_by_fact_type:{world:0,experience:0,observation:0},links_by_link_type:{},pending_consolidation:0,operations_by_status:{}}
        else if(p.includes('/graph'))data={nodes:[],edges:[],table_rows:[],total_units:0}
        else if(p.includes('/config'))data={config:{},overrides:{}}
        return route.fulfill({json:data})
      }
      return route.continue()
    })
    const page=await context.newPage();page.setDefaultTimeout(12000);page.on('pageerror',error=>{errors.push(String(error));console.error('Page error',String(error))})
    page.on('console',m=>{if(m.type()==='error')console.error('Console',m.text())});page.on('requestfailed',r=>console.error('Failed',r.url(),r.failure()))
    async function open(bank='codex-demo'){
      await page.goto(base+'/banks/'+bank,{waitUntil:'networkidle'})
      if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT,fullPage:true})
      await page.getByRole('button',{name:'LLM 设置',exact:true}).filter({visible:true}).click()
      await page.getByLabel('记忆提取模型',{exact:true}).waitFor()
    }
    async function home(reload=false,navigate=false){
      if(navigate){
        await page.goBack({waitUntil:'networkidle'})
        await page.waitForURL(/\/dashboard(?:\?.*)?$/)
      }else await page.goto(base+'/dashboard',{waitUntil:'networkidle'})
      if(reload)await page.reload({waitUntil:'networkidle'})
      await page.getByRole('button',{name:'LLM 设置',exact:true}).filter({visible:true}).click()
      await page.getByLabel('Codex 个人偏好模型',{exact:true}).waitFor()
      assert.equal(await page.getByLabel('记忆提取模型',{exact:true}).count(),0)
      await page.getByText('请进入具体项目页面，设置该项目的记忆提取、心智模型和反思模型。',{exact:true}).waitFor()
      if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT,fullPage:true})
      await page.getByRole('button',{name:'关闭',exact:true}).filter({visible:true}).click()
    }
    await home()
    await home(true)
    await open();assert.equal(writes.length,0)
    if(process.env.HS_LIVE_READONLY){
      assert.equal(await page.getByLabel('记忆提取模型',{exact:true}).inputValue(),'default')
      assert.equal(await page.getByLabel('Codex 个人偏好模型',{exact:true}).inputValue(),'default')
      assert.equal(await page.getByText(/项目模型切换尚未加载/).count(),0)
      assert.deepEqual(errors,[])
      await home(false,true)
      if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT,fullPage:true})
      console.log('PASS installed dashboard direct load, reload, return from project, project UI and read-only local settings API')
      return
    }
    await page.getByLabel('记忆提取模型',{exact:true}).selectOption('synthetic-one')
    await page.getByRole('button',{name:'保存记忆提取',exact:true}).click()
    await page.getByText('已保存，后续模型调用使用新设置。进行中的调用继续完成。',{exact:true}).waitFor()
    assert.equal(writes[0].bank,'codex-demo');assert.equal(writes[0].scope,'retain')
    assert.equal(await page.getByLabel('心智模型模型',{exact:true}).inputValue(),'default')
    await page.getByLabel('心智模型模型',{exact:true}).selectOption('synthetic-two')
    await page.getByRole('button',{name:'保存心智模型',exact:true}).click();await page.waitForTimeout(150)
    await page.getByLabel('反思模型',{exact:true}).selectOption('synthetic-one')
    await page.getByRole('button',{name:'保存反思',exact:true}).click();await page.waitForTimeout(150)
    await page.getByLabel('Codex 个人偏好模型',{exact:true}).selectOption('synthetic-two')
    await page.getByRole('button',{name:'保存Codex 个人偏好',exact:true}).click();await page.waitForTimeout(150)
    assert.equal(preferences,'synthetic-two')
    await page.getByRole('button',{name:'测试反思连接',exact:true}).click()
    await page.getByText(/连接成功，耗时 12/).waitFor()
    await page.getByRole('button',{name:'添加模型',exact:true}).click()
    await page.getByLabel('显示名称',{exact:true}).fill('合成自定义')
    await page.getByLabel('模型名称',{exact:true}).fill('synthetic-custom')
    await page.getByLabel('接口基础地址',{exact:true}).fill('https://example.invalid/v1')
    await page.getByLabel('凭据来源',{exact:true}).selectOption('new')
    await page.getByLabel('API Key',{exact:true}).fill('SYNTHETIC_SECRET')
    await page.getByRole('button',{name:'添加并保存模型',exact:true}).click()
    await page.getByText('模型已添加，请在需要的用途下选择并保存。',{exact:true}).waitFor()
    assert.equal(await page.getByText('SYNTHETIC_SECRET',{exact:true}).count(),0)
    await page.getByLabel('记忆提取模型',{exact:true}).selectOption('default')
    await page.getByRole('button',{name:'保存记忆提取',exact:true}).click();await page.waitForTimeout(150)
    await page.getByRole('button',{name:'关闭',exact:true}).filter({visible:true}).click()
    await open('codex-next')
    assert.equal(await page.getByLabel('反思模型',{exact:true}).inputValue(),'default')
    assert.equal(await page.getByLabel('Codex 个人偏好模型',{exact:true}).inputValue(),'synthetic-two')
    await page.getByRole('button',{name:'关闭',exact:true}).filter({visible:true}).click()
    await home()
    if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT,fullPage:true})
    assert.deepEqual(errors,[]);assert.deepEqual(external,[])
    console.log('PASS synthetic browser selection, four scopes, isolation, shared preferences, add profile, test connection, restore, secret clearing')
    await context.close()
  }finally{await browser.close()}
}
main().catch(error=>{console.error(error);process.exitCode=1})
