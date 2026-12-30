// Desktop model management, available from the dashboard only.
function HsLlmSettings({React}) {
  const h=React.createElement, scopes=['retain','mental','reflect','preferences','dsh_preferences']
  const titles={retain:'记忆提取',mental:'心智模型',reflect:'反思',preferences:'Codex 个人偏好',dsh_preferences:'DSH 个人偏好'}
  const [mounted,setMounted]=React.useState(false),[open,setOpen]=React.useState(false),[data,setData]=React.useState(null)
  const [selection,setSelection]=React.useState({}),[busy,setBusy]=React.useState(''),[notice,setNotice]=React.useState(null)
  const [catalogId,setCatalogId]=React.useState(''),[testResult,setTestResult]=React.useState(null)
  const [cacheDraft,setCacheDraft]=React.useState({})
  const cacheNames={auto:'自动（已验证后启用显式）',implicit:'隐式缓存',explicit:'显式缓存（cache_control 兼容）',disabled:'不发送缓存参数'}
  const cacheDirty=Object.keys(cacheDraft).filter(id=>cacheDraft[id]!==((data?.profiles||[]).find(p=>p.id===id)?.cache_mode||'auto'))
  const [adding,setAdding]=React.useState(false),[addTarget,setAddTarget]=React.useState(null),[confirm,setConfirm]=React.useState(null)
  const empty=()=>({label:'',model:'',base_url:'',credential:'new',api_key:'',thinking:false})
  const [draft,setDraft]=React.useState(empty),[showKey,setShowKey]=React.useState(false),[formError,setFormError]=React.useState('')
  const [models,setModels]=React.useState(null),[modelsError,setModelsError]=React.useState(''),[modelMenu,setModelMenu]=React.useState(false),[modelIndex,setModelIndex]=React.useState(-1)
  const [modelFilter,setModelFilter]=React.useState('')
  const modelInput=React.useRef(null),listId=React.useId()
  const root=React.useRef(null),trigger=React.useRef(null),inFlight=React.useRef(false)
  const path=typeof window==='undefined'?'':window.location.pathname
  const isHome=/^\/(?:[a-z]{2}(?:-[A-Za-z]+)?\/)?(?:dashboard)?\/?$/.test(path)
  const saved=d=>({...d.selection,preferences:d.preferences,dsh_preferences:d.dsh_preferences||'default'})
  const dirty=data?scopes.filter(s=>selection[s]!==saved(data)[s]||(data.mixed_scopes||[]).includes(s)):[]
  const catalog=data?.profiles||[],view=catalog.find(p=>p.id===catalogId)||catalog[0]
  const errors={credential:'密钥无法保存或读取，请检查后重试。',conflict:'配置已在其他页面更新。请重新加载，再确认你的选择。',
    invalid:'请检查模型名称、基础地址和凭据来源。复用凭据时须使用对应供应商的原接口。',
    auth:'认证失败，请检查 API Key 和模型使用权限。',rate_limit:'供应商正在限流，请稍后重试。',
    model_error:'连接失败，请检查接口地址、模型名称或网络。',busy:'另一项操作正在进行，请稍后重试。',
    timeout:'请求超时。请重新加载状态，核对是否已经完成。',csrf:'页面会话已过期，请刷新主页后重试。',
    unavailable:'本机服务暂时不可用，请稍后重新加载。',storage:'本机配置无法读取，现有设置未被覆盖。',limit:'保存的模型数量已达上限。',
    models_unsupported:'上游未提供兼容的模型列表接口，可继续手动填写模型名称。',models_response:'上游返回的模型列表格式无法识别，可重试或手动填写模型名称。'}
  function icon(name,size=20) {
    const paths={tune:['M4 7h16M4 17h16M8 4v6M16 14v6'],layers:['m12 3 9 5-9 5-9-5 9-5Z','m3 12 9 5 9-5','m3 16 9 5 9-5'],
      extract:['M8 3H5a2 2 0 0 0-2 2v3M16 3h3a2 2 0 0 1 2 2v3M3 16v3a2 2 0 0 0 2 2h3M21 16v3a2 2 0 0 1-2 2h-3','M8 9h8M8 13h5M8 17h8'],
      chat:['M21 11.5a8.5 8.5 0 0 1-8.5 8.5H4l-2 2V11.5A8.5 8.5 0 0 1 10.5 3h2a8.5 8.5 0 0 1 8.5 8.5Z','M7 9h9M7 13h6'],
      user:['M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2','M20 8v6M17 11h6','M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z'],
      plus:['M12 5v14M5 12h14'],close:['m6 6 12 12M18 6 6 18'],check:['m5 12 4 4L19 6'],
      globe:['M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0Z','M3 12h18M12 3a18 18 0 0 1 0 18 18 18 0 0 1 0-18Z'],
      server:['M4 4h16v6H4zM4 14h16v6H4z','M7 7h.01M7 17h.01'],test:['m9 3 6 0M10 3v6l-6 10a1 1 0 0 0 1 2h14a1 1 0 0 0 1-2L14 9V3','M8 14h8']}
    return h('svg',{width:size,height:size,viewBox:'0 0 24 24',fill:'none',stroke:'currentColor',strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},...(paths[name]||paths.tune).map((d,i)=>h('path',{d,key:i})))
  }
  const button=(text,fn,kind='secondary',disabled=false,extra={})=>h('button',{type:'button',className:'hl-btn hl-'+kind,onClick:fn,disabled:!!busy||disabled,...extra},text)
  async function request(body) {
    if(busy||inFlight.current)return
    inFlight.current=true
    setBusy(body.action);setNotice(null);setFormError('')
    if(body.action==='test')setTestResult(null)
    try {
      const response=await fetch('/api/local-llm',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json',
        'X-Llm-Client':'dashboard-v1',...(data?.csrf?{'X-Llm-Csrf':data.csrf}:{})},body:JSON.stringify({...body,target:'global'})})
      const result=await response.json()
      if(!response.ok||!result.ok)throw new Error(result.error||'unavailable')
      if(body.action==='models'){
        setModels({items:result.models,hasMore:result.has_more});setModelsError('');setModelFilter('');setModelMenu(true);setModelIndex(-1)
      }
      else if(body.action==='test'&&body.kind==='cache'){
        setData(result)
        const test=result.cache_test
        const label={verified:'已验证显式缓存，自动模式可启用',unsupported:'显式缓存测试被接口拒绝，自动模式保留隐式缓存',unconfirmed:'尚未观察到完整的缓存创建与读取，自动模式保留隐式缓存'}[test.result]||'未确认缓存能力'
        setTestResult({id:body.profile,ok:test.result==='verified',text:label+' · 读取 '+test.cached_tokens+' · 创建 '+test.cache_created_tokens+' Token'})
      }
      else if(body.action==='test')setTestResult({id:body.profile,ok:true,text:'连接成功 · '+result.elapsed_ms+' ms'})
      else {
        setData(result)
        if(body.action==='summary')setCacheDraft({})
        if(body.action==='save'&&body.scope==='cache'){
          setCacheDraft(current=>{const next={...current};delete next[body.profile];return next})
          setNotice({ok:true,text:'该模型的缓存策略已保存，Codex 和 DSH 后续选用此模型时自动跟随。仅影响个人偏好比对。'})
        }
        if(body.action==='summary'||body.action==='save_all')setSelection(saved(result))
        if(!catalogId)setCatalogId(result.profiles[0]?.id||'')
        if(body.action==='save_all')setNotice({ok:true,text:'全局设置已保存，所有项目的后续调用均会使用新选择。'})
        if(body.action==='add') {
          const identity=result.added_profile||result.profiles.find(p=>!catalog.some(old=>old.id===p.id))?.id
          if(identity) {setCatalogId(identity);if(addTarget)setSelection(current=>({...current,[addTarget]:identity}))}
          setAdding(false);setDraft(empty());setShowKey(false)
          setNotice({ok:true,text:addTarget?'模型已添加并选用于'+titles[addTarget]+'，点击「保存设置」后生效。':'模型已添加到模型库，可以在左侧选择用途。'})
        }
      }
    } catch(error) {
      const text=errors[error.message]||'操作未确认完成，请重新加载状态后核对。'
      if(body.action==='models'){setModels(null);setModelsError(text);setModelMenu(false)}
      else if(body.action==='add')setFormError(text)
      else if(body.action==='test')setTestResult({id:body.profile,ok:false,text})
      else setNotice({ok:false,text})
    } finally {inFlight.current=false;setBusy('')}
  }
  function close() {if(busy)return;if(adding){cancelAdd();return}if(dirty.length||cacheDirty.length)setConfirm('close');else setOpen(false)}
  function cancelAdd() {if(busy)return;if(Object.values(draft).some(v=>typeof v==='string'&&v&&v!=='new'))setConfirm('form');else setAdding(false)}
  function startAdd(scope=null) {setAddTarget(scope);setAdding(true);setFormError('');setDraft(empty());setShowKey(false)}
  function reload() {if(dirty.length||cacheDirty.length)setConfirm('reload');else request({action:'summary'})}
  function discard() {const action=confirm;setConfirm(null);if(action==='form'){setDraft(empty());setAdding(false)}else if(action==='close')setOpen(false);else request({action:'summary'})}
  React.useEffect(()=>setMounted(true),[])
  React.useEffect(()=>{setModels(null);setModelsError('');setModelMenu(false);setModelIndex(-1)},[draft.base_url,draft.credential,draft.api_key])
  React.useEffect(()=>{if(!isHome)setOpen(false)},[isHome])
  React.useEffect(()=>{if(!open)return;setData(null);setSelection({});setNotice(null);setAdding(false);setDraft(empty());setConfirm(null);request({action:'summary'})},[open])
  React.useEffect(()=>{if(open)root.current?.querySelector('[data-hl-close]')?.focus();else trigger.current?.focus()},[open])
  React.useEffect(()=>{
    if(!open||(!adding&&!confirm))return
    const dialogs=root.current?.querySelectorAll('[role=dialog]'),active=dialogs?.[dialogs.length-1]
    active?.querySelector(confirm?'button':'input')?.focus()
  },[adding,confirm])
  React.useEffect(()=>{
    if(!open)return
    const previous=document.body.style.overflow;document.body.style.overflow='hidden'
    const key=e=>{
      if(e.key==='Escape'){e.preventDefault();if(modelMenu){setModelMenu(false);return}if(confirm)setConfirm(null);else close()}
      if(e.key==='Tab'){
        const dialogs=root.current?.querySelectorAll('[role=dialog]'),active=dialogs?.[dialogs.length-1]
        const nodes=[...(active?.querySelectorAll('button:not(:disabled),input:not(:disabled),select:not(:disabled),a[href]')||[])].filter(n=>n.getClientRects().length)
        if(!nodes.length)return
        if(e.shiftKey&&(document.activeElement===nodes[0]||!active.contains(document.activeElement))){e.preventDefault();nodes.at(-1).focus()}
        else if(!e.shiftKey&&(document.activeElement===nodes.at(-1)||!active.contains(document.activeElement))){e.preventDefault();nodes[0].focus()}
      }
    }
    document.addEventListener('keydown',key)
    return()=>{document.body.style.overflow=previous;document.removeEventListener('keydown',key)}
  },[open,dirty.length,cacheDirty.length,busy,adding,confirm,modelMenu])
  const matchingModels=(models?.items||[]).filter(id=>id.toLowerCase().includes(modelFilter.toLowerCase())),visibleModels=matchingModels.slice(0,80)
  function pickModel(id){modelInput.current?.focus();setDraft(current=>({...current,model:id,label:current.label||id.slice(0,80)}));setModelFilter('');setModelMenu(false);setModelIndex(-1)}
  function modelKey(e){
    if(e.key==='ArrowDown'||e.key==='ArrowUp'){
      e.preventDefault();setModelMenu(true);setModelIndex(index=>visibleModels.length?(e.key==='ArrowDown'?(index+1)%visibleModels.length:(index<=0?visibleModels.length-1:index-1)):-1)
    }else if(e.key==='Enter'&&modelMenu){
      e.preventDefault();if(visibleModels[modelIndex])pickModel(visibleModels[modelIndex])
    }else if(e.key==='Escape'&&modelMenu){e.preventDefault();e.stopPropagation();setModelMenu(false)}
  }
  React.useEffect(()=>{if(modelIndex>=0)document.getElementById(listId+'-'+modelIndex)?.scrollIntoView({block:'nearest'})},[modelIndex])
  React.useEffect(()=>{if(models&&adding)modelInput.current?.focus()},[models])
  function useRow(scope,description,color,graphic) {
    const changed=dirty.includes(scope),profile=catalog.find(p=>p.id===selection[scope]),mixed=(data.mixed_scopes||[]).includes(scope)
    return h('section',{className:'hl-purpose'+(changed?' hl-changed':''),key:scope},
      h('div',{className:'hl-purpose-head'},h('span',{className:'hl-icon '+color},icon(graphic)),h('div',{className:'hl-grow'},h('h4',null,titles[scope]),h('p',null,description)),
        h('span',{className:'hl-state'+(changed?' hl-pending':'')},changed?'待保存':h(React.Fragment,null,icon('check',12),'已生效'))),
      h('select',{'aria-label':titles[scope]+'模型',value:selection[scope]||'default',disabled:!!busy,onChange:e=>{if(e.target.value==='__add__')startAdd(scope);else setSelection({...selection,[scope]:e.target.value})}},
        h('option',{value:'default'},mixed?'旧项目设置存在差异，请统一选择':'沿用原配置'),
        ...catalog.map(p=>h('option',{key:p.id,value:p.id,disabled:!p.ready},p.label+(p.ready?'':'（凭据不可用）'))),h('option',{value:'__add__'},'＋ 添加新模型…')),
      h('div',{className:'hl-model-meta'},h('span',{title:profile?.model||data.defaults[scope]},profile?.model||data.defaults[scope]),
        profile?button('详情',()=>{setCatalogId(profile.id);setTestResult(null)},'link'):null),
      h('div',{className:'hl-purpose-scope'},icon(['preferences','dsh_preferences'].includes(scope)?'user':'globe',12),scope==='preferences'?'仅 Codex 跨项目共享':scope==='dsh_preferences'?'仅 DSH 跨项目共享':'全部项目统一生效'))
  }
  function field(name,label,placeholder,type='text') {return h('label',{className:'hl-field',key:name},h('span',null,label),h('input',{type,required:true,disabled:!!busy,value:draft[name],placeholder,maxLength:name==='label'?80:name==='model'?160:name==='api_key'?2000:500,autoComplete:name==='api_key'?'new-password':'off',onChange:e=>setDraft({...draft,[name]:e.target.value})}))}
  if(!mounted||!isHome)return null
  return h(React.Fragment,null,h('style',null,hsLlmCss),h('button',{type:'button',className:'hs-llm-trigger',ref:trigger,onClick:()=>setOpen(true)},icon('tune',17),'LLM 设置'),
    open?h('div',{className:'hs-llm',ref:root,'data-hs-llm-settings':''},h('div',{className:'hl-shell',role:'dialog','aria-modal':true,'aria-label':'LLM 全局设置'},
      h('header',{className:'hl-header'},h('div',{className:'hl-heading-icon'},icon('tune',24)),h('div',{className:'hl-grow'},h('div',{className:'hl-eyebrow'},'全局配置'),h('h2',null,'模型设置'),h('p',null,'统一管理每种用途的模型，覆盖所有现有项目和以后新增的项目。')),
        h('span',{className:'hl-global'},icon('globe',15),'全部项目'),button(icon('close'),close,'icon',false,{'aria-label':'关闭模型设置','data-hl-close':''})),
      notice?h('div',{className:'hl-notice'+(notice.ok?' hl-success':' hl-error'),role:notice.ok?'status':'alert'},notice.text):null,
      h('div',{className:'hl-content'},h('main',{className:'hl-main'},
        h('div',{className:'hl-section-heading'},h('div',null,h('h3',null,'按用途分配'),h('p',null,'项目模型全局生效，个人偏好独立配置。')),h('span',{className:'hl-count'},'4 项配置')),
        data?h(React.Fragment,null,!data.runtime_ready?h('div',{className:'hl-notice hl-error',role:'alert'},'全局路由尚未加载，安装完成后重启一次记忆服务即可启用。'):null,
          h('div',{className:'hl-purpose-grid'},useRow('retain','从新内容中提取并保存事实','hl-blue','extract'),useRow('mental','生成与刷新心智模型','hl-purple','layers'),useRow('reflect','基于记忆进行反思与问答归纳','hl-teal','chat'),
          useRow('preferences','提取长期工作偏好，保留已有学习规则','hl-amber','user'),useRow('dsh_preferences','增量提取 DSH 项目事实，独立核验和保存偏好','hl-amber','user')),
          h('div',{className:'hl-usage-note'},h('strong',null,'生效范围'),h('p',null,'项目模型覆盖全部 Codex、DSH 和其他项目，新增项目自动沿用。Codex 与 DSH 的个人偏好模型分别配置。'),
            h('p',null,'显式选择的模型单次输出上限为 4096 tokens，沿用原配置时保留原上限。'))):
          h('div',{'aria-label':'正在加载模型配置',className:'hl-skeleton'},...scopes.map(s=>h('div',{key:s})))),
        h('aside',{className:'hl-aside'},h('div',{className:'hl-catalog-heading'},h('h3',null,'模型库 ',h('span',null,catalog.length)),button(icon('plus',17),()=>startAdd(),'icon',!data,{'aria-label':'添加模型'})),
          h('p',{className:'hl-aside-sub'},'添加一次，可用于多种用途'),
          h('div',{className:'hl-catalog'},...catalog.map(p=>h('button',{type:'button',key:p.id,className:'hl-catalog-item'+(view?.id===p.id?' hl-catalog-selected':''),onClick:()=>{setCatalogId(p.id);setTestResult(null)}},
            h('span',{className:'hl-catalog-symbol'},icon('server',17)),h('span',{className:'hl-grow'},h('strong',null,p.label),h('small',{title:p.model},p.model)),h('i',{className:p.ready?'hl-dot':'hl-dot hl-dot-off',title:p.ready?'凭据已配置':'凭据不可用'})))),
          view?h('div',{className:'hl-model-detail'},h('div',{className:'hl-detail-label'},'模型详情'),h('strong',null,view.label),h('p',{className:'hl-detail-model'},view.model),
            h('div',{className:'hl-detail-label'},'接口基础地址'),h('p',{className:'hl-endpoint'},view.base_url),h('div',{className:'hl-credential-status'},h('i',{className:'hl-dot'+(view.ready?'':' hl-dot-off')}),view.ready?'凭据已配置 · 不会回显':'凭据不可用'),
            h('label',{className:'hl-detail-label',htmlFor:'hl-cache-'+listId},'缓存策略（个人偏好比对）'),
            h('select',{id:'hl-cache-'+listId,'aria-label':'当前模型缓存策略',value:cacheDraft[view.id]||view.cache_mode||'auto',disabled:!!busy,
              onChange:event=>setCacheDraft(current=>({...current,[view.id]:event.target.value})),
              style:{width:'100%',padding:'7px 8px',marginBottom:8,border:'1px solid currentColor',borderRadius:6,background:'var(--background,Canvas)',color:'inherit'}},
              ...Object.entries(cacheNames).map(([value,label])=>h('option',{key:value,value},label))),
            h('p',{className:'hl-test-hint'},'当前生效 '+(cacheNames[view.cache_effective]||'隐式缓存')+'。能力 '+({verified:'已验证',unsupported:'测试被拒绝',unconfirmed:'未确认',untested:'未测试'}[view.cache_capability]||'未测试')+'。'),
            button('保存缓存策略',()=>request({action:'save',scope:'cache',profile:view.id,cache_mode:cacheDraft[view.id]||view.cache_mode||'auto',revision:data.revision}),
              'secondary',!cacheDirty.includes(view.id)),
            button('测试缓存能力',()=>request({action:'test',kind:'cache',profile:view.id,revision:data.revision}),'secondary',!view.ready),
            h('p',{className:'hl-test-hint'},'此处测试 cache_control 兼容显式协议，隐式缓存无需通过测试。最多发送两次合成请求，可能产生费用。不读取真实偏好，也不启动提取。不发送参数无法强制关闭上游隐式缓存。'),
            button(h(React.Fragment,null,icon('test',16),busy==='test'?'测试中…':'测试连接'),()=>request({action:'test',profile:view.id}),'secondary',!view.ready),
            testResult?.id===view.id?h('p',{role:'status',className:'hl-test-result'+(testResult.ok?' hl-text-success':' hl-text-error')},testResult.text):null,
            h('p',{className:'hl-test-hint'},'发送固定测试短句，可能产生少量费用。')):null)),
      h('footer',{className:'hl-footer'},h('div',{className:'hl-footer-note'},h('strong',null,dirty.length||cacheDirty.length?'有 '+(dirty.length+cacheDirty.length)+' 项更改尚未保存':'所有更改已保存'),h('small',null,'保存后用于后续调用，已有记忆和已发出的调用保持原样。')),
        button('重新加载',reload,'secondary',busy==='summary'),button(busy==='save_all'?'保存中…':'保存设置',()=>request({action:'save_all',selection,revision:data.revision}),'primary',!data||!dirty.length||(!data.runtime_ready&&dirty.some(s=>!['preferences','dsh_preferences'].includes(s))))),
      adding?h('div',{className:'hl-overlay'},h('form',{className:'hl-form',role:'dialog','aria-modal':true,'aria-label':'添加模型',onSubmit:e=>{e.preventDefault();request({action:'add',revision:data.revision,spec:draft})}},
        h('div',{className:'hl-form-heading'},h('div',null,h('h3',null,'添加模型'),h('p',null,addTarget?'添加后将选用于「'+titles[addTarget]+'」，保存全局设置后生效。':'支持 OpenAI Chat Completions 兼容接口。')),button(icon('close'),cancelAdd,'icon',false,{'aria-label':'关闭添加模型'})),
        h('div',{className:'hl-form-body'},formError?h('div',{className:'hl-notice hl-error',role:'alert'},formError):null,
          field('base_url','接口基础地址','https://api.example.com/v1'),h('p',{className:'hl-field-hint'},'填写基础地址，系统会自动追加 /chat/completions。'),
          h('label',{className:'hl-field'},h('span',null,'凭据来源'),h('select',{'aria-label':'凭据来源',disabled:!!busy,value:draft.credential,onChange:e=>{const value=e.target.value;setDraft({...draft,credential:value,api_key:'',base_url:value==='silicon'?'https://api.siliconflow.cn/v1':value==='zhipu'?'https://open.bigmodel.cn/api/paas/v4':draft.base_url})}},
            ...[['new','提供新 API Key'],['silicon','复用硅基流动凭据'],['zhipu','复用智谱凭据'],['none','本机接口，无密钥']].map(([value,label])=>h('option',{key:value,value},label)))),
          draft.credential==='new'?h('div',{className:'hl-secret'},field('api_key','API Key','粘贴密钥，仅保存在本机',showKey?'text':'password'),button(showKey?'隐藏':'显示',()=>setShowKey(!showKey),'link',false,{'aria-label':showKey?'隐藏密钥':'显示密钥'})):null,
          h('div',{className:'hl-discover'},button(busy==='models'?'获取中…':models?'重新获取模型列表':'获取模型列表',()=>{setModelsError('');request({action:'models',connection:{base_url:draft.base_url,credential:draft.credential,api_key:draft.api_key}})},'secondary',!draft.base_url.trim()||(draft.credential==='new'&&!draft.api_key)),
            h('small',null,'使用上方地址和凭据查询，不会添加模型或更改设置。')),
          modelsError?h('div',{className:'hl-models-status hl-text-error',role:'alert'},modelsError):null,
          models?h('p',{className:'hl-models-status',role:'status'},models.items.length?'已获取 '+models.items.length+' 个模型，可搜索选择。'+(models.hasMore?'上游还有更多模型，可手动填写其他模型 ID。':''):'上游返回空列表，可手动填写模型名称。'):null,
          h('div',{className:'hl-model-picker'},h('label',{className:'hl-field',htmlFor:listId+'-input'},h('span',null,'模型名称')),
            h('div',{className:'hl-model-input'},h('input',{id:listId+'-input',ref:modelInput,type:'text',role:'combobox',required:true,disabled:!!busy,maxLength:160,autoComplete:'off',value:draft.model,
              placeholder:models?.items.length?'搜索并选择模型，或手动输入 ID':'获取列表后选择，或手动输入模型 ID','aria-expanded':modelMenu&&!!models,'aria-autocomplete':'list','aria-controls':models?listId:undefined,
              'aria-activedescendant':modelMenu&&modelIndex>=0?listId+'-'+modelIndex:undefined,onFocus:()=>{if(models)setModelMenu(true)},onBlur:()=>{setModelMenu(false);setModelIndex(-1)},
              onChange:e=>{setDraft({...draft,model:e.target.value});setModelFilter(e.target.value);setModelMenu(true);setModelIndex(-1)},onKeyDown:modelKey}),
              models?.items.length?button(modelMenu?'收起':'选择',()=>{setModelFilter('');setModelMenu(!modelMenu);modelInput.current?.focus()},'link',false,{'aria-label':'展开模型列表',onMouseDown:e=>e.preventDefault()}):null),
            modelMenu&&models?h('div',{className:'hl-model-options',role:'listbox',id:listId,'aria-label':'上游模型'},...visibleModels.map((id,i)=>h('div',{role:'option',tabIndex:-1,id:listId+'-'+i,key:id,'aria-selected':draft.model===id,className:i===modelIndex?'hl-model-active':'',onMouseDown:e=>e.preventDefault(),onClick:()=>pickModel(id)},id)),
              !visibleModels.length?h('p',null,'没有匹配项，可直接使用手动输入的模型 ID。'):null,
              matchingModels.length>80?h('p',null,'显示前 80 项，输入关键词可缩小范围。'):null):null),
          h('p',{className:'hl-field-hint hl-model-hint'},'列表由上游返回，具体调用权限与 Chat Completions 兼容性需另行确认。'),
          field('label','显示名称','例如 千问 Flash'),
          h('label',{className:'hl-checkbox'},h('input',{type:'checkbox',disabled:!!busy,checked:draft.thinking,onChange:e=>setDraft({...draft,thinking:e.target.checked})}),'关闭思考模式',h('small',null,'仅在供应商支持 thinking 参数时启用')),
          h('div',{className:'hl-security-note'},icon('check',15),'密钥写入 Windows 凭据管理器，页面与配置文件不会回显。')),
        h('div',{className:'hl-form-footer'},button('取消',cancelAdd),h('button',{type:'submit',className:'hl-btn hl-primary',disabled:!!busy},busy==='add'?'添加中…':'添加模型')))):null,
      confirm?h('div',{className:'hl-overlay'},h('div',{className:'hl-confirm',role:'dialog','aria-modal':true,'aria-label':'确认放弃更改'},h('h3',null,confirm==='form'?'放弃填写？':'放弃未保存的更改？'),
        h('p',null,'已生效的模型保持原样，当前未保存的内容将被丢弃。'),h('div',null,button('继续编辑',()=>setConfirm(null)),button('放弃更改',discard,'primary')))):null)):null)
}
if(typeof module!=='undefined'&&module.exports)module.exports={HsLlmSettings}
