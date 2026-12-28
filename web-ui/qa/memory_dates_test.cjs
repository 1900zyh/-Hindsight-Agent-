// Run with node --test qa/memory_dates_test.cjs. No service or third-party libraries.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code = fs.readFileSync(path.join(__dirname, '..', 'memory_dates.js'), 'utf8');
function load(lang = 'zh-CN') {
  return vm.runInNewContext(code + '\nhsMemoryDates', {document:{documentElement:{lang}}});
}
const view = load();
const jsx = {jsx:(_, props) => props, jsxs:(_, props) => props};
const row = Object.freeze({text:'发布说明 | When: 2024-02-29 | Where: archive',
  date:'2025-01-02T12:00:00Z', mentioned_at:'2025-01-02T12:00:00Z'});
const point = {occurred_start:'2025-01-01T11:00:00.000Z', occurred_end:'2025-01-01T11:00:00.000Z'};

test('prefer structured event over a conflicting text date or mention', () => {
  const e = view.resolve({...row,...point});
  assert.equal(e.source,'event');
  assert.equal(e.start.date.toISOString(),point.occurred_start);
  assert.equal(e.start.dayOnly,false);
  assert.doesNotMatch(view.occurred(jsx,{...row,...point}).children[0].children,/→/);
});

test('date-only fields retain their exact day and are explicitly attributed', () => {
  for (const day of ['2024-02-29', '2024年2月29日', '2024年02月29日']) {
    const x = {text:'资料 | When: ' + day};
    const span = view.occurred(jsx, x);
    assert.equal(span['data-hs-occurred'],'text');
    assert.equal(span.children[0].children,'2024年2月29日');
    assert.equal(span.children[1].children,'正文日期');
    assert.equal(view.resolve(x).start.date.getDate(),29);
  }
  assert.equal(view.occurred(jsx,{...row,occurred_start:'2024-02-29T00:00:00.010000+00:00'}).children[0].children,'2024年2月29日');
  assert.equal(view.resolve({occurred_start:'2024-02-29'}).start.dayOnly,true);
  const note = {text:'发布 | When: 2024-02-29（当地时间）'};
  assert.equal(view.resolve(note).source,'unknown');
  assert.equal(view.resolve({...note,occurred_start:'2024-02-29T00:00:00+00:00'}).start.dayOnly,true);
  assert.equal(view.resolve({text:'发布 | When: 2024-02-29 (00:00 UTC)',
    occurred_start:'2024-02-29T00:00:00Z'}).start.dayOnly,false);
});

test('mentions, invalid or ambiguous fields and unrelated dates never fill occurrence', () => {
  for (const text of [null, '', '文档 2024-07-07', 'A | When: today', 'A | When: 2023-02-29',
      'A | When: 2024-02-31', 'A | When: 2024-00-01', 'A | When: 2024-03',
      'A | When: 2024-04-01 or 2024-04-05', 'A | When: 2024-04-01 | When: 2025-04-01']) {
    const result = view.resolve({...row, text});
    assert.equal(result.source, 'unknown');
    assert.equal(result.start, undefined);
  }
  assert.equal(view.resolve({...row,occurred_start:'invalid'}).source,'unknown');
  assert.equal(view.resolve({...row,occurred_end:'2024-01-01'}).source,'end');
  assert.equal(view.mentioned(jsx,{mentioned_at:'invalid'}),null);
  assert.equal(view.mentioned(jsx,{}),null);
});

test('timeline sorts on copies and preserves source data, date precision and basis', () => {
  const input = Object.freeze([row,Object.freeze({...row,text:'状态'}),Object.freeze({...row,...point})]);
  assert.equal(view.timeline(input,'mentioned_at'),input);
  const temp = view.timeline(input,'occurred_start');
  assert.equal(temp[0].occurred_start.getDate(),29);
  assert.equal(temp[0].hsDateLabel,'正文日期');
  assert.equal(temp[1].occurred_start,null);
  assert.equal(temp[2].occurred_start.toISOString(),point.occurred_start);
  assert.equal(temp[2].hsDateLabel,null);
  assert.equal(input[0].occurred_start,undefined);
  assert.equal(input[2].occurred_start,point.occurred_start);
});

test('show local time for timestamps and keep both ends of a range', () => {
  const x = view.occurred(jsx,{...point,occurred_end:'2025-01-01T11:20:00Z'});
  assert.match(x.children[0].children,/\d\d:00:00 – \d\d:20:00/);
  const y = view.occurred(jsx,{...point,occurred_end:'2025-01-02T11:20:00Z'});
  assert.match(y.children[0].children,/ → /);
  assert.match(view.mentioned(jsx,row).children[1].children,/\d\d:\d\d:\d\d/);
  assert.equal(load('en').occurred(jsx,{}).children[0].children,'Not specified');
});
