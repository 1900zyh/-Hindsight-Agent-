// View-only dates for the memory table, the detail panel and the occurrence timeline.
// The build keeps this object private to the shared client bundle.
const hsMemoryDates = (() => {
  const zh = typeof document === 'undefined' || /^zh/i.test(document.documentElement.lang || 'zh');
  const locale = zh ? 'zh-CN' : 'en-US';
  const words = zh ? {
    source: '正文日期', day: '仅日期', missing: '未注明', end: '截至',
    hint: '取自记忆正文的 When 日期，未提供独立的发生时间。',
    unknown: '没有明确的发生日期。提及时间只表示何时记录了这条信息。',
    mentioned: '提及时间按本机时区显示。',
  } : {
    source: 'From text', day: 'Date only', missing: 'Not specified', end: 'Until',
    hint: 'Date from the When field in the text. No separate occurrence time is available.',
    unknown: 'No explicit occurrence date. The mention is when this information was recorded.',
    mentioned: 'Mentioned time in the local time zone.',
  };
  const dates = new Intl.DateTimeFormat(locale, {year:'numeric', month:'short', day:'numeric'});
  const clocks = new Intl.DateTimeFormat(locale, {hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23'});

  // Midnight in a fixed offset can fall on the preceding day in the browser.
  // Calendar dates are labels, so keep their calendar components in local time.
  function civil(value) {
    const m = /^(\d{4})-(\d\d)-(\d\d)$/.exec(value) || /^(\d{4})年(\d{1,2})月(\d{1,2})日$/.exec(value);
    if (!m) return null;
    const [y, mo, d] = m.slice(1).map(Number);
    const date = new Date(y, mo - 1, d);
    return date.getFullYear() === y && date.getMonth() === mo - 1 && date.getDate() === d ? date : null;
  }

  function whenField(text) {
    if (typeof text !== 'string') return '';
    // Only the dedicated, unambiguous metadata field qualifies. Never scan prose for dates.
    const fields = text.split(' | ').slice(1).filter(x => /^When\s*:/i.test(x));
    return fields.length === 1 ? fields[0].slice(fields[0].indexOf(':') + 1).trim() : '';
  }

  function structured(value, dayHint) {
    if (typeof value !== 'string' || !value) return null;
    const day = civil(value);
    if (day) return {date:day, dayOnly:true};
    if (!/^\d{4}-\d\d-\d\d[T ]\d\d:\d\d/.test(value) || !civil(value.slice(0,10))) return null;
    const date = new Date(value);
    if (!Number.isFinite(date.getTime())) return null;
    // Hindsight can stagger facts by milliseconds at UTC midnight. Do not
    // present that ordering offset as a known hour for a date-only When field.
    if (dayHint && /^\d{4}-\d\d-\d\dT00:00:00(?:\.\d+)?(?:Z|\+00:00)$/.test(value) &&
        civil(value.slice(0,10)).getTime() === dayHint.getTime()) {
      return {date:dayHint, dayOnly:true};
    }
    return {date, dayOnly:false};
  }

  function resolve(row) {
    const field = whenField(row.text);
    const literal = civil(field);
    // A day with a parenthetical annotation can clarify the precision of a
    // stored timestamp. It never supplies a missing timestamp on its own.
    const annotated = /^(\d{4}-\d\d-\d\d)(?=[（(])/.exec(field);
    const hint = literal || (annotated && !/[\d:：]/.test(field.slice(10)) && civil(annotated[1]));
    const start = structured(row.occurred_start, hint);
    const end = structured(row.occurred_end, hint);
    if (start) return {start, end, source:'event'};
    if (end) return {end, source:'end'};
    if (literal && !row.occurred_start && !row.occurred_end) {
      return {start:{date:literal, dayOnly:true}, source:'text'};
    }
    return {source:'unknown'};
  }

  function format(point) {
    return dates.format(point.date) + (point.dayOnly ? '' : ' ' + clocks.format(point.date));
  }

  function occurred(jsx, row) {
    const {start, end, source} = resolve(row);
    let value = start ? format(start) : end ? words.end + ' ' + format(end) : words.missing;
    if (start && end && format(end) !== value) {
      const sameDay = !start.dayOnly && !end.dayOnly && dates.format(start.date) === dates.format(end.date);
      value += sameDay ? ' – ' + clocks.format(end.date) : ' → ' + format(end);
    }
    const note = source === 'text' ? words.hint : source === 'unknown' ? words.unknown : value;
    const tag = source === 'text' && jsx.jsx('span', {
      className:'text-[10px] rounded-full bg-muted text-muted-foreground px-1.5 py-0.5',
      style:{whiteSpace:'nowrap'}, children:words.source,
    });
    return jsx.jsxs('span', {'data-hs-occurred':source, title:note,
      className:source === 'unknown' ? 'text-muted-foreground' : 'tabular-nums',
      style:{display:'inline-flex', alignItems:'center', flexWrap:'wrap', columnGap:'0.45em', rowGap:'2px', lineHeight:1.5},
      children:[jsx.jsx('span', {children:value}), tag],
    });
  }

  function mentioned(jsx, row) {
    const time = structured(row.mentioned_at);
    if (!time) return null;
    return jsx.jsxs('span', {'data-hs-mentioned':'', title:words.mentioned,
      className:'tabular-nums', style:{display:'inline-flex', flexWrap:'wrap', columnGap:'0.55em'},
      children:[jsx.jsx('span', {children:dates.format(time.date)}), !time.dayOnly &&
        jsx.jsx('span', {className:'text-muted-foreground', children:clocks.format(time.date)})],
    });
  }

  // Sorting and grouping operate on temporary view rows. Never change the
  // cached data consumed by the editor, history or the mention timeline.
  function timeline(rows, basis) {
    if (basis !== 'occurred_start' || !rows) return rows;
    return rows.map(row => {
      const {start, source} = resolve(row);
      return {...row, occurred_start:start?.date ?? null,
        hsDateLabel:source === 'text' ? words.source : start?.dayOnly ? words.day : null};
    });
  }
  return {resolve, occurred, mentioned, timeline};
})();
