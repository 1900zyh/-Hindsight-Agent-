// Included within the two localized client modules. A profile is never a project.
const hsProfiles = [
  {id: 'personal-preferences', key: 'personal', owner: 'codex',
    title: 'Codex 个人偏好', scope: '仅在 Codex 项目间共享'},
  {id: 'personal-preferences-dsh', key: 'personal-dsh', owner: 'dsh',
    title: 'DSH 个人偏好', scope: '仅在 DSH 项目间共享'}
];
const hsById = id => hsProfiles.find(p => p.id === id);
const hsByKey = key => hsProfiles.find(p => p.key === key);
const hsByOwner = owner => hsProfiles.find(p => p.owner === owner);
function hsPersonalBank(groups, owner) {
  const profile = hsByOwner(owner);
  return profile && groups[profile.key][0];
}

function hsMatches(profile, query) {
  const term = query.trim().toLowerCase();
  return [profile.id, profile.title, profile.scope].some(label => label.toLowerCase().includes(term));
}

// Search only the bank directory. An exact ID match is required, since the
// Codex ID also happens to be a prefix of the DSH ID. Ignore late responses.
function hsUseProfile(profile, react, open, rows, loading, more, query, api) {
  const [cached, setCached] = react.useState(null);
  const found = rows.find(row => row.bank_id === profile.id);
  react.useEffect(() => {
    if (!open) { setCached(null); return; }
    if (loading) return;
    if (found || (!query && !more)) { setCached(found || null); return; }
    if (cached || !hsMatches(profile, query)) return;
    let canceled = false;
    async function findProfile() {
      const seen = new Set();
      const limit = 50;
      let offset = 0;
      while (!canceled) {
        const {banks, total} = await api.listBanks({q: profile.id, offset, limit});
        if (canceled || !banks?.length) return;
        const bank = banks.find(row => row.bank_id === profile.id);
        if (bank) {
          setCached({...bank, matched_aliases: [], fact_count: bank.fact_count ?? 0});
          return;
        }
        // Fuzzy matches may fill a whole page. Stop if the API repeats it.
        const previous = seen.size;
        for (const row of banks) seen.add(row.bank_id);
        if (seen.size === previous) return;
        offset += banks.length;
        if (total == null ? banks.length < limit : offset >= total) return;
      }
    }
    findProfile().catch(() => {});
    return () => { canceled = true; };
  }, [profile, open, found, loading, more, query, api, cached]);
  return found || cached;
}

function hsUsePickerPersonal(...args) {
  // Keep hook order constant, regardless of which banks exist or match.
  const codex = hsUseProfile(hsProfiles[0], ...args);
  const dsh = hsUseProfile(hsProfiles[1], ...args);
  return [codex, dsh].filter(Boolean);
}

function hsPickerGroups(rows, desktop, cached, query) {
  const groups = hsGroups(rows);
  for (const bank of cached) {
    const profile = hsById(bank.bank_id);
    if (profile && !groups[profile.key].length && hsMatches(profile, query)) groups[profile.key].push(bank);
  }
  if (!desktop && !hsProfiles.some(p => groups[p.key].length)) return [['all', rows]];
  const result = [];
  for (const owner of hsFolderKeys) {
    const profile = hsByOwner(owner);
    if (profile && groups[profile.key].length) result.push([profile.key, groups[profile.key]]);
    if (groups[owner].length) result.push([owner, groups[owner]]);
  }
  return result;
}
