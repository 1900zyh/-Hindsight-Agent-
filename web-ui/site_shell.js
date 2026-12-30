// Presentation-only desktop navigation. Existing Next routing owns navigation.
function HsWorkspaceNav({React,path,navigate}) {
  const h=React.createElement;
  const [ready,setReady]=React.useState(false);
  const library=/^\/(?:[a-z]{2}(?:-[A-Za-z]+)?\/)?(?:dashboard|knowledge-banks)?\/?$/.test(path||'');
  const knowledge=(path||'').includes('/knowledge-banks');
  React.useEffect(()=>{
    setReady(true);
    document.documentElement.dataset.hsSiteUi='1';
    document.documentElement.dataset.hsSiteSurface=library?'workspace':'project';
    return()=>{delete document.documentElement.dataset.hsSiteSurface;};
  },[path,library]);
  if(!ready||!library)return null;
  const icon=(name)=>h('svg',{width:18,height:18,viewBox:'0 0 24 24',fill:'none',stroke:'currentColor',
    strokeWidth:1.7,strokeLinecap:'round',strokeLinejoin:'round','aria-hidden':true},
    h('path',{d:name==='books'?'M4 4h5v16H4zM10 4h4v16h-4zM16 5l4-1 4 15-4 1z':
      name==='arrow'?'M5 12h14m-5-5 5 5-5 5':
      name==='layers'?'m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5m-18 5 9 5 9-5':'M4 4h6v6H4zm10 0h6v6h-6zM4 14h6v6H4zm10 0h6v6h-6z'}));
  const link=(href,label,name,active)=>h('a',{key:href,href,'aria-current':active?'page':undefined,
    onClick:event=>{if(event.button===0&&!event.metaKey&&!event.ctrlKey&&!event.shiftKey&&!event.altKey){event.preventDefault();navigate(href);}}},
    icon(name),h('span',{},label));
  return h('aside',{className:'hs-workspace-nav','aria-label':'工作空间导航'},
    h('div',{className:'hs-workspace-identity'},h('span',{className:'hs-workspace-mark'},icon('layers')),
      h('div',{},h('strong',{},'我的工作空间'),h('small',{},'Hindsight'))),
    h('p',{className:'hs-workspace-caption'},'工作空间'),
    h('nav',{'aria-label':'全局导航'},link('/dashboard','记忆库','grid',!knowledge),
      link('/knowledge-banks','文档库','books',knowledge)),
    h('div',{className:'hs-workspace-guide'},h('span',{className:'hs-workspace-guide-icon'},icon('layers')),
      h('strong',{},knowledge?'参考资料，集中管理':'让项目记忆持续积累'),
      h('p',{},knowledge?'管理可供检索的文档，并与记忆库关联。':'按智能体组织项目，每个项目保留独立记忆。')),
    h('div',{className:'hs-workspace-footer'},h('span',{},'本地管理后台'),h('small',{},'记忆与模型，统一管理')));
}
if(typeof module!=='undefined'&&module.exports)module.exports={HsWorkspaceNav};
