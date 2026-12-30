// This file is joined to the *local* grouping functions by smoke.py.
const assert = require('node:assert/strict');
const fake = bank_id => ({bank_id, name: 'ignored alias', fact_count: 2});
const codex = fake('personal-preferences');
const dsh = fake('personal-preferences-dsh');
const project = fake('dsh-alpha');
const projects = [fake('codex-a'), project, fake('coding-agent::b'), fake('dsh::c'), fake('personal-preferences-dsh-extra')];
const groups = hsGroups([dsh, ...projects, codex]);
assert.deepEqual(hsFolderKeys.map(k => groups[k].length), [1, 3, 1]);
assert.equal(hsPersonalBank(groups, 'codex'), codex);
assert.equal(hsPersonalBank(groups, 'dsh'), dsh);
assert.equal(hsPersonalBank(groups, 'other'), undefined);
assert.equal(hsPersonalBank(hsGroups([codex, ...projects]), 'dsh'), undefined);
assert.equal(hsSelectedLabel(dsh.bank_id, 'alias'), 'DSH 个人偏好');
assert.equal(hsProject(codex), 'Codex 个人偏好');
assert.equal(hsFolderName(hsFolder(dsh.bank_id)), '仅在 DSH 项目间共享');
assert.equal(hsFolderName(hsFolder(codex.bank_id)), '仅在 Codex 项目间共享');
for (const desktop of [true, false]) {
  const result = hsPickerGroups([dsh, ...projects, codex], desktop, [dsh, codex], '');
  assert.deepEqual(result.map(([key]) => key), ['personal', 'codex', 'personal-dsh', 'dsh', 'other']);
  assert.equal(result.flatMap(([_, rows]) => rows).length, 7);
  assert.deepEqual(hsPickerGroups([], desktop, [dsh, codex], 'DSH 个人偏好'), [['personal-dsh', [dsh]]]);
  assert.deepEqual(hsPickerGroups([], desktop, [dsh, codex], 'codex'), [['personal', [codex]]]);
}
assert.deepEqual(hsPickerGroups(projects, false, [], ''), [['all', projects]]);
const event = {at:1000,event:'prompt',result:'ok',ms:10,label:'未发现新偏好'};
const snapshot = {version:1,enabled:true,active:1,candidate:2,localOnly:1,pending:0,
  updatedAt:1000,recent:[event],progress:[2,1],privateText:'must be discarded'};
const failure = {at:1100,event:'stop',result:'error',ms:3000,label:'执行超时',trace:'not allowed'};
const parsed = hsSnapshot(snapshot, failure);
assert.equal(parsed.best, 2);
assert.equal(parsed.recent[0].label, '执行超时');
assert.ok(!('trace' in parsed.recent[0]) && !('privateText' in parsed));
assert.deepEqual(hsSnapshot(snapshot, {}).recent, [event]);
assert.deepEqual(hsSnapshot(snapshot, {...failure,at:1000}).recent, [event]);
assert.deepEqual(hsSnapshot(snapshot, {...failure,at:999}).recent, [event]);
assert.deepEqual(hsSnapshot(snapshot, {...failure,label:'<raw>'}).recent, [event]);
assert.equal(hsSnapshot(null, failure), null);
for (const invalid of [{unavailable:true}, {active:'0'}, {localOnly:2}, {progress:[5]},
    {candidate:-1}, {pending:0.5}, {recent:[null]}, {recent:[{...event,event:'toString'}]},
    {recent:[{...event,result:['ok']}]}, {recent:[{...event,label:'\n'}]}, {updatedAt:null}]) {
  assert.equal(hsSnapshot({...snapshot,...invalid}), null);
}
let saved, selected;
const sessionStorage = {setItem(_, value) { saved = value; }, getItem() { return saved; }};
const s = {jsx: (_, obj) => obj, jsxs: (_, obj) => obj}, l = {}, j = {u: id => '/' + id};
for (const [row, owner] of [[dsh, 'dsh'], [codex, 'codex']]) {
  const card = hsPersonalCard(row, id => { selected = id; });
  assert.equal(card['data-hs-personal'], row.bank_id);
  assert.equal(card['data-hs-owner'], owner);
  assert.equal(card.href, '/' + row.bank_id);
  card.onClick();
  assert.equal(saved, owner);
  assert.equal(selected, row.bank_id);
  hsRemember(hsFolder(row.bank_id));
  assert.equal(hsSavedFolder(), owner);
}

// The picker must leave other projects' current tab alone, but must never
// carry a document, memory subtab or session into a preference manager.
const navigate = {push: url => url};
const route = {u: (id,query) => '/banks/' + id + query};
const previous = '?view=data&subTab=experience';
const jsx = {jsx: (component,props,key) => ({component,props,key})};
const tab = value => { selected = value; };
const visit = (id,url,desktop=true,view='home') =>
  detail(id,url,desktop,view,jsx,'upstream','manager',tab);
for (const [row,other] of [[dsh,codex], [codex,dsh]]) {
  const id = row.bank_id;
  const mount = overview(row,true,tab,jsx,'overview');
  assert.equal(mount.component, 'overview');
  assert.equal(mount.key, id);
  assert.equal(mount.props.bank, row);
  assert.equal(mount.props.select, tab);
  assert.equal(overview(row,false,tab,jsx,'overview')['data-hs-personal'], id);
  assert.equal(pick(id,previous,navigate,route), '/banks/' + id + '?view=home');
  const [none,manager] = visit(id,id);
  assert.equal(none, false);
  assert.equal(manager.component, 'manager');
  assert.equal(manager.key, id);
  assert.equal(manager.props.bankId, id);
  manager.props.onNavigate('documents');
  assert.equal(selected, 'documents');
  const [back,noManager] = visit(id,id,true,'documents');
  assert.equal(noManager, false);
  assert.equal(back.component, 'button');
  assert.equal(back.props['data-hs-pref-back'], id);
  assert.equal(back.props.children, '返回个人偏好管理');
  back.props.onClick();
  assert.equal(selected, 'home');
  assert.equal(visit(id,id,false)[1].component, 'upstream');
  assert.equal(visit(id,id,false,'documents')[0], false);
  for (const stale of [other.bank_id, project.bank_id, undefined]) {
    assert.deepEqual(visit(id,stale), [false,null]);
    assert.deepEqual(visit(id,stale,true,'documents'), [false,false]);
    assert.ok(!visit(stale,id)[1]);
  }
}
for (const {bank_id:id} of projects) {
  assert.equal(pick(id,previous,navigate,route), '/banks/' + id + previous);
  assert.equal(visit(id,id)[1].component, 'upstream');
  assert.deepEqual(visit(id,id,true,'profile'), [false,false]);
}

// Mock a paginated directory with only DSH. A prefix match must not create a Codex card.
async function exercisePicker() {
  const state = [], requests = [], cleanup = [];
  const hooks = {
    useState() {
      const index = state.length;
      state.push(null);
      return [null, value => { state[index] = value; }];
    },
    useEffect(effect) { cleanup.push(effect()); }
  };
  const api = {listBanks: async ({q}) => { requests.push(q); return {banks: [dsh]}; }};
  hsUsePickerPersonal(hooks, true, [project], false, true, '', api);
  await Promise.resolve();
  assert.deepEqual(requests, [codex.bank_id, dsh.bank_id]);
  assert.equal(state[0], null);
  assert.equal(state[1].bank_id, dsh.bank_id);
  hsUsePickerPersonal(hooks, true, [], false, false, 'DSH 个人偏好', api);
  cleanup.at(-1)();
  await Promise.resolve();
  assert.equal(state[3], null);
  assert.equal(requests.length, 3);
  hsUsePickerPersonal(hooks, true, [], false, false, '', api);
  assert.equal(requests.length, 3);

  // A localized query has no server matches. The exact ID is on page 3
  // of a separate fuzzy search under the ID, behind similarly named banks.
  const similar = Array.from({length: 101}, (_, i) => fake(dsh.bank_id + '-' + i));
  const catalog = [...similar, dsh];
  const offsets = [];
  const paged = {listBanks: async ({q, offset, limit}) => {
    offsets.push([q, offset]);
    return {banks: catalog.slice(offset, offset + limit), total: catalog.length};
  }};
  const settle = () => new Promise(resolve => setImmediate(resolve));
  hsUsePickerPersonal(hooks, true, [], false, false, 'DSH 个人偏好', paged);
  await settle();
  assert.deepEqual(offsets, [0, 50, 100].map(offset => [dsh.bank_id, offset]));
  assert.equal(state.at(-1).bank_id, dsh.bank_id);
  assert.equal(state.at(-2), null);

  // Cancel with page 2 outstanding. No third page or stale result is allowed.
  offsets.length = 0;
  hsUsePickerPersonal(hooks, true, [], false, false, 'DSH 个人偏好', paged);
  await Promise.resolve();
  cleanup.at(-1)();
  await settle();
  assert.deepEqual(offsets, [0, 50].map(offset => [dsh.bank_id, offset]));
  assert.equal(state.at(-1), null);

  // A backend ignoring the offset should terminate without inventing a bank.
  offsets.length = 0;
  const repeated = {listBanks: async ({offset}) => {
    offsets.push(offset);
    return {banks: similar.slice(0, 50), total: 1000};
  }};
  hsUsePickerPersonal(hooks, true, [], false, false, 'DSH 个人偏好', repeated);
  await settle();
  assert.deepEqual(offsets, [0, 50]);
  assert.equal(state.at(-1), null);
}

// Fake React's effect boundary, polling timers and the two static snapshots.
// No real fetch or wait is needed, including for cleanup during a slow request.
async function exerciseStatus() {
  const reads = [], ticks = new Map(), updates = [];
  let cleanup, visible, clock = 0;
  globalThis.t = {
    useState: initial => [initial, value => updates.push(value)],
    useEffect: effect => { cleanup = effect(); }
  };
  globalThis.document = {
    hidden: false,
    addEventListener(name, fn) { assert.equal(name, 'visibilitychange'); visible = fn; },
    removeEventListener(name, fn) { assert.equal(fn, visible); visible = undefined; }
  };
  globalThis.location = {hostname:'example.invalid'};
  globalThis.setTimeout = (fn, ms) => { ticks.set(++clock, {fn, ms}); return clock; };
  globalThis.clearTimeout = id => ticks.delete(id);
  globalThis.fetch = async (url, options) => {
    reads.push({url,options});
    const data = url.includes('bridge.json') ? failure : snapshot;
    return {ok:true, headers:{get:() => null}, text:async () => JSON.stringify(data)};
  };
  const settle = () => new Promise(resolve => setImmediate(resolve));
  hsUseSnapshot();
  assert.deepEqual(updates, [null]);
  assert.equal(reads.length, 0);
  location.hostname = 'localhost';
  hsUseSnapshot();
  await settle();
  assert.equal(updates.at(-1).recent[0].label, failure.label);
  assert.equal(reads.length, 2);
  for (const {url,options} of reads) {
    assert.match(url, /^\/_next\/static\/dsh-preferences\/(status|bridge)\.json\?t=\d+$/);
    assert.equal(options.mode, 'same-origin');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.redirect, 'error');
  }
  assert.equal(ticks.size, 1);
  const tick = [...ticks.values()][0];
  assert.equal(tick.ms, 15000);
  await tick.fn();
  assert.equal(reads.length, 4);
  document.hidden = true;
  await [...ticks.values()][0].fn();
  assert.equal(reads.length, 4);
  document.hidden = false;
  visible();
  assert.equal(reads.length, 6);
  cleanup();
  await settle();
  assert.equal(reads.at(-1).options.signal.aborted, true);
  assert.equal(visible, undefined);
  assert.equal(ticks.size, 0);
  assert.equal(updates.length, 3);
}
exercisePicker().then(exerciseStatus).catch(error => { console.error(error); process.exitCode = 1; });
