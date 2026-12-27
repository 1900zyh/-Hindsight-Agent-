// Helpers in the Hindsight 1.4.1 dashboard module. Its React and JSX exports are t and s.
function hsFolderIcon(open) {
  const jsx = s.jsx;
  return s.jsxs('svg', {className:'hs-folder-icon', width:44, height:38, viewBox:'0 0 48 40', fill:'none', 'aria-hidden':true, children:[
    jsx('path', {d:'M3 9a5 5 0 0 1 5-5h11l5 5h15a5 5 0 0 1 5 5v16a5 5 0 0 1-5 5H8a5 5 0 0 1-5-5Z', fill:'currentColor', fillOpacity:'.65'}),
    jsx('rect', {x:7, y:12, width:33, height:18, rx:2.5, fill:'var(--card)'}),
    jsx('path', {d:open?'M6 19a4 4 0 0 1 4-3h33a3 3 0 0 1 3 4l-3.5 12A5 5 0 0 1 38 36H7a4 4 0 0 1-4-5Z':'M3 20a4 4 0 0 1 4-4h33a4 4 0 0 1 4 4v11a5 5 0 0 1-5 5H8a5 5 0 0 1-5-5Z', fill:'currentColor'}),
    jsx('path', {d:'M11 28h10', stroke:'var(--card)', strokeWidth:2.4, strokeLinecap:'round'})
  ]});
}
function hsFolderBar(groups, current, choose, busy) {
  const zh = hsChinese();
  return s.jsx('nav', {className:'hs-folders', 'aria-label':zh?'智能体文件夹':'Agent folders', children:hsFolderKeys.map(key => {
    const count = groups[key].length;
    const open = key === current;
    return s.jsxs('button', {type:'button', 'data-hs-folder':key, 'aria-pressed':open,
      disabled:busy, onClick:()=>choose(key), children:[
        hsFolderIcon(open),
        s.jsxs('span',{className:'hs-folder-info',children:[
          s.jsx('strong',{children:hsFolderName(key)}),
          s.jsx('span',{children:zh?count+' 个项目':count+(count===1?' project':' projects')})
        ]}),
        s.jsx('svg',{className:'hs-folder-tick', 'aria-hidden':true, width:18,height:18,viewBox:'0 0 20 20',fill:'none',children:
          s.jsx('path',{d:open?'m5 10 3.4 3.4L15 6.8':'m8 5 5 5-5 5', stroke:'currentColor', strokeWidth:1.8, strokeLinecap:'round',strokeLinejoin:'round'})})
      ]},key);
  })});
}
// Read the same paginated directory as the stock UI. Never request memory contents.
async function hsReadDirectory(query, canceled) {
  const seen = new Map();
  let offset = 0;
  while (!canceled()) {
    const response = await m.f.listBanks({q:query || undefined, limit:50, offset});
    if (canceled()) return;
    const rows = response.banks || [];
    const before = seen.size;
    for (const bank of rows) seen.set(String(bank.bank_id), C(bank));
    offset += rows.length;
    if (offset >= (response.total ?? offset)) break;
    if (before === seen.size) throw new Error('Incomplete bank listing');
  }
  return [...seen.values()];
}
function S() {
  return s.jsx(hsUseDesktop(t) ? hsDirectory : hsOriginalDirectory, {});
}
