// Owner-isolated full and incremental controls for the authenticated local API.
const hsExtractLabels=Object.freeze({idle:'尚未手动提取',checking:'正在检查',extracting:'正在提取',
  waiting:'等待重试',completed:'本次处理完成',paused:'学习已暂停',error:'提取未完成'});
const hsExtractModes=Object.freeze({full:'全量提取',incremental:'增量提取'});
function hsExtractionValid(raw) {
  const count=value=>Number.isSafeInteger(value)&&value>=0;
  return raw&&raw.version===1&&Object.hasOwn(hsExtractLabels,raw.state)&&
    ['requestedAt','retryAt','total','pending','processed','newCandidates','newActive'].every(key=>count(raw[key]))&&
    raw.pending<=raw.total&&raw.processed<=raw.total&&
    ['','scan_failed','worker_unavailable'].includes(raw.error)&&
    (raw.mode===undefined||Object.hasOwn(hsExtractModes,raw.mode))&&
    (raw.scanned===undefined||count(raw.scanned));
}
function hsExtractionText(raw) {
  if(!hsExtractionValid(raw))return '暂时无法读取提取进度';
  let label=hsExtractLabels[raw.state];
  if(raw.state==='completed'&&raw.total===0)label='检查完成，没有新增待提取内容';
  if(raw.error==='scan_failed')label='项目事实检查失败，可按原模式重试';
  if(raw.error==='worker_unavailable')label='后台暂不可用，可按原模式重试';
  if(raw.state==='waiting'&&raw.retryAt)label+='，预计 '+new Date(raw.retryAt).toLocaleTimeString('zh-CN',{hour12:false})+' 重试';
  const stamp=raw.requestedAt?' · 本次 '+new Date(raw.requestedAt).toLocaleString('zh-CN',{hour12:false}):'';
  return (hsExtractModes[raw.mode]||hsExtractModes.incremental)+' · '+label+stamp+
    ' · 已检查 '+(raw.scanned||0)+' · 待处理 '+raw.pending+' · 已处理 '+raw.processed+
    ' · 新增候选 '+raw.newCandidates+' · 生效 '+raw.newActive;
}
function HsManualExtract({React,owner}) {
  const h=React.createElement;
  const [data,setData]=React.useState(null),[busy,setBusy]=React.useState(false),[error,setError]=React.useState('');
  const [mode,setMode]=React.useState('full');
  const reference=React.useRef(null),requestRef=React.useRef(null),mounted=React.useRef(false),selected=React.useRef(false);
  async function load(action='summary') {
    const previous=requestRef.current;
    if(previous) {
      if(action!=='extract'||previous.action==='extract')return;
      previous.controller.abort();
    }
    const controller=new AbortController(),request={controller,action};
    requestRef.current=request;
    const timer=setTimeout(()=>controller.abort(),10000);
    if(action==='extract'){setBusy(true);setError('');}
    try {
      const command=action==='extract'?{action,mode}:{action};
      const response=await hsLocalRequest(owner,command,action==='extract'?reference.current?.csrf:null,controller.signal);
      if(!mounted.current||requestRef.current!==request)return;
      reference.current=response;
      const status=response.summary.extraction;
      if(!hsExtractionValid(status))throw new Error('unsupported');
      setData(status);setError('');
      if(action==='extract'||!selected.current) {
        const active=['checking','extracting','waiting'].includes(status.state);
        setMode(active?(status.mode||'incremental'):(status.defaultMode||'full'));
        if(action==='extract')selected.current=false;
      }
    } catch(err) {
      if(mounted.current&&requestRef.current===request) {
        setError(err?.message==='extraction_busy'?'已有另一种模式的提取任务，请等待完成后再切换。':
          err?.message==='extraction_paused'?'学习已暂停，请先恢复学习。':hsErrorText(err));
      }
    } finally {
      clearTimeout(timer);
      if(requestRef.current===request){requestRef.current=null;if(mounted.current)setBusy(false);}
    }
  }
  React.useEffect(()=>{
    setData(null);setError('');setMode('full');reference.current=null;selected.current=false;
    if(!['codex','dsh'].includes(owner))return;
    mounted.current=true;load();
    const timer=setInterval(()=>{if(!document.hidden)load();},3000);
    return()=>{mounted.current=false;clearInterval(timer);requestRef.current?.controller.abort();requestRef.current=null;};
  },[owner]);
  if(!['codex','dsh'].includes(owner))return null;
  const pending=data&&['checking','extracting','waiting'].includes(data.state);
  return h('div',{'data-hs-manual-extract':'',style:{display:'flex',alignItems:'center',gap:10,flexWrap:'wrap',fontSize:13}},
    h('select',{'aria-label':(owner==='dsh'?'DSH':'Codex')+' 提取模式',value:mode,disabled:busy||!!pending,
      onChange:event=>{selected.current=true;setMode(event.target.value);},
      title:'全量检查历史项目事实，成功处理且未变化的记录会复用结果。以后使用增量。',
      style:{padding:'4px 7px',border:'1px solid #a6a0dc',borderRadius:6,color:'inherit',background:'transparent'}},
      ...Object.entries(hsExtractModes).map(([value,label])=>h('option',{key:value,value},label))),
    h('button',{type:'button',className:'dsh-action hp-plain','data-start-extraction':'',
      disabled:busy||!!pending||!reference.current?.csrf||data?.state==='paused',
      onClick:()=>load('extract'),style:{cursor:busy||pending?'wait':'pointer',whiteSpace:'nowrap',fontWeight:600,padding:'5px 8px'}},
      busy?'正在提交…':pending?hsExtractLabels[data.state]+'…':'开始提取'),
    h('span',{role:'status','aria-live':'polite',style:{overflowWrap:'anywhere'}},
      busy?'正在提交'+hsExtractModes[mode]+'请求…':error||(data?hsExtractionText(data):'正在读取提取状态…')));
}
if(typeof module!=='undefined'&&module.exports)module.exports={HsManualExtract,hsExtractionValid,hsExtractionText,hsExtractLabels};
