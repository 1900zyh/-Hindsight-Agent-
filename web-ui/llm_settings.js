// Model selection is scoped explicitly. Rendering never writes model settings.
function HsLlmSettings({React,jsx}){
  const h=React.createElement,[open,setOpen]=React.useState(false),[data,setData]=React.useState(null),
    [busy,setBusy]=React.useState(false),[message,setMessage]=React.useState(''),[advanced,setAdvanced]=React.useState(false),
    [draft,setDraft]=React.useState({label:'',model:'',base_url:'https://api.siliconflow.cn/v1',credential:'silicon',api_key:'',thinking:false}),
    [selection,setSelection]=React.useState({}),[preference,setPreference]=React.useState('default'),[mounted,setMounted]=React.useState(false)
  const path=typeof window==='undefined'?'':window.location.pathname,match=path.match(/\/banks\/([^/]+)/),
    bank=match?decodeURIComponent(match[1]):null,isProject=bank&&!['personal-preferences','personal-preferences-dsh'].includes(bank)
  const errors={credential:'模型凭据未配置或不可读取，请添加模型并填写对应密钥。',conflict:'设置已被其他页面更新，请重新打开后保存。',
    invalid:'请检查模型名称、接口地址和凭据选项。复用凭据时接口地址必须与原供应商一致。',
    auth:'供应商拒绝了凭据，请检查密钥和模型权限。',rate_limit:'供应商正在限流，请稍后重试。',
    model_error:'模型调用失败，请检查模型名称、接口兼容性或网络。',busy:'另一项操作正在进行，请稍后再试。',
    timeout:'请求超时，请刷新状态核对结果。',csrf:'页面已过期，请刷新页面后重试。',unavailable:'本机模型设置暂不可用，请稍后重试。'}
  async function request(body){
    if(busy)return
    setBusy(true);setMessage('')
    try{
      const response=await fetch('/api/local-llm',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json',
        'X-Llm-Client':'dashboard-v1',...(data?.csrf?{'X-Llm-Csrf':data.csrf}:{})},body:JSON.stringify({...body,bank})})
      const result=await response.json()
      if(!response.ok||!result.ok)throw new Error(result.error||'unavailable')
      if(body.action==='test')setMessage('连接成功，耗时 '+result.elapsed_ms+' 毫秒。此测试只验证接口响应，未写入记忆。')
      else{
        setData(result);setSelection(result.selection);setPreference(result.preferences)
        if(body.action==='save')setMessage('已保存，后续模型调用使用新设置。进行中的调用继续完成。')
        if(body.action==='add'){setDraft({...draft,label:'',model:'',api_key:''});setAdvanced(false);setMessage('模型已添加，请在需要的用途下选择并保存。')}
      }
    }catch(error){setMessage(errors[error.message]||'操作未确认完成，请刷新状态核对后重试。')}finally{setBusy(false)}
  }
  React.useEffect(()=>{if(open){setData(null);setMessage('');request({action:'summary'})}},[open,bank])
  React.useEffect(()=>setMounted(true),[])
  React.useEffect(()=>{if(!open)return;const close=e=>{if(e.key==='Escape'&&!busy)setOpen(false)};window.addEventListener('keydown',close);return()=>window.removeEventListener('keydown',close)},[open,busy])
  const style={fontSize:14,lineHeight:1.6},input={width:'100%',padding:'8px 10px',border:'1px solid #b7c5d8',borderRadius:7,background:'var(--background,white)',color:'var(--foreground,#182337)'},
    buttonStyle={padding:'7px 13px',border:'1px solid #a9bad0',borderRadius:7,cursor:busy?'wait':'pointer'},
    button=(text,onClick,disabled=false)=>h('button',{type:'button',style:buttonStyle,disabled:busy||disabled,onClick},text)
  function row(scope,title,note){
    const value=scope==='preferences'?preference:selection[scope]||'default',changed=value!==(scope==='preferences'?data.preferences:data.selection[scope])
    return h('section',{key:scope,style:{border:'1px solid #d6dfeb',borderRadius:10,padding:15,marginBottom:12}},
      h('h3',{style:{fontSize:16,fontWeight:650,margin:0}},title),h('p',{style:{margin:'4px 0 10px',opacity:.8}},note),
      h('div',{style:{display:'flex',gap:8}},h('select',{'aria-label':title+'模型',style:{...input,flex:1},value,disabled:busy,onChange:e=>scope==='preferences'?setPreference(e.target.value):setSelection({...selection,[scope]:e.target.value})},
        h('option',{value:'default'},'沿用原配置 · '+data.defaults[scope]),...data.profiles.map(p=>h('option',{key:p.id,value:p.id,disabled:!p.ready},p.label+(p.ready?'':'（未配置凭据）')))),
        button('保存'+title,()=>request({action:'save',scope,profile:value,revision:data.revision}),!changed||scope!=='preferences'&&!data.runtime_ready)),
      h('p',{style:{margin:'8px 0 0',fontSize:12,opacity:.8}},'当前已保存 · '+((scope==='preferences'?data.preferences:data.selection[scope])==='default'?'沿用原配置':data.profiles.find(p=>p.id===(scope==='preferences'?data.preferences:data.selection[scope]))?.label||'未知模型')+'。选择“沿用原配置”并保存可恢复。'),
      value!=='default'?h('div',{style:{marginTop:8}},h('small',null,(data.profiles.find(p=>p.id===value)?.model||'')+' · '+(data.profiles.find(p=>p.id===value)?.base_url||'')),
        h('div',null,button('测试'+title+'连接',()=>request({action:'test',profile:value})),h('small',{style:{marginLeft:8}},'发送固定测试短句，可能产生少量费用。'))):null)
  }
  if(!mounted)return null
  return h(React.Fragment,null,button('LLM 设置',()=>setOpen(true)),open?h('div',{'data-hs-llm-settings':'',style:{position:'fixed',inset:0,zIndex:10000,background:'#101c3266',display:'flex',justifyContent:'center',alignItems:'center',padding:24}},
    h('div',{role:'dialog','aria-modal':true,'aria-label':'LLM 设置',style:{...style,width:890,maxWidth:'95vw',maxHeight:'90vh',overflow:'auto',padding:24,borderRadius:16,background:'var(--background,#fff)',color:'var(--foreground,#172339)',boxShadow:'0 20px 80px #07172f55'}},
      h('div',{style:{display:'flex',justifyContent:'space-between',alignItems:'center'}},h('h2',{style:{fontSize:23,fontWeight:700}},'LLM 设置'),button('关闭',()=>{setOpen(false);setDraft({...draft,api_key:''})})),
      h('p',null,'按用途独立选择模型。保存后用于后续调用，已有记忆不变，已发出的调用继续完成。'),
      h('p',{style:{fontSize:12,opacity:.8}},'显式选择的模型单次输出上限为 4096 tokens，沿用原配置时保持原上限。'),
      h('p',{role:'status','aria-live':'polite',style:{minHeight:25,color:'#2563a6'}},busy?'处理中…':message),
      data?h(React.Fragment,null,
        !data.runtime_ready?h('p',{role:'alert'},'项目模型切换尚未加载，需要完成本机服务安装并重启一次。个人偏好按独立模块生效。'):null,
        isProject?h(React.Fragment,null,h('p',null,'以下三项仅影响当前项目 · '+bank),row('retain','记忆提取','用于当前项目的新事实提取，选择模型后替代该项目原有的提取主备路由。'),
          row('mental','心智模型','用于当前项目的心智模型生成、完整刷新和增量刷新。'),row('reflect','反思','用于当前项目的反思与问答归纳。')):
          h('p',null,'请进入具体项目页面，设置该项目的记忆提取、心智模型和反思模型。'),
        row('preferences','Codex 个人偏好','跨 Codex 项目生效。仅更换偏好提取模型，保留学习规则、已有偏好和 DSH 配置。'),
        h('div',{style:{display:'flex',gap:8}},button('刷新状态',()=>request({action:'summary'})),button(advanced?'收起添加模型':'添加模型',()=>setAdvanced(!advanced))),
        advanced?h('form',{onSubmit:e=>{e.preventDefault();request({action:'add',revision:data.revision,spec:draft})},style:{marginTop:16,padding:16,border:'1px solid #cbd5e1',borderRadius:10}},
          h('h3',{style:{fontWeight:650}},'添加 OpenAI 兼容模型'),h('p',null,'支持兼容 Chat Completions 的远程服务和本机接口。密钥存入 Windows 凭据管理器，页面不会回显。显式选择模型时单次输出上限为 4096 tokens，沿用原配置时保持原上限。'),
          ...[['label','显示名称'],['model','模型名称'],['base_url','接口基础地址']].map(([key,label])=>h('label',{key,style:{display:'block',marginBottom:10}},label,h('input',{required:true,style:input,value:draft[key],onChange:e=>setDraft({...draft,[key]:e.target.value})}))),
          h('label',null,'凭据来源',h('select',{'aria-label':'凭据来源',style:input,value:draft.credential,onChange:e=>setDraft({...draft,credential:e.target.value,api_key:''})},
            ...[['silicon','复用硅基流动凭据，仅限原接口'],['zhipu','复用智谱凭据，仅限原接口'],['new','提供新 API Key'],['none','本机接口，无密钥']].map(([value,label])=>h('option',{key:value,value},label)))),
          draft.credential==='new'?h('label',null,'API Key',h('input',{required:true,type:'password',autoComplete:'new-password',style:input,value:draft.api_key,onChange:e=>setDraft({...draft,api_key:e.target.value})})):null,
          h('label',{style:{display:'block',margin:'12px 0'}},h('input',{type:'checkbox',checked:draft.thinking,onChange:e=>setDraft({...draft,thinking:e.target.checked})}),' 发送 thinking.type=disabled（仅在供应商支持时启用）'),
          h('button',{type:'submit',disabled:busy,style:buttonStyle},'添加并保存模型')):null):!busy?button('重试加载',()=>request({action:'summary'})):null)):null)
}
if(typeof module!=='undefined'&&module.exports)module.exports={HsLlmSettings}
