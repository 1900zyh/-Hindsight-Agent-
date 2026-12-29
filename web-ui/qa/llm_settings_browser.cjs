// Isolated desktop regression. Synthetic writes are intercepted before the live server.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict')
const {execFileSync}=require('node:child_process'),{createRequire}=require('node:module')
const requireRuntime=process.env.HS_NODE_MODULES?createRequire(path.join(process.env.HS_NODE_MODULES,'package.json')):require
const {chromium}=requireRuntime('playwright')
const base=process.env.HS_BASE||'http://127.0.0.1:9999',web=process.env.HS_WEB_ROOT
if(!web)throw new Error('Set HS_WEB_ROOT to the pinned UI installation')
const asset=JSON.parse(fs.readFileSync(path.join(web,'build.json'),'utf8')).scripts['3h9dp9ds9c11w.js'].file
const render="import importlib.util,sys;from pathlib import Path;s=importlib.util.spec_from_file_location('ui',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);sys.stdout.buffer.write(m.render_client(Path(sys.argv[2]).read_bytes()))"
const client=execFileSync(process.env.HS_PYTHON||'python',['-I','-B','-c',render,path.resolve(__dirname,'../llm_settings.py'),
  path.join(web,'node_modules/@vectorize-io/hindsight-control-plane/standalone/.next/static/chunks',asset)],{maxBuffer:4*1024*1024})
async function main(){
 const browser=await chromium.launch({channel:process.env.HS_BROWSER||'chrome',headless:true})
 try{
  const context=await browser.newContext({viewport:{width:1600,height:1000},locale:'en-US',serviceWorkers:'block'})
  const errors=[],external=[],writes=[],profiles=[
   {id:'synthetic-one',label:'千问 Flash（合成）',model:'synthetic-model-one',base_url:'https://example.invalid/v1',ready:true},
   {id:'synthetic-two',label:'智谱 Flash（合成）',model:'synthetic-model-two',base_url:'https://example.invalid/v1',ready:true}]
  let revision=0,preferences='default',globalSelection={retain:'default',mental:'default',reflect:'default'},addFailed=false,conflictNext=false,liveSummary=null
  let discoveryMode='success'
  const discoveries=[]
  await context.route('**/*',async route=>{
   const req=route.request(),url=new URL(req.url()),p=url.pathname
   if(url.origin!==base){external.push(req.url());return route.abort()}
   if(p.endsWith('/'+asset)&&!process.env.HS_LIVE_READONLY)return route.fulfill({body:client,contentType:'application/javascript'})
   if(p==='/api/local-llm'){
    const body=req.postDataJSON()
    assert.equal(body.target,'global');assert.equal(body.bank,undefined)
    if(process.env.HS_LIVE_READONLY){assert.equal(body.action,'summary');return route.continue()}
    if(body.action==='models'){
     assert.equal(req.headers()['x-llm-csrf'],'synthetic-token')
     assert.deepEqual(Object.keys(body.connection).sort(),['api_key','base_url','credential'])
     discoveries.push(body)
     if(discoveryMode==='unsupported')return route.fulfill({status:400,json:{ok:false,error:'models_unsupported'}})
     if(discoveryMode==='auth')return route.fulfill({status:400,json:{ok:false,error:'auth'}})
     await new Promise(resolve=>setTimeout(resolve,250))
     return route.fulfill({json:{ok:true,models:discoveryMode==='empty'?[]:['alpha-model','synthetic-custom',...Array.from({length:100},(_,i)=>'test-'+i)],has_more:false}})
    }
    if(body.action!=='summary'){
     assert.equal(req.headers()['x-llm-csrf'],'synthetic-token');writes.push(body)
     if(body.action==='save_all'){
      if(conflictNext){conflictNext=false;revision++;return route.fulfill({status:409,json:{ok:false,error:'conflict'}})}
      assert.deepEqual(Object.keys(body.selection).sort(),['mental','preferences','reflect','retain'])
      globalSelection={retain:body.selection.retain,mental:body.selection.mental,reflect:body.selection.reflect}
      preferences=body.selection.preferences;revision++
     }else if(body.action==='test')return route.fulfill({json:{ok:true,elapsed_ms:12}})
     else if(body.action==='add'){
      assert.equal(body.spec.api_key,'SYNTHETIC_SECRET')
      if(!addFailed){addFailed=true;return route.fulfill({status:400,json:{ok:false,error:'credential'}})}
      profiles.push({id:'custom-synthetic',label:body.spec.label,model:body.spec.model,base_url:body.spec.base_url,ready:true});revision++
     }else throw new Error('Unexpected action')
    }
    return route.fulfill({json:{ok:true,target:'global',revision:String(revision),csrf:'synthetic-token',runtime_ready:true,mixed_scopes:[],
     selection:globalSelection,preferences,profiles,added_profile:body.action==='add'?'custom-synthetic':undefined,
     defaults:{retain:'原项目提取主备路由',mental:'原心智模型',reflect:'原反思',preferences:'原偏好模型'}}})
   }
   if(p.startsWith('/api/')){
    assert.equal(req.method(),'GET','Unexpected live write')
    const banks=['codex-demo','dsh-next','future-project'].map(bank_id=>({bank_id,name:bank_id,fact_count:0,created_at:'2026-01-01T00:00:00Z'}))
    let data={items:[],total:0,limit:100,offset:0}
    if(p==='/api/banks')data={banks,total:banks.length}
    else if(p==='/api/version')data={api_version:'1.4.1',features:{observations:true,knowledge_banks:true,bank_config_api:true}}
    else if(/^\/api\/banks\/[^/]+$/.test(p))data=banks.find(b=>p.endsWith(b.bank_id))||banks[0]
    else if(p.includes('/stats'))data={total_nodes:0,total_units:0,total_links:0,total_documents:0,total_entities:0,total_observations:0,nodes_by_fact_type:{world:0,experience:0,observation:0},links_by_link_type:{},pending_consolidation:0,operations_by_status:{}}
    else if(p.includes('/graph'))data={nodes:[],edges:[],table_rows:[],total_units:0}
    else if(p.includes('/config'))data={config:{},overrides:{}}
    return route.fulfill({json:data})
   }
   return route.continue()
  })
  const page=await context.newPage();page.setDefaultTimeout(10000);page.on('pageerror',e=>errors.push(String(e)))
  if(process.env.HS_LIVE_READONLY)page.on('response',async response=>{if(new URL(response.url()).pathname==='/api/local-llm')liveSummary=await response.json()})
  const choose=(name,value)=>page.getByLabel(name+'模型',{exact:true}).selectOption(value)
  const save=()=>page.getByRole('button',{name:'保存设置',exact:true}).click()
  async function home(reload=false){
   await page.goto(base+'/dashboard',{waitUntil:'networkidle'});if(reload)await page.reload({waitUntil:'networkidle'})
   await page.getByRole('button',{name:'LLM 设置',exact:true}).filter({visible:true}).click()
   try{await page.getByLabel('记忆提取模型',{exact:true}).waitFor()}catch(e){console.error('Page errors',errors,'Dialog text',await page.locator('[data-hs-llm-settings]').innerText());throw e}
   assert.equal(await page.locator('.hl-purpose').count(),4)
   assert.equal(await page.getByRole('button',{name:'保存设置',exact:true}).count(),1)
   assert.equal(await page.getByText(/请进入具体项目/).count(),0)
  }
  async function checkLayout(){
   const box=await page.locator('.hl-shell').boundingBox();assert(box.x>=0&&box.width<=1600)
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>window.innerWidth),false)
   assert(await page.locator('.hl-footer').isVisible())
  }
  await home();await checkLayout();assert.equal(writes.length,0)
  if(process.env.HS_LIVE_READONLY){
   assert(liveSummary.runtime_ready)
   for(const [name,scope]of [['记忆提取','retain'],['心智模型','mental'],['反思','reflect']])assert.equal(await page.getByLabel(name+'模型',{exact:true}).inputValue(),liveSummary.selection[scope])
   assert.equal(await page.getByLabel('Codex 个人偏好模型',{exact:true}).inputValue(),liveSummary.preferences)
   if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT})
   await page.getByRole('button',{name:'添加模型',exact:true}).click()
   const form=page.getByRole('dialog',{name:'添加模型',exact:true})
   await form.getByRole('combobox',{name:'模型名称',exact:true}).waitFor()
   assert(await form.getByRole('button',{name:'获取模型列表',exact:true}).isDisabled())
   assert.equal(await form.getByLabel('API Key',{exact:true}).inputValue(),'')
   if(process.env.HS_SCREENSHOT)await form.screenshot({path:process.env.HS_SCREENSHOT.replace('.png','-form.png')})
   await form.getByRole('button',{name:'取消',exact:true}).click()
  }else{
   await choose('记忆提取','synthetic-one');await choose('心智模型','synthetic-two');await choose('反思','synthetic-one');await choose('Codex 个人偏好','synthetic-two')
   assert.equal(writes.length,0);await page.getByText('有 4 项更改尚未保存',{exact:true}).waitFor()
   await page.getByRole('button',{name:'关闭模型设置',exact:true}).click();await page.getByRole('dialog',{name:'确认放弃更改',exact:true}).waitFor()
   await page.getByRole('button',{name:'继续编辑',exact:true}).click();await save()
   await page.getByText('全局设置已保存，所有项目的后续调用均会使用新选择。',{exact:true}).waitFor()
   assert.equal(writes.length,1);assert.equal(writes[0].action,'save_all')
   await page.getByRole('button',{name:'测试连接',exact:true}).click();await page.getByText('连接成功 · 12 ms',{exact:true}).waitFor()
   await choose('心智模型','__add__');const form=page.getByRole('dialog',{name:'添加模型',exact:true})
   assert(await form.getByRole('button',{name:'获取模型列表',exact:true}).isDisabled())
   await form.getByLabel('接口基础地址',{exact:true}).fill('https://example.invalid/v1');await form.getByLabel('API Key',{exact:true}).fill('SYNTHETIC_SECRET')
   const beforeDiscovery=writes.length
   discoveryMode='unsupported';await form.getByRole('button',{name:'获取模型列表',exact:true}).click()
   await form.getByText('上游未提供兼容的模型列表接口，可继续手动填写模型名称。',{exact:true}).waitFor()
   assert.equal(await form.getByLabel('API Key',{exact:true}).inputValue(),'SYNTHETIC_SECRET')
   discoveryMode='auth';await form.getByRole('button',{name:'获取模型列表',exact:true}).click()
   await form.getByText('认证失败，请检查 API Key 和模型使用权限。',{exact:true}).waitFor()
   discoveryMode='empty';await form.getByRole('button',{name:'获取模型列表',exact:true}).click()
   await form.getByText('上游返回空列表，可手动填写模型名称。',{exact:true}).waitFor()
   await form.getByLabel('API Key',{exact:true}).fill('SYNTHETIC_CHANGED')
   assert.equal(await form.getByText(/上游返回空列表/).count(),0)
   await form.getByLabel('API Key',{exact:true}).fill('SYNTHETIC_SECRET')
   discoveryMode='success';await form.getByRole('button',{name:'获取模型列表',exact:true}).click()
   assert(await form.getByLabel('API Key',{exact:true}).isDisabled())
   await form.getByText('已获取 102 个模型，可搜索选择。',{exact:true}).waitFor()
   assert.equal(await form.getByRole('combobox',{name:'模型名称',exact:true}).evaluate(el=>Math.abs(el.getBoundingClientRect().width-el.parentElement.getBoundingClientRect().width)<2),true)
   if(process.env.HS_SCREENSHOT)await form.screenshot({path:process.env.HS_SCREENSHOT.replace('.png','-picker.png')})
   assert.equal(await form.getByRole('option').count(),84) // Four credential options plus first 80 models.
   assert.equal(writes.length,beforeDiscovery)
   const model=form.getByRole('combobox',{name:'模型名称',exact:true})
   await model.fill('synthetic-cus');await model.press('ArrowDown');await model.press('Enter')
   assert.equal(await model.inputValue(),'synthetic-custom')
   assert.equal(await form.getByLabel('显示名称',{exact:true}).inputValue(),'synthetic-custom')
   assert.equal(await form.getByRole('listbox',{name:'上游模型'}).count(),0)
   await form.getByRole('button',{name:'展开模型列表',exact:true}).click()
   await form.getByRole('option',{name:'alpha-model',exact:true}).click()
   assert.equal(await model.inputValue(),'alpha-model')
   await form.getByLabel('显示名称',{exact:true}).fill('合成自定义模型')
   await model.fill('synthetic-custom');await model.press('ArrowDown');await model.press('Enter')
   assert.equal(await form.getByLabel('显示名称',{exact:true}).inputValue(),'合成自定义模型')
   await form.getByLabel('接口基础地址',{exact:true}).fill('https://example.invalid/another/v1')
   assert.equal(await form.getByText(/已获取 102/).count(),0)
   assert.equal(await form.getByRole('listbox',{name:'上游模型'}).count(),0)
   await model.fill('manual-only-model');assert.equal(await model.inputValue(),'manual-only-model')
   await model.fill('synthetic-custom')
   assert.equal(discoveries.length,4)
   await form.getByRole('button',{name:'添加模型',exact:true}).click();await form.getByText('密钥无法保存或读取，请检查后重试。',{exact:true}).waitFor()
   assert.equal(await form.getByLabel('API Key',{exact:true}).inputValue(),'SYNTHETIC_SECRET')
   if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT.replace('.png','-add.png')})
   await form.getByRole('button',{name:'添加模型',exact:true}).click();await page.getByText('模型已添加并选用于心智模型，点击「保存设置」后生效。',{exact:true}).waitFor()
   assert.equal(await page.getByLabel('心智模型模型',{exact:true}).inputValue(),'custom-synthetic');assert.equal(globalSelection.mental,'synthetic-two')
   await save();await page.getByText('所有更改已保存',{exact:true}).waitFor();assert.equal(globalSelection.mental,'custom-synthetic')
   await choose('记忆提取','default');conflictNext=true;await save();await page.getByText(/配置已在其他页面更新/).waitFor()
   assert.equal(globalSelection.retain,'synthetic-one');assert.equal(await page.getByLabel('记忆提取模型',{exact:true}).inputValue(),'default')
   await page.getByRole('button',{name:'重新加载',exact:true}).click();await page.getByRole('button',{name:'放弃更改',exact:true}).click()
   await page.getByText('所有更改已保存',{exact:true}).waitFor()
   await choose('记忆提取','default');await choose('Codex 个人偏好','default');await save();await page.getByText('所有更改已保存',{exact:true}).waitFor()
   assert.equal(globalSelection.retain,'default');assert.equal(preferences,'default')
   if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT})
  }
  await page.getByRole('button',{name:'关闭模型设置',exact:true}).click()
  for(const bank of ['codex-demo','dsh-next','future-project']){
   await page.goto(base+'/banks/'+bank,{waitUntil:'networkidle'})
   assert.equal(await page.getByRole('button',{name:'LLM 设置',exact:true}).filter({visible:true}).count(),0)
  }
  await home(true);await checkLayout()
  await page.keyboard.press('Shift+Tab')
  assert.equal(await page.locator('[role=dialog]').evaluate(el=>el.contains(document.activeElement)),true)
  await page.keyboard.press('Escape');assert.equal(await page.locator('.hl-shell').count(),0)
  assert.equal(await page.getByRole('button',{name:'LLM 设置',exact:true}).filter({visible:true}).evaluate(el=>el===document.activeElement),true)
  await page.getByRole('button',{name:'LLM 设置',exact:true}).filter({visible:true}).click()
  await page.getByLabel('记忆提取模型',{exact:true}).waitFor()
  await page.setViewportSize({width:1366,height:768});await checkLayout()
  await page.evaluate(()=>document.documentElement.classList.add('dark'))
  if(process.env.HS_SCREENSHOT)await page.screenshot({path:process.env.HS_SCREENSHOT.replace('.png','-dark.png')})
  assert.deepEqual(errors,[]);assert.deepEqual(external,[])
  console.log('PASS global settings and model-name discovery, search, keyboard/mouse selection, invalidation, manual fallback, retry, desktop layout and dark theme'+(process.env.HS_LIVE_READONLY?' (installed UI with read-only settings)':''))
  await context.close()
 }finally{await browser.close()}
}
main().catch(e=>{console.error(e);process.exitCode=1})
