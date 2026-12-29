"""Incremental project facts and on-demand verification of user evidence."""
from collections import OrderedDict
from datetime import datetime, timezone
import http.client
import json
import re
import sqlite3
import time
from urllib.parse import quote, urlencode

if __package__:
    from . import collector, learning, llm, prefs, project
else:
    import collector, learning, llm, prefs, project

PREFIX = '/v1/default/banks'
PAGE = 100


def request(path):
    connection = http.client.HTTPConnection('127.0.0.1', 8888, timeout=4)
    try:
        connection.request('GET', path, headers={'Accept': 'application/json'})
        response = connection.getresponse()
        data = response.read(8 * 1024 * 1024 + 1)
        if response.status != 200 or len(data) > 8 * 1024 * 1024:
            raise ValueError('fact_api_error')
        result = json.loads(data)
        if not isinstance(result, dict):
            raise ValueError('fact_api_shape')
        return result
    finally:
        connection.close()


def ensure(db):
    learning._ensure(db)
    db.execute('''CREATE TABLE IF NOT EXISTS fact_sources (
        bank TEXT, memory TEXT, revision TEXT, document TEXT, session TEXT,
        job TEXT, occurred REAL, checked REAL, valid INTEGER, mentioned REAL, PRIMARY KEY(bank,memory))''')
    db.execute('''CREATE TABLE IF NOT EXISTS fact_windows (
        bank TEXT PRIMARY KEY, watermark REAL, start REAL, end REAL, offset INTEGER,
        full INTEGER, audit REAL, last_poll REAL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS fact_support (
        item TEXT, job TEXT, explicit INTEGER, verified INTEGER, PRIMARY KEY(item,job))''')
    db.execute('''CREATE TABLE IF NOT EXISTS fact_verification (
        job TEXT, topic TEXT, scope TEXT, evidence BLOB, occurred REAL, PRIMARY KEY(job,topic,scope))''')
    db.execute('CREATE TABLE IF NOT EXISTS fact_candidates (job TEXT PRIMARY KEY,payload BLOB)')
    db.execute('CREATE TABLE IF NOT EXISTS fact_diagnostics (job TEXT PRIMARY KEY,stage TEXT,outcome TEXT,updated REAL)')
    db.execute('''CREATE TABLE IF NOT EXISTS fact_controls (
        session TEXT,turn TEXT,start REAL,end REAL,private INTEGER,PRIMARY KEY(session,turn))''')


def mode():
    with prefs._db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_meta'").fetchone():
            return False
        row = db.execute("SELECT value FROM learning_meta WHERE key='input_source'").fetchone()
        return bool(row and row[0] == 'project_facts')


def activate():
    with prefs._db(True) as db:
        ensure(db)
        if not prefs._enabled(db):
            return 0
        db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('input_source','project_facts')")
        db.execute("UPDATE learning_jobs SET status='cancelled',payload=NULL,reason='replaced_by_facts' "
                   "WHERE source IN ('scan','hook') AND status IN ('waiting','ready','retry','running','paused')")
        db.execute('DELETE FROM learning_context')


def control_turn(session,turn,*,private=False,stop=False):
    with prefs._db(True) as db:
        ensure(db)
        key=(prefs._key(session),prefs._key(turn))
        old=db.execute('SELECT * FROM fact_controls WHERE session=? AND turn=?',key).fetchone()
        now=time.time()
        db.execute('INSERT OR REPLACE INTO fact_controls VALUES (?,?,?,?,?)',
                   (*key,old['start'] if old else now,now if stop else 0,int(bool(private or (old and old['private'])))))
        if private:
            # Recheck a bounded overlap when later facts arrive for this turn.
            for item in db.execute('SELECT job FROM fact_sources WHERE session=? AND valid=1 AND occurred>=?',
                                   (session,(old['start'] if old else now)-300)).fetchall():
                invalidate(db,item['job'])


def _iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


def _time(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError, OverflowError):
        return 0


def _catalog(fetch):
    result, offset = [], 0
    while True:
        data = fetch(PREFIX + '?' + urlencode(dict(limit=100, offset=offset)))
        rows, total = data.get('banks'), data.get('total')
        if (not isinstance(rows, list) or type(total) is not int or total < offset + len(rows)
                or (not rows and offset < total)):
            raise ValueError('fact_catalog_shape')
        result.extend(r for r in rows if isinstance(r, dict) and isinstance(r.get('bank_id'), str)
                      and re.fullmatch(r'codex[-:][^/\\\x00-\x1f]+', r['bank_id']))
        offset += len(rows)
        if offset >= total:
            return result


def invalidate(db, job):
    db.execute("UPDATE learning_jobs SET status='cancelled',payload=NULL,reason='source_invalid' WHERE id=?", (job,))
    db.execute('DELETE FROM learning_proofs WHERE source_id=?', (job,))
    db.execute('DELETE FROM fact_verification WHERE job=?',(job,))
    db.execute('DELETE FROM fact_candidates WHERE job=?',(job,))
    db.execute('DELETE FROM learning_suspensions WHERE id=?',(job,))
    db.execute('DELETE FROM fact_diagnostics WHERE job=?',(job,))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='comparison_archive_sources'").fetchone():
        db.execute('DELETE FROM comparison_archives WHERE id IN '
                   '(SELECT archive FROM comparison_archive_sources WHERE job=?)',(job,))
        db.execute('DELETE FROM comparison_archive_sources WHERE archive NOT IN (SELECT id FROM comparison_archives)')
    # Only retract a value created solely by these fact sources. Baseline and
    # manually edited preferences are never removed as a side effect.
    items = db.execute('SELECT i.* FROM items i JOIN fact_support s ON s.item=i.id WHERE s.job=?', (job,)).fetchall()
    db.execute('DELETE FROM fact_support WHERE job=?', (job,))
    for item in items:
        managed=('项目事实已匹配用户原话','项目事实待核验，候选仅供审核','已核验的三个独立项目事实',
                 '与已有偏好存在补充，保留原项并等待审核','与已有偏好存在冲突，保留原项并等待审核')
        if item['manual'] or item['reason'] not in managed:
            continue
        remaining=db.execute('SELECT s.*,j.project FROM fact_support s JOIN learning_jobs j ON j.id=s.job WHERE s.item=?',
                             (item['id'],)).fetchall()
        if not remaining and item['reason'] in managed:
            prefs._forget(db, item)
        elif remaining:
            owners={r['project'] for r in remaining if r['verified']}
            db.execute('DELETE FROM evidence WHERE id=?',(item['id'],))
            for owner in owners:
                db.execute('INSERT OR IGNORE INTO evidence VALUES (?,?)',(item['id'],owner))
            if item['status']=='active' and len(owners)<3 and not any(r['explicit'] and r['verified'] for r in remaining):
                if not prefs._is_local(db,item['id']):
                    prefs._queue(db,item['id'])
                db.execute("UPDATE items SET status='candidate',reason='项目事实待核验，候选仅供审核',score=81 WHERE id=?",(item['id'],))


def _ingest(bank, name, row, registry, generation):
    if not isinstance(row, dict) or not isinstance(row.get('id'), str):
        raise ValueError('fact_shape')
    mid, document = row['id'], row.get('document_id')
    digest = prefs._key(row.get('text'), document, row.get('updated_at'), row.get('state'),
                        row.get('metadata'), row.get('occurred_start'), row.get('mentioned_at'))
    with prefs._db(True) as db:
        ensure(db)
        if not learning.enabled_value(db):
            return 0
        old = db.execute('SELECT * FROM fact_sources WHERE bank=? AND memory=?', (bank,mid)).fetchone()
        if old and old['revision'] == digest:
            db.execute('UPDATE fact_sources SET checked=? WHERE bank=? AND memory=?', (generation,bank,mid))
            previous=db.execute('SELECT status,reason FROM learning_jobs WHERE id=?',(old['job'],)).fetchone()
            if not (previous and previous['status']=='cancelled' and previous['reason']=='paused'):
                return 0
        if old and old['job'] and old['revision']!=digest:
            invalidate(db, old['job'])
        metadata = row.get('metadata') or {}
        session = document.removeprefix('conversation:') if isinstance(document,str) else ''
        valid = (row.get('state', 'valid') == 'valid' and row.get('fact_type') in ('world','experience')
                 and isinstance(document,str) and document.startswith('conversation:')
                 and isinstance(metadata,dict) and metadata.get('harness') == 'codex'
                 and metadata.get('source') == 'chat' and session in registry
                 and not document.startswith('pref-')
                 and 'codex-personal-preference' not in (row.get('tags') or []))
        raw=row.get('text','')
        if not isinstance(raw,str):
            raw=''
        raw=re.sub(r'^REF-ID:\s*\S+\s*','',raw)
        raw=re.split(r'\s*\|\s*(?:When|Involving|Where|To)\s*:',raw,maxsplit=1)[0]
        clean = llm.prepare(raw) if valid else ''
        event = _time(row.get('occurred_start'))
        # Mention time allows ordering candidates, never manufactures a known event time.
        occurred = event or _time(row.get('mentioned_at'))
        valid = bool(valid and clean and 0 < occurred <= time.time()+300 and len(clean) <= 7500)
        private=db.execute('SELECT 1 FROM fact_controls WHERE session=? AND private=1 AND start-300<=? '
                           'AND (end=0 OR end+300>=?) LIMIT 1',(prefs._key(session),occurred,occurred)).fetchone()
        if private:
            valid=False
        job = prefs._key('fact',bank,mid,digest) if valid else ''
        if valid and prefs._enabled(db):
            owner = project.key(registry[session]['cwd'])
            db.execute('''INSERT OR IGNORE INTO learning_jobs
                (id,session,turn,project,project_name,payload,status,occurred,created,source,chunked)
                VALUES (?,?,?,?,?,?,'ready',?,?,'fact',?)''',
                (job,prefs._key('fact-batch',bank),prefs._key(document),owner,name[:80],
                 learning._seal(clean),occurred,time.time(),int(not event)))
            db.execute("UPDATE learning_jobs SET status='ready',payload=?,lease=0,reason='recovered_after_pause' "
                       "WHERE id=? AND status='cancelled' AND reason='paused'",(learning._seal(clean),job))
        db.execute('INSERT OR REPLACE INTO fact_sources VALUES (?,?,?,?,?,?,?,?,?,?)',
                   (bank,mid,digest,document or '',session,job,occurred,generation,int(valid),_time(row.get('mentioned_at'))))
        return int(valid)


def repair_paused_once():
    with prefs._db(True) as db:
        ensure(db)
        if not prefs._enabled(db) or not learning.enabled_value(db):return
        if db.execute("SELECT 1 FROM learning_meta WHERE key='pause_repair_v1'").fetchone():return
        db.execute('UPDATE fact_windows SET watermark=0,start=0,end=0,offset=0,audit=0,last_poll=0')
        db.execute("INSERT INTO learning_meta VALUES ('pause_repair_v1',?)",(str(time.time()),))


def diagnostic(job,stage,*,lease=None):
    allowed={'discovery_empty','candidate_found','origin_missing','verification_rejected','verification_ambiguous',
             'verified','active','candidate','unchanged','older_evidence','removed','manual_protected','retracted','ambiguous_retraction'}
    if stage not in allowed:raise ValueError('Unknown diagnostic stage')
    with prefs._db(True) as db:
        ensure(db)
        if lease is not None and not _owned(db,dict(id=job,lease=lease)):
            return
        db.execute('INSERT OR REPLACE INTO fact_diagnostics VALUES (?,?,?,?)',(job,stage,'',time.time()))


def _owned(db,job):
    current=db.execute('SELECT status,lease FROM learning_jobs WHERE id=?',(job['id'],)).fetchone()
    return bool(current and current['status']=='running' and current['lease']==job.get('lease'))


def scan_once(*, fetch=None, registry=None, pages_per_bank=2, force=False, poll=False):
    fetch = fetch or request
    counts = dict(banks=0, facts=0, queued=0, errors=0)
    if not learning.enabled() or not prefs.enabled():
        return counts
    try:
        registry = {r['id']:r for r in (collector._registry() if registry is None else registry)}
        banks = _catalog(fetch)
    except (OSError, ValueError, sqlite3.Error, http.client.HTTPException):
        counts['errors'] = 1
        banks = []
    for bank in banks:
        bid = bank['bank_id']
        try:
            now = time.time()
            with prefs._db(True) as db:
                ensure(db)
                if not learning.enabled_value(db):
                    return counts
                window = db.execute('SELECT * FROM fact_windows WHERE bank=?',(bid,)).fetchone()
                if window and not window['end'] and not force and not poll and now-window['last_poll'] < 60:
                    continue
                if not window or not window['end']:
                    watermark = window['watermark'] if window else 0
                    audit = window['audit'] if window else 0
                    full = int(force or now-audit >= 3600)
                    start = 0 if full else max(0,watermark-300)
                    db.execute('INSERT OR REPLACE INTO fact_windows VALUES (?,?,?,?,?,?,?,?)',
                               (bid,watermark,start,now,0,full,audit,now))
                window = dict(db.execute('SELECT * FROM fact_windows WHERE bank=?',(bid,)).fetchone())
            counts['banks'] += 1
            for _ in range(pages_per_bank):
                params = dict(limit=PAGE, offset=window['offset'], time_field='updated_at',
                              start_date=_iso(window['start']),end_date=_iso(window['end']))
                data = fetch(PREFIX+'/'+quote(bid,safe='')+'/memories/list?'+urlencode(params))
                rows,total = data.get('items'),data.get('total')
                if (not isinstance(rows,list) or type(total) is not int or total < 0
                        or (not rows and window['offset'] < total)):
                    raise ValueError('fact_page_shape')
                for row in rows:
                    counts['facts'] += 1
                    counts['queued'] += _ingest(bid,bank.get('name',bid),row,registry,window['end'])
                window['offset'] += len(rows)
                with prefs._db(True) as db:
                    if not learning.enabled_value(db):
                        return counts
                    if window['offset'] >= total:
                        if window['full']:
                            missing = db.execute('SELECT job FROM fact_sources WHERE bank=? AND checked<? AND valid=1',
                                                 (bid,window['end'])).fetchall()
                            for item in missing:
                                invalidate(db,item['job'])
                            db.execute('UPDATE fact_sources SET valid=0 WHERE bank=? AND checked<?', (bid,window['end']))
                        db.execute('UPDATE fact_windows SET watermark=?,end=0,offset=0,audit=?,last_poll=? WHERE bank=?',
                                   (window['end'],window['end'] if window['full'] else window['audit'],now,bid))
                        break
                    db.execute('UPDATE fact_windows SET offset=? WHERE bank=?',(window['offset'],bid))
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, http.client.HTTPException):
            counts['errors'] += 1
    with prefs._db(True) as db:
        ensure(db)
        for key,value in dict(fact_scan_at=time.time(),fact_scan_errors=counts['errors'],fact_scan_banks=counts['banks']).items():
            db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)',(key,str(value)))
    return counts


def source(job):
    with prefs._db() as db:
        ensure(db)
        row = db.execute('SELECT * FROM fact_sources WHERE job=? AND valid=1',(job,)).fetchone()
        return dict(row) if row else None


def originals(info, evidence, *, registry=None, recent=False):
    """Open just the source session on demand, return a few matched user messages."""
    rows = collector._registry() if registry is None else registry
    record = next((r for r in rows if r['id']==info['session']),None)
    if not record:
        return []
    path = collector._path(record['rollout_path'])
    if path.stat().st_size > 64*1024*1024:
        return []
    turns, current, verified = OrderedDict(), '', False
    with path.open(encoding='utf8') as stream:
        for line in stream:
            item = json.loads(line)
            p,kind = item.get('payload',{}),item.get('type')
            if kind=='session_meta':
                verified = p.get('id')==info['session']
                if not verified:
                    return []
            if not verified:
                continue
            if kind=='event_msg' and p.get('type')=='task_started':
                current=p.get('turn_id','')
                turns[current]={'texts':[], 'complete':False,'automatic':collector._automatic(p),'at':_time(item.get('timestamp'))}
            if kind=='turn_context' and current in turns:
                turns[current]['automatic'] |= collector._automatic(p)
            if current not in turns:
                continue
            turn=turns[current]
            if kind=='event_msg' and p.get('type') in ('task_complete','turn_aborted','task_aborted'):
                turn['complete']=p['type']=='task_complete'
            if kind=='response_item' and p.get('type')=='message' and p.get('role')=='user':
                text='\n'.join(c.get('text','') for c in p.get('content',[]) if c.get('type')=='input_text')
                if llm._OPT_OUT.search(text) and not llm._ENVELOPE.search(text):
                    turn['automatic']=True
                clean=llm.prepare(text)
                if clean and len(clean)<=7500:
                    turn['texts'].append((clean,_time(item.get('timestamp'))))
            if kind=='response_item' and p.get('type')=='message' and p.get('role')=='assistant' and p.get('phase')=='final':
                turn['complete']=True
    def tokens(s):
        result=set(re.findall(r'[a-z]{3,}',s.lower()))
        for word in re.findall(r'[\u3400-\u9fff]+',s):
            result.update(word[i:i+2] for i in range(len(word)-1))
        return result
    target=tokens(evidence)
    candidates=[]
    for tid,turn in turns.items():
        if not turn['complete'] or turn['automatic']:
            continue
        for text,at in turn['texts']:
            # Extraction timestamps can precede the persisted user message.
            # Use a bounded tolerance, then use the verified original timestamp
            # for conflict ordering rather than trusting the extracted date.
            tolerance=0 if recent else 900
            if not at or at>(info.get('mentioned') or info['occurred'])+tolerance:
                continue
            terms=tokens(text)
            common=len(terms&target)
            overlap=common/max(1,min(len(terms),len(target)))
            distance=abs(at-info['occurred'])
            if recent or (overlap>=.25 and common>=3) or distance<5:
                candidates.append((overlap,-distance,dict(id=prefs._key('origin',info['session'],tid,text),text=text,at=at)))
    return [r[2] for r in sorted(candidates,key=lambda r:(r[0],r[1]),reverse=True)[:4]]


def control_context(job):
    """Resolve an explicit 'previous preference' reference without scanning all chats."""
    text=learning._unseal(job['payload'])
    if not re.search(r'刚才|上[一条个]|前[一条个]|那条|previous|last ',text,re.I):
        return []
    registry=collector._registry()
    record=next((r for r in registry if prefs._key(r['id'])==job['session']),None)
    if not record:
        return []
    info=dict(session=record['id'],occurred=job['occurred'],mentioned=job['occurred'])
    rows=originals(info,'',registry=registry,recent=True)
    rows=sorted((r for r in rows if r['text']!=text and r['at']<job['occurred']),key=lambda r:r['at'])[-3:]
    return [{'id':r['id'],'text':r['text']} for r in rows]


def verify(rows, jobs, *, extractor=None, resolve=None):
    """Only candidate-bearing facts trigger an on-demand source verification."""
    extract = extractor or llm.extract
    resolve = resolve or originals
    result=[]
    cache={}
    leases={job['id']:job.get('lease') for job in jobs}
    for row in rows:
        lease=leases.get(row['source_id'])
        if lease is not None:
            with prefs._db() as db:
                if not _owned(db,dict(id=row['source_id'],lease=lease)):
                    continue
        info=source(row['source_id'])
        if not info:
            continue
        provisional=dict(row,explicit=False,action='upsert',verified=False)
        try:
            messages=resolve(info,row['evidence'])
        except (OSError,ValueError,KeyError,TypeError):
            messages=[]
        if not messages:
            diagnostic(row['source_id'],'origin_missing',lease=lease)
            result.append(provisional)
            continue
        key=tuple(m['id'] for m in messages)
        if key not in cache:
            cache[key]=extract([{'id':m['id'],'text':m['text']} for m in messages])
        origin_rows=cache[key]
        matched=[]
        for candidate in origin_rows:
            if candidate['scope'] != row['scope']:
                continue
            same=(candidate['topic']==row['topic'] or learning._equivalent(candidate['text'],row['text']))
            if same:
                matched.append(candidate)
        if len(matched)==1:
            diagnostic(row['source_id'],'verified',lease=lease)
            match=matched[0]
            origin=next(m for m in messages if m['id']==match['source_id'])
            # Use the source-backed wording, preserving any conditions absent in facts.
            result.append(dict(match,source_id=row['source_id'],evidence=row['evidence'],verified=True,
                               original_evidence=match['evidence'],event_time=origin['at']))
        else:
            diagnostic(row['source_id'],'verification_ambiguous' if origin_rows else 'verification_rejected',lease=lease)
            # A readable source that yields no corresponding user preference
            # contradicts the summary. Do not retain the disproved candidate.
            if origin_rows:
                result.append(provisional)
    return result


def analyze(messages, jobs, *, extractor=None):
    """Keep successful first-stage results encrypted across verifier retries."""
    pending=[]
    rows=[]
    with prefs._db(True) as db:
        ensure(db)
        for message in messages:
            cached=db.execute('SELECT payload FROM fact_candidates WHERE job=?',(message['id'],)).fetchone()
            if cached:
                rows.extend(json.loads(learning._unseal(cached[0])))
            else:
                pending.append(message)
    if pending:
        found=extractor(pending) if extractor else llm.extract(pending,facts=True)
        owned=set()
        indexed={job['id']:job for job in jobs}
        with prefs._db(True) as db:
            for message in pending:
                if not _owned(db,indexed[message['id']]):
                    continue
                owned.add(message['id'])
                subset=[row for row in found if row['source_id']==message['id']]
                db.execute('INSERT OR REPLACE INTO fact_candidates VALUES (?,?)',
                           (message['id'],learning._seal(json.dumps(subset,ensure_ascii=False))))
                db.execute('INSERT OR REPLACE INTO fact_diagnostics VALUES (?,?,?,?)',
                           (message['id'],'candidate_found' if subset else 'discovery_empty','',time.time()))
        rows.extend(row for row in found if row['source_id'] in owned)
    return verify(rows,jobs)
