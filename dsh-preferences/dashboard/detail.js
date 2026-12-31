// Only the two explicit desktop profile routes mount this component. The host owns navigation.
const hsDetailCSS = `
.hs-preferences {
  --hp-blue:#2457d9; --hp-alt:#6847bc; --hp-green:#08786a; --hp-amber:#995307; --hp-red:#b92c43;
  --hp-line:var(--border); --hp-paper:var(--card); --hp-soft:color-mix(in srgb,var(--hp-blue) 5%,var(--hp-paper));
  color:var(--foreground); font-size:14px; line-height:1.55; font-variant-numeric:tabular-nums; padding:3px 0 28px;
}
.dark .hs-preferences {--hp-blue:#95b7ff;--hp-alt:#c9b5ff;--hp-green:#66e3ca;--hp-amber:#ffc578;--hp-red:#ffa0ad;}
.hs-preferences :is(button,input,textarea) {font:inherit; box-sizing:border-box;}
.hs-preferences button {cursor:pointer; transition:background .14s,border-color .14s;}
.hs-preferences button:disabled {cursor:default;opacity:.55;}
.hs-preferences :is(button,input,textarea):focus-visible {outline:3px solid color-mix(in srgb,var(--hp-blue) 34%,transparent);outline-offset:2px;}
.hs-preferences .hp-row {display:flex;align-items:center;gap:10px;flex-wrap:wrap;}
.hs-preferences .hp-between {justify-content:space-between;}
.hs-preferences .hp-note {font-size:13px;color:var(--muted-foreground);}
.hs-preferences h1 {font-size:27px;line-height:1.35;letter-spacing:-.5px;font-weight:700;}
.hs-preferences h2 {font-size:20px;line-height:1.35;font-weight:650;}
.hs-preferences .hp-action {display:inline-flex;align-items:center;justify-content:center;gap:7px;min-height:36px;padding:6px 13px;border-radius:9px;border:1px solid var(--hp-line);background:var(--hp-paper);font-size:13px;font-weight:560;white-space:nowrap;}
.hs-preferences .hp-action:hover:enabled {border-color:var(--hp-blue);background:var(--hp-soft);}
.hs-preferences .hp-action.hp-main {background:#2859dc;color:white;border-color:#2859dc;box-shadow:0 2px 4px #2757db1e;}
.hs-preferences .hp-action.hp-main:hover:enabled {background:#1847bf;}
.hs-preferences .hp-action.hp-plain {border-color:transparent;background:transparent;color:var(--hp-blue);padding-inline:8px;}
.hs-preferences .hp-action.hp-plain:hover:enabled {background:var(--hp-soft);border-color:transparent;}
.hs-preferences .hp-action.hp-danger {color:var(--hp-red);}
.hs-preferences .hp-action.hp-danger:hover:enabled {background:color-mix(in srgb,var(--hp-red) 7%,var(--hp-paper));border-color:transparent;}
.hs-preferences .hp-action.hp-remove {color:white;background:#b92c43;border-color:#b92c43;}
.hs-preferences .hp-action.hp-remove:hover:enabled {background:#9a1b33;border-color:#9a1b33;}
.hs-preferences .hp-badge {display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:550;padding:3px 9px;border-radius:7px;color:var(--hp-green);background:color-mix(in srgb,currentColor 8%,var(--hp-paper));}
.hs-preferences .hp-wait {color:var(--hp-amber);}
.hs-preferences .hp-scope {color:var(--hp-blue);max-width:100%;overflow-wrap:anywhere;}
.hs-preferences .hp-local {color:var(--hp-alt);}
.hs-preferences .hp-dot {display:inline-block;width:7px;height:7px;border-radius:50%;background:currentColor;}
.hs-preferences .hp-numbers {display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:22px 0 18px;}
.hs-preferences .hp-tile,.hs-preferences .hp-body {background:var(--hp-paper);border:1px solid var(--hp-line);border-radius:14px;box-shadow:var(--ui-elev,0 3px 12px #11387505);}
.hs-preferences .hp-tile {display:flex;gap:15px;padding:17px 19px;align-items:center;text-align:left;}
.hs-preferences .hp-symbol {display:inline-flex;align-items:center;justify-content:center;border-radius:12px;background:color-mix(in srgb,currentColor 9%,var(--hp-paper));width:46px;height:46px;flex-shrink:0;}
.hs-preferences .hp-value {display:flex;align-items:center;gap:10px;}
.hs-preferences .hp-value b {font-size:25px;line-height:1.2;font-weight:650;}
.hs-preferences .hp-body {overflow:hidden;}
.hs-preferences .hp-nav {padding:12px 20px;gap:10px;border-bottom:1px solid var(--hp-line);}
.hs-preferences .hp-tabs {display:flex;gap:4px;}
.hs-preferences .hp-tabs button {border:0;border-radius:8px;padding:8px 13px;color:var(--muted-foreground);font-size:14px;font-weight:550;display:inline-flex;align-items:center;gap:7px;}
.hs-preferences .hp-tabs button:is([aria-pressed=true],:hover) {background:var(--hp-soft);color:var(--hp-blue);}
.hs-preferences .hp-tabs button[aria-pressed=true] {background:color-mix(in srgb,var(--hp-blue) 10%,var(--hp-paper));}
.hs-preferences .hp-search {border-radius:9px;display:flex;align-items:center;padding:8px 12px;gap:8px;min-width:200px;max-width:280px;border:1px solid var(--hp-line);color:var(--muted-foreground);}
.hs-preferences .hp-search input {min-width:0;width:100%;color:var(--foreground);background:transparent;font-size:13px;outline:none;}
.hs-preferences .hp-search:focus-within {border-color:var(--hp-blue);}
.hs-preferences .hp-list {padding:0 21px;list-style:none;margin:0;}
.hs-preferences .hp-item {padding:18px 0 17px;display:flex;align-items:center;gap:22px;}
.hs-preferences .hp-item + .hp-item {border-top:1px solid var(--hp-line);}
.hs-preferences .hp-content {flex:1;min-width:0;overflow-wrap:anywhere;}
.hs-preferences .hp-content p {font-size:15px;line-height:1.6;font-weight:520;margin:7px 0 5px;white-space:pre-wrap;}
.hs-preferences .hp-progress {display:flex;gap:3px;}
.hs-preferences .hp-progress i {height:5px;width:19px;background:var(--hp-line);border-radius:4px;}
.hs-preferences .hp-progress i[data-hit=true] {background:#d89024;}
.hs-preferences .hp-end {background:var(--hp-soft);padding:12px 22px;color:var(--muted-foreground);font-size:13px;}
.hs-preferences .hp-blank {text-align:center;padding:50px 20px;color:var(--muted-foreground);}
.hs-preferences .hp-blank strong {display:block;color:var(--foreground);font-size:16px;margin-bottom:7px;}
.hs-preferences table {width:100%;border-collapse:collapse;font-size:13px;line-height:1.5;}
.hs-preferences :is(th,td) {text-align:left;padding:13px 18px;border-bottom:1px solid var(--hp-line);}
.hs-preferences th {font-weight:550;color:var(--muted-foreground);background:var(--hp-soft);}
.hs-preferences :is(th,td):last-child {text-align:right;}
.hs-preferences :is(th,td):not(:nth-child(4)) {white-space:nowrap;}
.hs-preferences .hp-msg {background:var(--hp-soft);padding:10px 15px;border-radius:9px;font-size:13px;margin-bottom:14px;color:var(--hp-green);}
.hs-preferences .hp-error {color:var(--hp-red);background:color-mix(in srgb,currentColor 6%,var(--hp-paper));}
.hs-preferences dialog {margin:auto;padding:24px;width:min(540px,90vw);max-height:90vh;overflow:auto;color:var(--foreground);border:1px solid var(--hp-line);border-radius:17px;background:var(--hp-paper);box-shadow:0 20px 80px #06163340;}
.hs-preferences dialog::backdrop {background:#0c193e61;backdrop-filter:blur(2px);}
.hs-preferences dialog label {display:block;font-weight:550;margin-top:17px;font-size:14px;}
.hs-preferences dialog :is(input[type=text],textarea) {display:block;margin:6px 0;width:100%;padding:10px 12px;border-radius:9px;color:var(--foreground);background:var(--hp-paper);border:1px solid var(--hp-line);font-weight:400;resize:vertical;}
.hs-preferences dialog input[type=checkbox] {width:16px;height:16px;margin-right:8px;vertical-align:-3px;accent-color:var(--hp-blue);}
.hs-preferences .hp-box {padding:14px;background:var(--hp-soft);border-radius:10px;overflow-wrap:anywhere;margin:13px 0;}
.hs-preferences .hp-buttons {display:flex;justify-content:flex-end;gap:9px;margin-top:24px;}
.hs-preferences .hp-extraction {margin:0 0 20px;}
`;

const hsShapes = {
  add:'M5 12h14M12 5v14', pause:'M8 5v14M16 5v14', play:'M7 4l12 8-12 8z',
  refresh:'M20 7v5h-5M4 17v-5h5M5 8a8 8 0 0 1 13-2l2 4M4 14l2 4a8 8 0 0 0 13-2',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0ZM15 15l6 6',
  check:'M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9ZM8 12l3 3 5-6',
  activity:'M3 12a9 9 0 1 0 2-6M3 3v5h5M12 7v5l3 2', edit:'M4 20l1-5L16 4a2 2 0 0 1 4 4L9 19zM14 6l4 4',
  candidate:'M5 4h14M5 20h14M7 4v2c0 3 3 5 5 6-2 1-5 3-5 6v2m10 0v-2c0-3-3-5-5-6 2-1 5-3 5-6V4',
  sync:'M4 12a8 8 0 0 1 14-5l2 3M20 5v5h-5M20 12a8 8 0 0 1-14 5l-2-3M4 19v-5h5',
  remove:'M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7m4-7v7',
};
function hsIcon(name, size=16) {
  return t.jsx('svg',{viewBox:'0 0 24 24',width:size,height:size,fill:'none',stroke:'currentColor',strokeWidth:1.8,
    strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true,children:t.jsx('path',{d:hsShapes[name]})});
}

function HsPreferences({bankId,onNavigate}) {
  const owner = bankId === 'personal-preferences' ? 'codex' : 'dsh';
  const title = owner === 'codex' ? 'Codex' : 'DSH';
  const h = s.createElement;
  const [payload,setPayload] = s.useState(null);
  const [tab,setTab] = s.useState('all');
  const [query,setQuery] = s.useState('');
  const [draft,setDraft] = s.useState(null);
  const [busy,setBusy] = s.useState('list');
  const [error,setError] = s.useState('');
  const [notice,setNotice] = s.useState('');
  const dialog = s.useRef(null);
  const inflight = s.useRef(null);
  const summary = payload?.summary;
  const items = payload?.items || [];
  const active = summary?.active || 0;
  const candidates = summary?.candidate || 0;
  const history = summary?.recent || [];
  const latest = history.find(r=>r.event==='prompt'||r.event==='stop') || history[0];
  const showLog = tab === 'activity';
  const writing = !!busy && busy!=='list';
  const isRemoval = draft?.action === 'remove';
  const isCandidate = draft?.status === 'candidate';
  const identity = row => ({id:row.id,version:row.version});
  const visible = items.filter(row => (tab==='all'||row.status===tab) &&
    (row.text+' '+row.scope).toLowerCase().includes(query.trim().toLowerCase()));
  const timer = s.useRef(null);

  async function request(command, background=false) {
    if (inflight.current?.writing || (background && inflight.current)) return;
    inflight.current?.controller.abort();
    const controller = new AbortController();
    const mutate = command.action!=='list';
    inflight.current = {controller,writing:mutate};
    if (!background) { setError(''); setNotice(''); setBusy(command.action); }
    const deadline = setTimeout(()=>controller.abort(),mutate?19000:8000);
    try {
      const result = await hsLocalRequest(owner,command,mutate ? payload?.csrf : null,controller.signal);
      if (inflight.current?.controller !== controller) return;
      setPayload(result);
      setError('');
      if (mutate) {
        if (command.action==='save') {
          setTab('all'); setQuery('');
          setNotice((isCandidate?'候选已确认。':'偏好已保存。') + (result.summary.pending?'仍有更改待同步。':''));
        }
        if (command.action==='remove') setNotice('已删除该条偏好，项目记录已保留。');
        if (command.action==='sync') setNotice(result.summary.pending?'仍有更改待同步，请稍后重试。':'同步完成。');
        if (command.action==='toggle') setNotice(result.summary.enabled?'学习和应用已恢复。':'已暂停学习和应用，原有偏好已保留。');
        setDraft(null);
      }
    } catch (err) {
      if (inflight.current?.controller === controller) {
        setError(controller.signal.aborted ? hsErrors.timeout : hsErrorText(err));
      }
    } finally {
      clearTimeout(deadline);
      if (inflight.current?.controller === controller) { inflight.current = null; setBusy(''); }
    }
  }
  s.useEffect(()=>{
    request({action:'list'});
    return ()=>{inflight.current?.controller.abort();inflight.current=null;};
  },[bankId]);
  s.useEffect(()=>{
    if (draft) { if (!dialog.current.open) dialog.current.showModal(); return; }
    const update = ()=>{ if (!document.hidden) request({action:'list'},true); };
    timer.current = setInterval(update,30000);
    document.addEventListener('visibilitychange',update);
    return ()=>{clearInterval(timer.current);document.removeEventListener('visibilitychange',update);};
  },[!!draft,bankId]);
  function edit(action,row) {
    if (inflight.current?.writing) return;
    inflight.current?.controller.abort(); inflight.current=null;
    setBusy(''); setError(''); setNotice('');
    setDraft({action,scope:'通用',text:'',localOnly:false,...row});
  }
  function cancel() { if (!writing) { setError(''); setDraft(null); } }
  function submit(e) {
    e.preventDefault();
    if (writing) return;
    if (isRemoval) request({action:'remove',...identity(draft)});
    else request({action:'save',...(draft.id ? identity(draft) : {}),scope:draft.scope.trim(),
      text:draft.text.trim(),localOnly:draft.localOnly});
  }
  function button(action,label,handler,style='',icon,disabled=false) {
    return h('button',{type:handler ? 'button':'submit',onClick:handler,'data-action':action,
      className:'hp-action '+style,disabled:writing||disabled},icon ? hsIcon(icon) : null,label);
  }
  const note = text=>h('span',{className:'hp-note'},text);
  const badge = (text,style='')=>h('span',{className:'hp-badge '+style},text);
  const metric = (icon,color,name,n,hint)=>h('div',{className:'hp-tile'},
    h('span',{className:'hp-symbol',style:{color:'var(--hp-'+color+')'}},hsIcon(icon,24)),
    h('div',null,h('div',{className:'hp-value'},h('b',null,n),h('strong',null,name)),note(hint)));
  const issue = error && h('p',{className:'hp-msg hp-error',role:'alert'},error);
  const toggle = (key,label)=>h('button',{type:'button','data-tab':key,'aria-pressed':tab===key,
    onClick:()=>{setTab(key);setQuery('');setNotice('');}},key==='activity'?hsIcon('activity'):null,label);
  const blank = (label,description)=>h('div',{className:'hp-blank'},h('strong',null,label),description);

  function rowView(row) {
    const waiting = row.status==='candidate';
    return h('li',{key:row.id,'data-pref-id':row.id,className:'hp-item'},
      h('div',{className:'hp-content'},
        h('div',{className:'hp-row'},badge(row.scope,'hp-scope'),
          waiting ? badge('待确认','hp-wait') : badge('已生效'),
          waiting ? h('span',{className:'hp-progress','aria-hidden':true},[0,1,2].map(n=>h('i',{key:n,'data-hit':row.projects>n}))) : null,
          waiting ? note(row.projects+'/3 个项目') : row.localOnly ? badge('仅本机','hp-local') :
            row.sync==='pending' ? badge('待同步','hp-wait') : note('已同步')),
        h('p',null,row.text),
        note([row.reason, row.manual?null:'识别分数 '+row.score,hsDate(row.version)].filter(Boolean).join('  ·  '))),
      h('div',{className:'hp-row'},
        waiting ? button('confirm','审核候选',()=>edit('confirm',row),'hp-main','check') :
          button('edit','编辑',()=>edit('edit',row),'hp-plain','edit'),
        button('remove','删除',()=>edit('remove',row),'hp-plain hp-danger','remove')));
  }
  function journal() {
    if (!history.length) return blank('暂无运行记录','下次处理提问或同步后，这里会显示时间和结果。');
    return h('table',{'data-pref-log':true},
      h('thead',null,h('tr',null,['时间','事件','结果','说明','耗时'].map(label=>h('th',{key:label},label)))),
      h('tbody',null,history.map((r,i)=>h('tr',{key:r.at+'-'+i},
        h('td',null,hsDate(r.at)),h('td',null,hsEventNames[r.event]),
        h('td',null,badge(hsResultNames[r.result],r.result==='error'?'hp-error':r.result==='skipped'?'hp-wait':'')),
        h('td',null,r.label),h('td',null,r.ms+' 毫秒')))));
  }
  function form() {
    if (!draft) return null;
    const heading = isRemoval?'删除这条偏好？':isCandidate?'审核候选':draft.id?'编辑偏好':'新增偏好';
    const label = isRemoval?'确认删除':isCandidate?'确认并保存':draft.id?'保存更改':'保存偏好';
    const valid = draft.scope.trim() && draft.text.trim() && !/[\r\n\t]/.test(draft.scope+draft.text);
    return h('dialog',{ref:dialog,'aria-labelledby':'hp-heading',onCancel:e=>{e.preventDefault();cancel();}},
      h('form',{onSubmit:submit,autoComplete:'off'},
        h('div',{className:'hp-row hp-between'},h('h2',{id:'hp-heading'},heading),badge(title+' 个人偏好','hp-scope')),
        isRemoval ? h('div',null,h('div',{className:'hp-box'},draft.text),
          note(isCandidate?'将移除这条候选及其项目计数。':draft.localOnly?'删除后将停止应用这条本机偏好。':
            '本地将停止应用，并从 Hindsight 撤下对应的偏好。项目原始记录会保留。')) :
          h('div',null,
            isCandidate && h('p',{className:'hp-box'},draft.reason+'。当前进度 '+draft.projects+'/3，确认后立即生效。'),
            h('label',null,'适用场景',h('input',{name:'scope',type:'text',required:true,maxLength:24,value:draft.scope,
              disabled:writing,onChange:e=>setDraft({...draft,scope:e.target.value})})),
            note('填写「通用」或具体场景。多个别名用 | 分隔，如「摄影|拍照」。'),
            h('label',null,h('div',{className:'hp-row hp-between'},'偏好内容',note(Array.from(draft.text).length+'/120')),
              h('textarea',{name:'text',rows:3,required:true,maxLength:120,value:draft.text,disabled:writing,
                placeholder:'例如，回答时先给结论，再列出具体步骤。',onChange:e=>setDraft({...draft,text:e.target.value})})),
            !valid && draft.text.includes('\n') && note('请用一行文字描述偏好。'),
            h('label',null,h('input',{name:'localOnly',type:'checkbox',checked:draft.localOnly,disabled:writing,
              onChange:e=>setDraft({...draft,localOnly:e.target.checked})}),'仅本机使用，不同步到 Hindsight'),
            h('div',{className:'hp-box hp-note'},draft.localOnly?
              '匹配时，这条偏好仍会进入 '+title+' 的模型上下文。若使用外部模型，模型服务商可能看到偏好内容。保存后，已同步的旧副本会排队撤下。':
              '保存后会向 Hindsight 同步偏好和场景，可能调用外部向量化服务。请勿填写凭据。')),
        issue,
        h('div',{className:'hp-buttons'},button('cancel','取消',cancel),
          button(isRemoval?'delete':'save',writing?'正在处理…':label,null,isRemoval?'hp-remove':'hp-main',null,!isRemoval&&!valid))));
  }
  return h('section',{className:'hs-preferences','data-owner':owner,'aria-label':title+' 个人偏好'},
    h('style',null,hsDetailCSS),
    h('div',{className:'hp-row hp-between'},
      h('div',null,
        h('div',{className:'hp-row'},h('h1',null,title+' 个人偏好'),
          summary && h('span',{className:'hp-badge '+(summary.enabled?'':'hp-wait')},h('i',{className:'hp-dot'}),summary.enabled?'学习已开启':'已暂停')),
        h('p',{className:'hp-note',style:{marginTop:5}},'仅在 '+title+' 项目间共享。候选可手动确认，或在三个不同项目中重复出现后生效。')),
      h('div',{className:'hp-row'},
        summary && button('toggle',summary.enabled?'暂停学习':'恢复学习',()=>request({action:'toggle',enabled:!summary.enabled}),'',summary.enabled?'pause':'play'),
        summary && button('sync',busy==='sync'?'同步中…':'立即同步',()=>request({action:'sync'}),'','sync'),
        summary && button('new','新增偏好',()=>edit('new'),'hp-main','add'))),
    summary && h('div',{className:'hp-numbers'},
      metric('check','green','已生效',active,summary.localOnly ? '其中 '+summary.localOnly+' 条仅本机使用' : '可在匹配的场景中应用'),
      metric('candidate','alt','候选',candidates,candidates ? '最高进度 '+Math.max(0,...summary.progress)+'/3 个项目' : '暂无待确认偏好'),
      metric('sync','blue','待同步',summary.pending,summary.pending?'含等待写入或撤下的更改':'没有排队中的更改')),
    h('div',{className:'hp-extraction'},h(HsManualExtract,{React:s,owner,
      onRefresh:()=>request({action:'list'}),onToggleHistory:()=>setTab(showLog?'all':'activity'),historyExpanded:showLog})),
    !draft && issue, notice && h('div',{className:'hp-msg',role:'status'},notice),
    !summary ? (!error && blank('正在读取本机偏好…','')) : h('div',{className:'hp-body'},
      h('div',{className:'hp-row hp-between hp-nav'},
        h('div',{className:'hp-tabs'},toggle('all','全部'),toggle('active','已生效 '+active),
          toggle('candidate','候选 '+candidates),toggle('activity','运行记录')),
        !showLog ? h('label',{className:'hp-search'},hsIcon('search'),h('input',{type:'search',placeholder:'搜索偏好或场景',
          'aria-label':'搜索偏好或场景',autoComplete:'off',value:query,onChange:e=>setQuery(e.target.value)})) : note('最近 20 条记录 · 不保存对话原文')),
      showLog ? journal() : visible.length ? h('ul',{className:'hp-list'},visible.map(rowView)) :
        query ? blank('没有匹配的偏好','请尝试其他关键词。') :
        tab==='candidate'?blank('暂无待确认的候选','自动学习识别出的候选会出现在这里。') :
        blank('还没有已生效的偏好',candidates?'切换到「候选」查看和确认，或直接新增偏好。':'点击「新增偏好」即可手动添加。'),
      h('div',{className:'hp-row hp-between hp-end'},
        h('span',null,latest ? '最近处理  '+hsDate(latest.at)+'  ·  '+hsEventNames[latest.event]+'  ·  '+latest.label : '暂无运行记录'),
        button('data','查看 Hindsight 记忆 →',()=>onNavigate('data'),'hp-plain'))),
    form());
}
