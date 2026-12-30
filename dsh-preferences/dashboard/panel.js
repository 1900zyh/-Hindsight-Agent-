// The folder card uses counts and fixed diagnostics only. No candidate text is requested.
function hsReadSummary(owner) {
  const [data,setData] = t.useState(undefined);
  const [generation,refresh] = t.useState(0);
  t.useEffect(() => {
    let pending, timer, done = false;
    async function load() {
      if (document.hidden || done || pending) return;
      clearTimeout(timer);
      pending = new AbortController();
      const deadline = setTimeout(() => pending.abort(), 6000);
      try {
        const {summary} = await hsLocalRequest(owner,{action:'summary'},null,pending.signal);
        if (!done) setData({...summary,best:Math.max(0,...summary.progress)});
      } catch {
        if (!done) setData(null);
      } finally {
        clearTimeout(deadline);
        pending = null;
        if (!done) timer = setTimeout(load,15000);
      }
    }
    load();
    document.addEventListener('visibilitychange',load);
    return () => {
      done = true;
      clearTimeout(timer);
      pending?.abort();
      document.removeEventListener('visibilitychange',load);
    };
  },[owner,generation]);
  return [data,()=>refresh(value=>value+1)];
}

const hsPanelCSS = `
.hs-dsh-panel {
  --dsh-accent: #6246c6; --dsh-good: #087264; --dsh-warn: #9b5507; --dsh-bad: #b62e48;
  --dsh-line: color-mix(in srgb,var(--dsh-accent) 12%,var(--border));
  border: 1px solid var(--dsh-line); border-radius: 14px; background: var(--card);
  box-shadow: var(--ui-elev,none); font-size:13px; color:var(--muted-foreground);
  font-variant-numeric:tabular-nums;
}
.dark .hs-dsh-panel { --dsh-accent:#c3b6ff; --dsh-good:#5eead4; --dsh-warn:#fdba74; --dsh-bad:#fda4af; }
.hs-dsh-panel .hs-personal-card { margin:0; border:0; border-radius:13px 13px 0 0; box-shadow:none; }
.hs-dsh-panel .hs-personal-card:hover { background: var(--ui-hover); }
.hs-dsh-panel .hs-personal-count { font-size:13px; }
.hs-dsh-panel .hs-personal-count::before { content:'Hindsight · '; }
.hs-dsh-panel .dsh-row { display:flex; align-items:center; gap:8px 16px; flex-wrap:wrap; }
.hs-dsh-panel .dsh-body { border-top:1px solid var(--dsh-line); margin:0 20px; padding:13px 0; }
.hs-dsh-panel .dsh-metrics { column-gap:24px; margin-bottom:10px; }
.hs-dsh-panel [data-metric] b { margin-left:3px; font-size:18px; font-weight:650; color:var(--foreground); }
.hs-dsh-panel [data-metric] small { margin-left:5px; font-size:12px; }
.hs-dsh-panel .dsh-state { color:var(--dsh-good); font-weight:600; margin-right:1px; }
.hs-dsh-panel .dsh-state::before { content:''; display:inline-block; width:7px; height:7px; margin:0 7px 2px 1px; border-radius:50%; background:currentColor; }
.hs-dsh-panel [data-result=error] { color:var(--dsh-bad); }
.hs-dsh-panel [data-result=skipped], .hs-dsh-panel .dsh-metrics .dsh-wait { color:var(--dsh-warn); }
.hs-dsh-panel .dsh-last { flex:1; min-width:250px; overflow-wrap:anywhere; }
.hs-dsh-panel .dsh-action { font:inherit; font-weight:550; color:var(--dsh-accent); cursor:pointer; }
.hs-dsh-panel .dsh-action:is(:hover,:focus-visible) { text-decoration:underline; text-underline-offset:4px; }
.hs-dsh-panel .dsh-action:focus-visible { outline-offset:3px; }
.hs-dsh-panel .dsh-help { margin-left:auto; padding:4px 10px; border-radius:7px; background:color-mix(in srgb,var(--dsh-accent) 8%,transparent); font-size:13px; }

.hs-dsh-panel .dsh-log { max-height:228px; overflow:auto; margin:12px 0 0; border-top:1px solid var(--dsh-line); }
.hs-dsh-panel .dsh-log li { display:grid; align-items:center; grid-template-columns:155px 90px 54px 1fr auto; gap:8px; padding:9px 0; }
.hs-dsh-panel .dsh-log li + li { border-top:1px solid var(--border); }
.hs-dsh-panel .dsh-log .dsh-label { color:var(--foreground); overflow-wrap:anywhere; }
`;
function hsOverview({bank,select}) {
  const profile = hsById(bank.bank_id);
  const [data,refresh] = hsReadSummary(profile.owner);
  const [expanded,toggle] = t.useState(false);
  const jsx = s.jsx;
  const date = hsDate;
  const last = data?.recent[0];
  const state = !data ? '' : !data.enabled ? '已暂停' : last?.result === 'error' ? '最近一次失败' : '学习已开启';
  const metric = (key,title,count,hint) => s.jsxs('span',{'data-metric':key,children:[title+' ',
    jsx('b',{className:key==='pending' && count ? 'dsh-wait' : undefined,children:count}),
    hint && jsx('small',{children:' · '+hint})]});
  const description = !data ? (data===undefined ? '正在读取本机状态…' : '本机状态暂不可用，请检查本地服务。') :
    last ? '最近事件  '+date(last.at)+' · '+hsEventNames[last.event]+' · '+hsResultNames[last.result]+' · '+last.label : '暂无运行记录';
  return s.jsxs('section',{className:'hs-dsh-panel','aria-label':profile.title+'与运行状态','data-owner':profile.owner,children:[
    jsx('style',{children:hsPanelCSS}),
    hsPersonalCard(bank,select),
    s.jsxs('div',{className:'dsh-body',children:[
      data && s.jsxs('div',{className:'dsh-row dsh-metrics',children:[
        metric('active','已生效',data.active,data.localOnly ? '其中 '+data.localOnly+' 条仅本机' : ''),
        metric('candidate','候选',data.candidate,data.best ? (data.candidate>1?'最高进度 ':'进度 ')+data.best+'/3 个项目' : ''),
        metric('pending','待同步',data.pending),
        jsx('a',{className:'dsh-help dsh-action','data-open-prefs':profile.owner,href:'/banks/'+bank.bank_id, onClick:()=>hsRemember(profile.owner),children:'管理偏好'})
      ]}),
      s.jsxs('div',{className:'dsh-row',children:[
        data && jsx('span',{className:'dsh-state','data-result':!data.enabled?'skipped':last?.result==='error'?'error':'ok',children:state}),
        jsx('span',{className:'dsh-last',role:'status',title:data?'汇总更新时间 '+date(data.updatedAt):undefined,children:description}),
        jsx('button',{className:'dsh-action',type:'button',onClick:refresh,children:'刷新状态'}),
        last && jsx('button',{className:'dsh-action',type:'button','aria-expanded':expanded,'aria-controls':'hs-dsh-log',
          onClick:()=>toggle(!expanded),children:expanded?'收起记录':'运行记录'})
      ]}),
      last && jsx('ol',{id:'hs-dsh-log',hidden:!expanded,className:'dsh-log','aria-label':'最近运行记录',
        children:data.recent.map((row,i) => s.jsxs('li',{children:[
          jsx('time',{dateTime:new Date(row.at).toISOString(),children:date(row.at)}),
          jsx('span',{children:hsEventNames[row.event]}),
          jsx('span',{'data-result':row.result,children:hsResultNames[row.result]}),
          jsx('span',{className:'dsh-label',children:row.label}),
          jsx('span',{children:row.ms+' 毫秒'})
        ]},i))})
    ]})
  ]});
}
