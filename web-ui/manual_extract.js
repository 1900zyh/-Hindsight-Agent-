// A Codex-only control for the existing authenticated local preference API.
const hsExtractLabels = Object.freeze({idle:'尚未手动提取',checking:'正在检查',extracting:'正在提取',
  waiting:'等待任务重试',completed:'本次处理完成',paused:'学习已暂停',error:'暂时无法开始提取'});
function hsExtractionValid(raw) {
  const count = value => Number.isSafeInteger(value) && value >= 0;
  return raw && raw.version === 1 && Object.hasOwn(hsExtractLabels,raw.state) &&
    ['requestedAt','retryAt','total','pending','processed','newCandidates','newActive'].every(key=>count(raw[key])) &&
    raw.pending <= raw.total && raw.processed <= raw.total &&
    ['','scan_failed','worker_unavailable'].includes(raw.error);
}
function hsExtractionText(raw) {
  if (!hsExtractionValid(raw)) return '暂时无法读取提取进度';
  let label=hsExtractLabels[raw.state];
  if (raw.state==='waiting') label=({rate_limited:'等待上游限流解除',auth_error:'认证失败，等待重试',
    credential_error:'凭据不可用，等待重试',timeout:'请求超时，等待任务重试',
    transport_error:'网络连接异常，等待任务重试',http_error:'上游响应异常，等待任务重试'})[raw.retryReason]||label;
  if (raw.state==='waiting' && raw.retryAt) label+='，预计 '+new Date(raw.retryAt).toLocaleTimeString('zh-CN',{hour12:false})+' 重试';
  return label+' · 待处理 '+raw.pending+' · 已处理 '+raw.processed+' · 新增候选 '+raw.newCandidates+' · 生效 '+raw.newActive;
}
function HsManualExtract({React,jsx,owner}) {
  const [data,setData]=React.useState(null);
  const [busy,setBusy]=React.useState(false);
  const [error,setError]=React.useState('');
  const reference=React.useRef(null);
  const requestRef=React.useRef(null);
  const mounted=React.useRef(false);
  async function load(action='summary') {
    if(requestRef.current)return;
    const controller=new AbortController();requestRef.current=controller;
    const timer=setTimeout(()=>controller.abort(),10000);
    if(action==='extract'){setBusy(true);setError('');}
    try {
      const response=await hsLocalRequest('codex',{action},action==='extract'?reference.current?.csrf:null,controller.signal);
      if(!mounted.current)return;
      reference.current=response;
      if(!hsExtractionValid(response.summary.extraction))throw new Error('unsupported');
      setData(response.summary.extraction);setError('');
    } catch(err) {
      if(mounted.current)setError(hsErrorText(err));
    } finally {
      clearTimeout(timer);
      if(requestRef.current===controller)requestRef.current=null;
      if(mounted.current)setBusy(false);
    }
  }
  React.useEffect(()=>{
    if(owner!=='codex')return;
    mounted.current=true;load();
    const timer=setInterval(()=>{if(!document.hidden)load();},3000);
    return ()=>{mounted.current=false;clearInterval(timer);requestRef.current?.abort();requestRef.current=null;};
  },[owner]);
  if(owner!=='codex')return null;
  const pending=data&&['checking','extracting'].includes(data.state);
  const h=React.createElement;
  return h('div',{'data-hs-manual-extract':'',style:{display:'flex',alignItems:'center',gap:10,flexWrap:'wrap',fontSize:13}},
    h('button',{type:'button',className:'dsh-action hp-plain','data-start-extraction':'',
      disabled:busy||!!pending||!reference.current?.csrf||data?.state==='paused',
      onClick:()=>load('extract'),style:{cursor:busy||pending?'wait':'pointer',whiteSpace:'nowrap',fontWeight:600,padding:'5px 8px'}},
      busy?'正在提交…':pending?hsExtractLabels[data.state]+'…':'开始提取'),
    h('span',{role:'status','aria-live':'polite',style:{overflowWrap:'anywhere'}},error||
      (data?hsExtractionText(data):'正在读取提取状态…')));
}
if(typeof module!=='undefined' && module.exports)module.exports={hsExtractionValid,hsExtractionText,hsExtractLabels};
