// Loaded inside the existing dashboard and bank-picker modules. No global state or bank writes.
const hsFolderKeys = ['codex', 'dsh', 'other'];
const hsDesktopQuery = '(min-width: 960px)';
function hsWatchWidth(notify) {
  const media = window.matchMedia(hsDesktopQuery);
  media.addEventListener('change', notify);
  return () => media.removeEventListener('change', notify);
}
function hsUseDesktop(react) {
  return react.useSyncExternalStore(hsWatchWidth, () => window.matchMedia(hsDesktopQuery).matches, () => false);
}
function hsChinese() {
  return typeof document !== 'undefined' && /^zh/i.test(document.documentElement.lang || navigator.language);
}
function hsFolder(id) {
  if (/^codex(?:-|::).+/i.test(id)) return 'codex';
  if (/^(?:coding-agent::|dsh::|dsh-).+/i.test(id)) return 'dsh';
  return 'other';
}
function hsFolderName(key) {
  return key === 'codex' ? 'Codex' : key === 'dsh' ? 'DSH' : hsChinese() ? '其他' : 'Other';
}
function hsProject(bank) {
  const id = bank.bank_id;
  const name = bank.display_alias || bank.name;
  if (name && name !== id) return name;
  if (hsFolder(id) === 'other') return id;
  return id.replace(/^(?:(?:codex|dsh)(?:-|::)|coding-agent::)/i, '').replace(/-[a-f0-9]{20}$/i, '') || id;
}
function hsGroups(rows) {
  const groups = {codex: [], dsh: [], other: []};
  for (const row of rows) groups[hsFolder(row.bank_id)].push(row);
  return groups;
}
// Persist just the open folder in this tab. Do not store bank names or data.
function hsSavedFolder() {
  try {
    const key = sessionStorage.getItem('hindsight.agentFolder');
    return hsFolderKeys.includes(key) ? key : null;
  } catch { return null; }
}
function hsRemember(key) {
  try { sessionStorage.setItem('hindsight.agentFolder', key); } catch {}
}
function hsPickerGroups(rows, desktop) {
  if (!desktop) return [['all', rows]];
  const groups = hsGroups(rows);
  return hsFolderKeys.filter(key => groups[key].length).map(key => [key, groups[key]]);
}
function hsSelectedLabel(id, name) {
  return hsFolderName(hsFolder(id)) + '  /  ' + hsProject({bank_id:id, name});
}
