// Hindsight owner-isolated reviewed extraction tasks v2
const hsReviewDetails=Object.freeze({local_only_required:'内容含真实路径或提及，需要人工确认仅本机保存',credentials_rejected:'内容涉及私人资料或凭据，需要人工调整',content_invalid:'内容或适用范围未通过保存校验',evidence_not_exact:'证据引用无法逐字匹配',source_mismatch:'来源编号不匹配',
  topic_invalid:'偏好类别格式无效',scope_invalid:'适用范围无效',text_invalid:'偏好正文未通过校验',
  explicit_invalid:'长期要求标记无效',action_invalid:'操作类型无效',evidence_invalid:'证据字段无效',
  retraction_invalid:'缺少撤回依据',correction_invalid:'缺少更正依据',action_not_explicit:'操作缺少明确依据',
  legacy_validation_failure:'历史记录多次未通过校验'});
function HsReviewTasks({React,owner,data,onChange}) {
  const [busy,setBusy]=React.useState(''),[error,setError]=React.useState('');
  const pending=React.useRef(false),mounted=React.useRef(true),request=React.useRef(null);
  React.useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;request.current?.abort();};},[owner]);
  if(!['codex','dsh'].includes(owner)||!data?.reviewCount)return null;
  const h=React.createElement;
  const items=Array.isArray(data.reviewItems)?data.reviewItems.filter(item=>item&&/^[a-f0-9]{64}$/.test(item.id)).slice(0,20):[];
  async function retry(id) {
    if(pending.current)return;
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
  return h('div',{'data-hs-review-tasks':'',role:'group','aria-label':'待检查的提取任务',
    style:{flexBasis:'100%',border:'1px solid #c9c2e8',borderRadius:8,padding:'10px 12px',lineHeight:1.6}},
    h('div',{},h('strong',{},'待检查 '+data.reviewCount+' 条'),' · 已停止自动重试，任务保留在本机'),
    ...items.map((item,index)=>h('div',{key:item.id,style:{display:'flex',alignItems:'center',gap:8,marginTop:5}},
      h('span',{},'任务 '+(index+1)+' · '+(hsReviewDetails[item.detail]||'模型结果未通过校验')),
      h('button',{type:'button',className:'dsh-action hp-plain',disabled:!!busy||data.state==='paused',
        onClick:()=>retry(item.id),title:'仅重试此任务一次，仍未通过内容校验时返回待检查。'},busy===item.id?'正在提交…':'重试该任务'))),
    error?h('span',{role:'alert'},error):null);
}
