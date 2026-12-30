// Applied only inside the desktop WebView after React has mounted.
(() => {
  if (window !== window.top || location.origin !== __HS_DESKTOP_ORIGIN__) return;
  const send = action => window.chrome?.webview?.postMessage('hs-desktop:' + action);
  let merged = false, scheduled = false;
  const style = document.createElement('style');
  style.id = 'hs-desktop-header-style';
  style.textContent = `
    [data-hs-desktop-header] > .flex {gap:10px!important}
    [data-hs-desktop-header] > .flex > button:first-of-type {width:128px!important}
    [data-hs-desktop-header] button[role=combobox] {width:clamp(140px,16vw,220px)!important}
    .hs-desktop-navigation {display:inline-flex;align-items:center;gap:2px;flex-shrink:0}
    .hs-desktop-navigation button,.hs-desktop-service {display:inline-flex;align-items:center;justify-content:center;height:30px;padding:0 8px;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--muted-foreground,#64748b);font:inherit;cursor:pointer;white-space:nowrap}
    .hs-desktop-navigation button {width:28px;padding:0;font-size:16px}
    .hs-desktop-navigation button:disabled {opacity:.35;cursor:default}
    .hs-desktop-navigation button:hover:enabled,.hs-desktop-service:hover {background:var(--accent,#eff6ff);color:var(--foreground,#1d4ed8)}
    .hs-desktop-navigation button:focus-visible,.hs-desktop-service:focus-visible {outline:2px solid #60a5fa;outline-offset:2px}
    .hs-desktop-service {gap:6px;border-color:var(--border,#dbeafe);font-size:11px;flex-shrink:0}
    .hs-desktop-service-dot {width:6px;height:6px;border-radius:50%;background:#137453}
    @media(max-width:1200px) {
      [data-hs-desktop-header] {padding-inline:16px!important}
      [data-hs-desktop-header] > .flex {gap:7px!important}
      [data-hs-desktop-header] > .flex > button:first-of-type {width:115px!important}
      .hs-desktop-service span:last-child {display:none}
      .hs-desktop-service {width:28px;padding:0}
    }
  `;
  const button = (action,label,text) => {
    const item=document.createElement('button');
    item.type='button';item.id='hs-desktop-'+action;item.dataset.hsDesktopAction=action;item.title=label;item.setAttribute('aria-label',label);item.textContent=text;
    item.addEventListener('click',event=>{if(event.isTrusted)send(action);});
    return item;
  };
  const controls=document.createElement('nav');controls.className='hs-desktop-navigation';controls.setAttribute('aria-label','桌面导航');
  controls.append(button('back','后退','←'),button('forward','前进','→'),button('reload','刷新当前页面','↻'));
  const service=button('services','服务管理','');service.className='hs-desktop-service';
  const dot=document.createElement('span');dot.className='hs-desktop-service-dot';dot.setAttribute('aria-hidden','true');
  const label=document.createElement('span');label.textContent='服务管理';service.append(dot,label);
  let history={back:false,forward:false};
  const update=()=>{
    controls.querySelector('[data-hs-desktop-action=back]').disabled=!history.back;
    controls.querySelector('[data-hs-desktop-action=forward]').disabled=!history.forward;
  };
  window.chrome?.webview?.addEventListener('message',event=>{
    if(event.data?.type==='hs-desktop-history'){history=event.data;update();}
  });
  const attach=()=>{
    scheduled=false;
    const header=document.documentElement?.dataset.hsSiteUi==='1'?document.querySelector('.bg-card.border-primary-gradient'):null;
    const row=header?.querySelector(':scope > .flex');
    const brand=row?.querySelector(':scope > button');
    if(row&&brand){
      if(!style.isConnected)document.head.append(style);
      if(!header.hasAttribute('data-hs-desktop-header'))header.setAttribute('data-hs-desktop-header','');
      if(controls.parentElement!==row)brand.after(controls);
      if(service.parentElement!==row)row.append(service);
      update();
      if(!merged){merged=true;send('header-ready');}
    } else if(merged){merged=false;send('header-missing');}
  };
  const schedule=()=>{if(!scheduled){scheduled=true;requestAnimationFrame(attach);}};
  new MutationObserver(schedule).observe(document,{childList:true,subtree:true,attributes:true,attributeFilter:['data-hs-site-ui']});
  document.addEventListener('DOMContentLoaded',schedule);
  schedule();
})();
