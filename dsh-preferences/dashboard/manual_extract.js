// Preference extraction UI. Rendering never starts or retries a task.
const hsExtractLabels=Object.freeze({idle:'尚未开始提取',checking:'正在检查项目记忆',extracting:'正在提取偏好',
  waiting:'等待重试',completed:'本次提取已完成',paused:'学习已暂停',error:'提取暂未完成',review:'有任务待审核'});
const hsExtractModes=Object.freeze({full:'全量提取',incremental:'增量提取'});
const hsRetryLabels=Object.freeze({rate_limited:'上游正在限流',auth_error:'模型认证失败',credential_error:'模型凭据不可用',
  timeout:'模型请求超时',transport_error:'网络连接异常',http_error:'上游响应异常',configuration_error:'模型配置异常',
  invalid_reply:'模型返回格式未通过校验',invalid_evidence:'来源证据未通过校验',truncated_reply:'模型返回内容不完整',
  lost_condition:'偏好适用条件未通过校验',invalid_comparison:'偏好比对结果未通过校验',comparison_stale:'偏好数据已变化',
  processing_error:'后台处理暂未完成',local_validation:'本地保存校验未通过'});
const hsReviewDetails=Object.freeze({evidence_not_exact:'证据引用无法逐字匹配',source_mismatch:'来源编号不匹配',
  topic_invalid:'偏好类别格式无效',scope_invalid:'适用范围无效',text_invalid:'偏好正文未通过校验',
  explicit_invalid:'长期要求标记无效',action_invalid:'操作类型无效',evidence_invalid:'证据字段无效',
  retraction_invalid:'缺少撤回依据',correction_invalid:'缺少更正依据',action_not_explicit:'操作缺少明确依据',
  legacy_validation_failure:'历史记录多次未通过校验',local_only_required:'内容含路径或 @ 提及，需要人工确认仅本机保存',
  credentials_rejected:'内容涉及私人资料或凭据，需要人工调整',content_invalid:'内容或适用范围未通过本地保存校验'});
function hsExtractionValid(raw) {
  const count=value=>Number.isSafeInteger(value)&&value>=0;
  return raw&&raw.version===1&&Object.hasOwn(hsExtractLabels,raw.state)&&
    ['requestedAt','retryAt','total','pending','processed','newCandidates','newActive'].every(key=>count(raw[key]))&&
    raw.pending<=raw.total&&raw.processed<=raw.total&&['','scan_failed','worker_unavailable'].includes(raw.error)&&
    (raw.mode===undefined||Object.hasOwn(hsExtractModes,raw.mode))&&
    ['scanned','finishedAt','reviewCount'].every(key=>raw[key]===undefined||count(raw[key]));
}
function hsExtractionDate(stamp) {
  return Number.isSafeInteger(stamp)&&stamp>0?new Date(stamp).toLocaleString('zh-CN',{hour12:false}):'—';
}
function hsExtractionView(raw) {
  if(!hsExtractionValid(raw))return {title:'正在读取提取状态',description:'读取完成后将显示本次任务进度。',tone:'neutral',progress:null};
  let title=hsExtractLabels[raw.state],description='',tone='neutral';
  if(raw.state==='idle')description='选择提取范围后，点击“开始提取”。';
  if(raw.state==='checking')description='正在检查项目事实记忆，任务总数尚未确定。';
  if(raw.state==='extracting')description='后台正在处理任务，结果会自动更新。';
  if(raw.state==='waiting') {
    tone='warning';
    description=(hsRetryLabels[raw.retryReason]||'任务暂未完成，后台将按计划重试')+'。';
  }
  if(raw.state==='review') {tone='warning';description='自动处理已结束，未通过校验的任务仍保留在本机。';}
  if(raw.state==='completed') {
    tone='success';
    if(raw.total===0){title='检查完成，没有新增待提取内容';description='本次检查已结束，已有处理结果保持不变。';}
    else description='本轮自动处理已结束，新增偏好数量见下方统计。';
  }
  if(raw.state==='paused') {tone='warning';description='当前未自动学习。已有任务和偏好会继续保留。';}
  if(raw.state==='error') {tone='error';description='后台尚未提供具体失败原因，请查看运行记录。';}
  if(raw.error==='scan_failed'){tone='error';description='项目事实检查失败，请查看运行记录后按原模式重试。';}
  if(raw.error==='worker_unavailable'){tone='error';description='后台服务暂不可用，任务尚未完成，请查看运行记录。';}
  const progress=raw.total>0&&raw.state!=='checking'?Math.max(0,Math.min(100,raw.processed/raw.total*100)):null;
  return {title,description,tone,progress};
}
function hsExtractionText(raw) {
  if(!hsExtractionValid(raw))return '暂时无法读取提取进度';
  const view=hsExtractionView(raw);
  return (hsExtractModes[raw.mode]||hsExtractModes.incremental)+' · '+view.title+
    (raw.requestedAt?' · 本次 '+hsExtractionDate(raw.requestedAt):'')+
    ' · 已检查 '+(raw.scanned||0)+' · 待处理 '+raw.pending+' · 已处理 '+raw.processed+
    ' · 新增候选 '+raw.newCandidates+' · 生效 '+raw.newActive+' · 待审核 '+(raw.reviewCount||0);
}
function hsExtractionIcon(h,name) {
  const paths={play:'m8 5 11 7-11 7V5Z',refresh:'M20 7v5h-5M4 17v-5h5M5 8a8 8 0 0 1 13-2l2 4M4 14l2 4a8 8 0 0 0 13-2',
    history:'M3 3v5h5M3 8a9 9 0 1 1 0 8M12 7v5l3 2',check:'m6 12 4 4 8-8',
    clock:'M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0',warning:'M12 9v4M12 17h.01M10 4 2 18a1 1 0 0 0 1 2h18a1 1 0 0 0 1-2L14 4a2 2 0 0 0-4 0Z'};
  return h('svg',{className:'hx-icon',viewBox:'0 0 24 24',fill:'none',stroke:'currentColor',strokeWidth:1.8,
    strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},h('path',{d:paths[name]||paths.clock}));
}
function HsReviewTasks({React,owner,data,onChange}) {
  const h=React.createElement;
  const [busy,setBusy]=React.useState(''),[error,setError]=React.useState('');
  const pending=React.useRef(false),mounted=React.useRef(true),request=React.useRef(null);
  React.useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;request.current?.abort();};},[owner]);
  if(!['codex','dsh'].includes(owner)||!data?.reviewCount)return null;
  const items=Array.isArray(data.reviewItems)?data.reviewItems.filter(item=>item&&/^[a-f0-9]{64}$/.test(item.id)).slice(0,20):[];
  const canRetry=data.reviewRetryAllowed!==false;
  async function retry(id) {
    if(!canRetry||pending.current)return;
    pending.current=true;setBusy(id);setError('');
    const controller=new AbortController();request.current=controller;
    const timer=setTimeout(()=>controller.abort(),10000);
    try {
      const current=await hsLocalRequest(owner,{action:'summary'},null,controller.signal);
      if(!mounted.current)return;
      await hsLocalRequest(owner,{action:'review_retry',id},current.csrf,controller.signal);
      if(mounted.current)onChange();
    } catch(err) {if(mounted.current)setError(hsErrorText(err));}
    finally {clearTimeout(timer);pending.current=false;request.current=null;if(mounted.current)setBusy('');}
  }
  return h('details',{className:'hx-review','data-hs-review-tasks':'',key:owner},
    h('summary',{},'待审核任务',h('span',{className:'hx-review-count'},data.reviewCount+' 条')),
    h('div',{className:'hx-review-body'},
      h('p',{className:'hx-review-note'},'以下仅展示任务原因，不显示原话或敏感内容。'),
      items.length?h('ul',{className:'hx-review-list'},...items.map((item,index)=>h('li',{key:item.id,className:'hx-review-item'},
        h('div',{},h('p',{},'任务 '+(index+1)+' · '+(hsReviewDetails[item.detail]||'具体校验原因尚未提供')),
          h('small',{},(Number.isSafeInteger(item.entries)?item.entries+' 条候选 · ':'')+'任务保留在本机')),
        canRetry?h('button',{type:'button',className:'hx-button',disabled:!!busy||data.state==='paused',
          onClick:()=>retry(item.id),title:'仅重试此任务一次，不启动全量扫描。'},busy===item.id?'正在提交…':'重试该任务'):null))):
        h('p',{className:'hx-review-note'},'任务详情尚未提供，请查看运行记录。'),
      error?h('p',{className:'hx-fetch-error',role:'alert'},error):null));
}
function HsManualExtract({React,owner,onRefresh,onToggleHistory,historyExpanded=false}) {
  const h=React.createElement;
  const modeId=React.useId();
  const [data,setData]=React.useState(null),[busy,setBusy]=React.useState(false),[error,setError]=React.useState('');
  const [mode,setMode]=React.useState('full'),[receivedAt,setReceivedAt]=React.useState(0);
  const reference=React.useRef(null),requestRef=React.useRef(null),mounted=React.useRef(false),selected=React.useRef(false);
  async function load(action='summary') {
    const previous=requestRef.current;
    if(previous){if(action!=='extract'||previous.action==='extract')return;previous.controller.abort();}
    const controller=new AbortController(),request={controller,action};requestRef.current=request;
    const timer=setTimeout(()=>controller.abort(),10000);
    if(action==='extract'){setBusy(true);setError('');}
    try {
      const command=action==='extract'?{action,mode}:{action};
      const response=await hsLocalRequest(owner,command,action==='extract'?reference.current?.csrf:null,controller.signal);
      if(!mounted.current||requestRef.current!==request)return;
      const status=response.summary.extraction;
      if(!hsExtractionValid(status))throw new Error('unsupported');
      reference.current=response;setData(status);setError('');setReceivedAt(Date.now());
      if(action==='extract'||!selected.current){
        const active=['checking','extracting','waiting'].includes(status.state);
        setMode(active?(status.mode||'incremental'):(status.defaultMode||'full'));
        if(action==='extract')selected.current=false;
      }
    } catch(err){if(mounted.current&&requestRef.current===request)setError(
      err?.message==='extraction_busy'?'已有另一种模式的提取任务，请等待完成后再切换。':
      err?.message==='extraction_paused'?'学习已暂停，请先恢复学习。':hsErrorText(err));}
    finally{clearTimeout(timer);if(requestRef.current===request){requestRef.current=null;if(mounted.current)setBusy(false);}}
  }
  React.useEffect(()=>{
    setData(null);setError('');setMode('full');setReceivedAt(0);reference.current=null;selected.current=false;
    if(!['codex','dsh'].includes(owner))return;
    mounted.current=true;load();
    const timer=setInterval(()=>{if(!document.hidden)load();},3000);
    return()=>{mounted.current=false;clearInterval(timer);requestRef.current?.controller.abort();requestRef.current=null;};
  },[owner]);
  if(!['codex','dsh'].includes(owner))return null;
  const pending=data&&['checking','extracting','waiting'].includes(data.state),view=hsExtractionView(data);
  const title=busy?'正在提交'+hsExtractModes[mode]+'请求…':view.title;
  const stat=(key,label,value)=>h('div',{key,className:'hx-stat','data-hx-metric':key},
    h('span',{className:'hx-stat-label'},label),h('b',{className:'hx-stat-value','data-nonzero':Number(value)>0},value??'—'));
  const stamp=(label,value)=>h('span',{key:label},label,h('time',{dateTime:value?new Date(value).toISOString():undefined},hsExtractionDate(value)));
  return h('section',{'data-hs-manual-extract':'','data-owner':owner,className:'hs-extraction','data-tone':view.tone,
    'aria-label':(owner==='codex'?'Codex':'DSH')+' 偏好提取进度'},
    h('style',{},typeof hsExtractionCSS==='string'?hsExtractionCSS:''),
    h('div',{className:'hx-toolbar'},
      h('div',{className:'hx-actions'},
        h('div',{className:'hx-mode-control'},h('span',{className:'hx-label',id:modeId+'-label'},'提取范围'),
          h('div',{className:'hx-modes',role:'radiogroup',
            'aria-labelledby':modeId+'-label','aria-disabled':busy||!!pending},
            ...Object.entries(hsExtractModes).map(([value,label])=>h('label',{key:value,className:'hx-mode-option',
              title:value==='full'?'全量检查历史项目事实，成功处理且未变化的记录复用结果。':undefined},
              h('input',{type:'radio',className:'hx-mode-input',name:'hx-mode-'+modeId,value,
                checked:mode===value,disabled:busy||!!pending,
                onChange:event=>{if(event.target.checked){selected.current=true;setMode(value);}}}),
              h('span',{className:'hx-mode-name'},label))))),
        h('button',{type:'button',className:'hx-button hx-primary','data-start-extraction':'',
          'aria-busy':busy,disabled:busy||!!pending||!reference.current?.csrf||data?.state==='paused',onClick:()=>load('extract')},
          hsExtractionIcon(h,busy?'refresh':'play'),busy?'正在提交…':'开始提取')),
      h('div',{className:'hx-actions'},
        h('button',{type:'button',className:'hx-button hx-quiet','data-hx-refresh':'','data-action':'refresh',onClick:()=>{load();onRefresh?.();}},hsExtractionIcon(h,'refresh'),'刷新状态'),
        onToggleHistory?h('button',{type:'button',className:'hx-button hx-quiet','aria-expanded':historyExpanded,
          onClick:onToggleHistory},hsExtractionIcon(h,'history'),historyExpanded?'收起记录':'运行记录'):null)),
    h('div',{className:'hx-status-row',role:'status','aria-live':'polite'},
      h('span',{className:'hx-status-icon'},hsExtractionIcon(h,view.tone==='success'?'check':view.tone==='error'||view.tone==='warning'?'warning':'clock')),
      h('div',{className:'hx-status-copy'},h('div',{className:'hx-status-title'},h('strong',{},title),
        data?.requestedAt?h('span',{className:'hx-tag'},hsExtractModes[data.mode]||'增量提取'):null),
        h('p',{className:'hx-description'},busy?'请求提交后会自动显示处理状态。':view.description),
        data?.state==='waiting'&&data.retryAt?h('p',{className:'hx-description'},'预计重试 ',hsExtractionDate(data.retryAt)):null)),
    data&&(view.progress!==null||data.state==='checking')?h('div',{'data-hx-progress':''},
      h('div',{className:'hx-progress-label'},h('span',{},data.state==='checking'?'正在检查事实记忆':'任务处理进度'),
        h('span',{},data.state==='checking'?'总数确认中':data.processed+' / '+data.total+' 项任务')),
      h('div',{className:'hx-track',role:'progressbar','aria-label':'任务处理进度','aria-valuemin':0,'aria-valuemax':100,
        'aria-valuenow':view.progress===null?undefined:Math.round(view.progress),'aria-valuetext':data.state==='checking'?'正在检查，总数未确定':data.processed+' / '+data.total},
        h('span',{className:'hx-fill'+(view.progress===null?' hx-indeterminate':''),style:view.progress===null?undefined:{width:view.progress+'%'}}))):null,
    h('div',{className:'hx-stats'},stat('scanned','已检查事实',data?.scanned),stat('processed','已处理任务',data?.processed),
      stat('pending','待处理任务',data?.pending),stat('candidate','本次新增候选',data?.newCandidates),
      stat('active','本次新增生效',data?.newActive),stat('review','待审核任务',data?.reviewCount)),
    h('div',{className:'hx-times'},stamp('本次开始',data?.requestedAt),data?.finishedAt?stamp('本次完成',data.finishedAt):null,
      stamp('状态读取',receivedAt)),
    error?h('p',{role:'alert',className:'hx-fetch-error'},(data?'状态刷新未成功，当前显示上次读取结果。':'')+error):null,
    h(HsReviewTasks,{React,owner,data,onChange:()=>load()}));
}
if(typeof module!=='undefined'&&module.exports)module.exports={HsManualExtract,HsReviewTasks,hsExtractionValid,hsExtractionText,hsExtractionView,hsExtractLabels};
