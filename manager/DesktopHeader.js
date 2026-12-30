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
    .hs-desktop-navigation button,.hs-desktop-logs {display:inline-flex;align-items:center;justify-content:center;height:30px;padding:0 8px;border:1px solid transparent;border-radius:6px;background:transparent;color:var(--muted-foreground,#64748b);font:inherit;cursor:pointer;white-space:nowrap}
    .hs-desktop-navigation button {width:28px;padding:0;font-size:16px}
    .hs-desktop-navigation button:disabled {opacity:.35;cursor:default}
    .hs-desktop-navigation button:hover:enabled,.hs-desktop-logs:hover {background:var(--accent,#eff6ff);color:var(--foreground,#1d4ed8)}
    .hs-desktop-navigation button:focus-visible,.hs-desktop-logs:focus-visible {outline:2px solid #60a5fa;outline-offset:2px}
    .hs-desktop-session {display:inline-flex;align-items:center;gap:9px;flex-shrink:0}
    .hs-desktop-status {display:inline-flex;align-items:center;gap:6px;color:var(--muted-foreground,#64748b);font-size:11px;white-space:nowrap}
    .hs-desktop-logs {border-color:var(--border,#dbeafe);font-size:11px;flex-shrink:0}
    .hs-desktop-status-dot {width:6px;height:6px;border-radius:50%;background:#137453}
    @media(max-width:1200px) {
      [data-hs-desktop-header] {padding-inline:16px!important}
      [data-hs-desktop-header] > .flex {gap:7px!important}
      [data-hs-desktop-header] > .flex > button:first-of-type {width:115px!important}
      .hs-desktop-status span:last-child {display:none}
      .hs-desktop-session {gap:6px}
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
  const session=document.createElement('div');session.className='hs-desktop-session';
  const status=document.createElement('span');status.id='hs-desktop-status';status.className='hs-desktop-status';status.setAttribute('role','status');
  const logs=button('logs','查看日志','查看日志');logs.className='hs-desktop-logs';
  const dot=document.createElement('span');dot.className='hs-desktop-status-dot';dot.setAttribute('aria-hidden','true');
  const label=document.createElement('span');label.textContent='正在检测';status.append(dot,label);session.append(status,logs);
  let history={back:false,forward:false};
  const update=()=>{
    controls.querySelector('[data-hs-desktop-action=back]').disabled=!history.back;
    controls.querySelector('[data-hs-desktop-action=forward]').disabled=!history.forward;
  };
  window.chrome?.webview?.addEventListener('message',event=>{
    if(event.data?.type==='hs-desktop-history'){
      history=event.data;update();
      const value=typeof history.label==='string'?history.label:'正在检测';
      if(label.textContent!==value)label.textContent=value;
      status.title='本机服务'+value;dot.style.backgroundColor=history.running?'#137453':'#945318';
    }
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
      if(session.parentElement!==row)row.append(session);
      update();
      if(!merged){merged=true;send('header-ready');}
    } else if(merged){merged=false;send('header-missing');}
  };
  const schedule=()=>{if(!scheduled){scheduled=true;requestAnimationFrame(attach);}};
  new MutationObserver(schedule).observe(document,{childList:true,subtree:true,attributes:true,attributeFilter:['data-hs-site-ui']});
  document.addEventListener('DOMContentLoaded',schedule);
  schedule();
})();
