// This runs inside the desktop copy of the upstream directory. Local names after
// the first line are the inputs used by the original table and confirmation dialog.
const [catalog, setCatalog] = t.useState(null);
const [results, setResults] = t.useState(null);
const [failure, setFailure] = t.useState(false);
const [preferred, setPreferred] = t.useState(hsSavedFolder);
const [U,O] = t.useState(true), [R,A] = t.useState(1), [I,L] = t.useState(''), [$,q] = t.useState('');
const [W,X] = t.useState(new Set()), [G,H] = t.useState(false), [J,Q] = t.useState(''), [V,Y] = t.useState(null);
const Z = t.useRef(0);
const groups = t.useMemo(() => hsGroups(catalog || []), [catalog]);
const current = preferred || hsFolderKeys.find(key => groups[key].length) || 'codex';
const zh = hsChinese();
const clearSelection = () => { X(new Set()); H(false); Q(''); Y(null); };
function openFolder(key) {
  if (key === current) return;
  clearSelection(); hsRemember(key); setPreferred(key); q(''); L(''); A(1);
}
function searchFolder(value) {
  clearSelection(); q(value); A(1);
}
function changePage(page) {
  clearSelection(); A(page);
}
t.useEffect(() => {
  if ($ === I) return;
  const timer = setTimeout(() => L($), 250);
  return () => clearTimeout(timer);
}, [$, I]);
// Every search is scoped to the selected folder. Keep the full folder counts
// when the query is empty or has no matches. Drop replies from previous searches.
const ee = t.useCallback(async (_page, query, refresh = true) => {
  const stamp = ++Z.current;
  const canceled = () => Z.current !== stamp;
  O(true); setFailure(false);
  try {
    if (refresh) {
      const banks = await hsReadDirectory('', canceled);
      if (canceled()) return;
      setCatalog(banks);
    }
    if (query) {
      const banks = await hsReadDirectory(query, canceled);
      if (canceled()) return;
      setResults({query, banks});
    } else setResults(null);
  } catch {
    if (!canceled()) setFailure(true);
  } finally {
    if (!canceled()) O(false);
  }
}, []);
t.useEffect(() => {
  ee(1, I, catalog === null);
  return () => { ++Z.current; };
}, [ee, I]);
const pending = U || $ !== I || (I && results?.query !== I && !failure);
const rows = I ? (results?.banks || []).filter(row => hsFolder(row.bank_id) === current) : groups[current];
const F = rows.length;
const K = pending || failure ? [] : rows.slice((R - 1)*50, R*50);
const emptyMessage = failure ? (zh?'无法加载项目列表':'Unable to load projects') : I ? e('noSearchResults') :
  current === 'other' ? (zh?'暂无其他记忆库':'No other banks') :
  (zh?'暂无项目。该智能体创建项目记忆库后，会自动出现在这里。':'New project banks for this agent will appear here.');
