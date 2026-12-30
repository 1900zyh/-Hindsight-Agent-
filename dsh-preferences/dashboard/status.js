// Only mounted in the desktop DSH folder. This reads a sanitized snapshot,
// never the preference database, conversations, or the Hindsight memory API.
const hsEventNames = {prompt:'提问', stop:'回合结束', sync:'同步', load:'插件加载'};
const hsResultNames = {ok:'成功', skipped:'跳过', error:'失败'};
function hsSnapshot(raw, bridge) {
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const stamp = n => count(n) && n > 0 && n <= 8640000000000000;
  if (raw?.version !== 1 || raw.unavailable || typeof raw.enabled !== 'boolean' ||
      ![raw.active,raw.localOnly,raw.candidate,raw.pending].every(count) || raw.localOnly > raw.active ||
      !stamp(raw.updatedAt) || !Array.isArray(raw.recent) || raw.recent.length > 100) return null;
  const progress = raw.progress ?? [];
  if (!Array.isArray(progress) || !progress.every(n => count(n) && n <= 3)) return null;
  function entry(row) {
    if (!stamp(row?.at) || !count(row.ms) || typeof row.event !== 'string' ||
        typeof row.result !== 'string' || !Object.hasOwn(hsEventNames, row.event) ||
        !Object.hasOwn(hsResultNames, row.result) || typeof row.label !== 'string' ||
        !row.label.trim() || row.label.length > 80 || /[<>{}\\@\u0000-\u001f]/.test(row.label)) return null;
    const {at,event,result,label,ms} = row;
    return {at,event,result,label,ms};
  }
  const recent = raw.recent.slice(0, 20).map(entry);
  if (recent.some(row => !row)) return null;
  // Failures before Python starts cannot update the primary snapshot.
  const fallback = entry(bridge);
  if (fallback && fallback.at > (recent[0]?.at ?? 0)) {
    recent.unshift(fallback);
    if (recent.length > 20) recent.pop();
  }
  const {active,candidate,pending,localOnly,enabled,updatedAt} = raw;
  return {active,candidate,pending,localOnly,enabled,updatedAt,recent,
          best:candidate ? progress.reduce((best,n) => Math.max(best,n), 0) : 0};
}

function hsUseSnapshot() {
  const [data, setData] = t.useState(undefined);
  const [generation, refresh] = t.useState(0);
  t.useEffect(() => {
    if (!['127.0.0.1','localhost'].includes(location.hostname)) { setData(null); return; }
    let request, timer, disposed = false;
    async function read() {
      if (document.hidden || disposed || request) return;
      clearTimeout(timer);
      request = new AbortController();
      const deadline = setTimeout(() => request.abort(), 4000);
      async function snapshot(file) {
        const res = await fetch('/_next/static/dsh-preferences/' + file + '?t=' + Date.now(), {
          signal:request.signal, mode:'same-origin', credentials:'omit', cache:'no-store',
          redirect:'error', referrerPolicy:'no-referrer'
        });
        if (res.ok && +res.headers.get('content-length') <= 65536) {
          const text = await res.text();
          if (text.length <= 65536) return JSON.parse(text);
        }
      }
      const [summary, bridge] = await Promise.all([
        snapshot('status.json').catch(() => null), snapshot('bridge.json').catch(() => null)
      ]);
      clearTimeout(deadline);
      request = null;
      if (disposed) return;
      setData(hsSnapshot(summary, bridge));
      timer = setTimeout(read, 15000);
    }
    read();
    document.addEventListener('visibilitychange', read);
    return () => {
      disposed = true;
      document.removeEventListener('visibilitychange', read);
      clearTimeout(timer);
      request?.abort();
    };
  }, [generation]);
  return [data, () => refresh(n => n+1)];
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
.hs-dsh-panel .dsh-help { margin-left:auto; font-size:12px; }
.hs-dsh-panel .dsh-help b { font-weight:600; color:var(--foreground); }
.hs-dsh-panel .dsh-log { max-height:228px; overflow:auto; margin:12px 0 0; border-top:1px solid var(--dsh-line); }
.hs-dsh-panel .dsh-log li { display:grid; align-items:center; grid-template-columns:155px 90px 54px 1fr auto; gap:8px; padding:9px 0; }
.hs-dsh-panel .dsh-log li + li { border-top:1px solid var(--border); }
.hs-dsh-panel .dsh-log .dsh-label { color:var(--foreground); overflow-wrap:anywhere; }
`;
function hsDshPanel({bank,select}) {
  const [data,refresh] = hsUseSnapshot();
  const [expanded,toggle] = t.useState(false);
  const jsx = s.jsx;
  const date = ms => new Date(ms).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  const last = data?.recent[0];
  const state = !data ? '' : !data.enabled ? '已暂停' : last?.result === 'error' ? '最近一次失败' : '学习已开启';
  const metric = (key,title,count,hint) => s.jsxs('span',{'data-metric':key,children:[title+' ',
    jsx('b',{className:key==='pending' && count ? 'dsh-wait' : undefined,children:count}),
    hint && jsx('small',{children:' · '+hint})]});
  const description = !data ? (data===undefined ? '正在读取本机状态…' : '本机状态暂不可用，请检查 DSH 个人偏好管理器。') :
    last ? '最近事件  '+date(last.at)+' · '+hsEventNames[last.event]+' · '+hsResultNames[last.result]+' · '+last.label : '暂无运行记录';
  return s.jsxs('section',{className:'hs-dsh-panel','aria-label':'DSH 个人偏好与运行状态',children:[
    jsx('style',{children:hsPanelCSS}),
    hsPersonalCard(bank,select),
    s.jsxs('div',{className:'dsh-body',children:[
      data && s.jsxs('div',{className:'dsh-row dsh-metrics',children:[
        metric('active','已生效',data.active,data.localOnly ? '其中 '+data.localOnly+' 条仅本机' : ''),
        metric('candidate','候选',data.candidate,data.best ? (data.candidate>1?'最高进度 ':'进度 ')+data.best+'/3 个项目' : ''),
        metric('pending','待同步',data.pending),
        s.jsxs('span',{className:'dsh-help',children:['在开始菜单打开',jsx('b',{children:'「DSH 个人偏好」'}),'审核候选、管理偏好']})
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
