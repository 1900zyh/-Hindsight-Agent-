"""Independent preference comparison, guarded by local revisions and evidence rules."""
import json
import time
import unicodedata

if __package__:
    from . import learning, llm, prefs
else:
    import learning, llm, prefs


REASONS={'supplement':'与已有偏好存在补充，保留原项并等待审核',
         'conflict':'与已有偏好存在冲突，保留原项并等待审核'}


def ensure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS comparison_links (
        job TEXT,row_key TEXT,target TEXT,relation TEXT,created REAL,PRIMARY KEY(job,row_key))''')
    db.execute('''CREATE TABLE IF NOT EXISTS comparison_archives (
        id TEXT PRIMARY KEY,target TEXT,relation TEXT,payload BLOB,created REAL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS comparison_sweeps (
        id TEXT PRIMARY KEY,revision TEXT,next_attempt REAL DEFAULT 0)''')
    db.execute('''CREATE TABLE IF NOT EXISTS comparison_archive_sources (
        archive TEXT,job TEXT,PRIMARY KEY(archive,job))''')


def snapshot(db):
    return [dict(r) for r in db.execute('SELECT i.*,EXISTS(SELECT 1 FROM local_items l WHERE l.id=i.id) AS local_only '
                                       'FROM items i ORDER BY i.id')]


def signature(items):
    return prefs._key(items)


def check(db, expected):
    if signature(snapshot(db))!=expected:
        raise llm.ModelError('comparison_stale')


def eligible(item):
    # Local-only values and unsafe manual literals never leave this machine.
    return not item.get('local_only') and all(llm._safe_output(item[key]) and
        llm.prepare(item[key])==unicodedata.normalize('NFKC',item[key]).strip() for key in ('text','scope'))


def public(item):
    return dict(id=item['id'],text=llm.prepare(item['text']),scope=llm.prepare(item['scope']))


def guard(jobs=()):
    with prefs._db() as db:
        if not learning.enabled_value(db):
            raise llm.ModelError('comparison_stale')
        cooldown=db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()
        if cooldown and float(cooldown[0])>time.time():
            raise llm.ModelError('rate_limited',max(1,int(float(cooldown[0])-time.time())))
        for job in jobs:
            current=db.execute('SELECT status,lease FROM learning_jobs WHERE id=?',(job['id'],)).fetchone()
            if not current or current['status']!='running' or current['lease']!=job['lease']:
                raise llm.ModelError('comparison_stale')


def decisions(proposals, existing, *, comparer=None, jobs=()):
    """Inspect all pages. A limit never silently discards a possible match."""
    comparer=comparer or llm.compare
    result={p['id']:dict(id=p['id'],match='',relation='distinct') for p in proposals}
    priority={'distinct':0,'duplicate':1,'covered':1,'supplement':2,'conflict':3}
    indexed={e['id']:e for e in existing}
    for start in range(0,max(1,len(existing)),24):
        page=existing[start:start+24]
        guard(jobs)
        for decision in comparer([public(p) for p in proposals],[public(e) for e in page]):
            previous=result[decision['id']]
            rank=priority[decision['relation']]
            old_rank=priority[previous['relation']]
            target=indexed.get(decision['match'],{})
            old_target=indexed.get(previous['match'],{})
            if rank>old_rank or (rank==old_rank and target.get('manual',0)>old_target.get('manual',0)):
                result[decision['id']]=decision
    return result


def plan(rows, jobs, *, comparer=None):
    with prefs._db() as db:
        items=snapshot(db)
    expected=signature(items)
    planned=[]
    references=list(items)
    for start in range(0,len(rows),8):
        proposals=[dict(row,id='proposal-'+str(start+index)) for index,row in enumerate(rows[start:start+8])]
        found={}
        pending=[]
        for proposal in proposals:
            exact=next((e for e in references if e.get('status')=='active' and
                        e['text']==proposal['text'] and e['scope']==proposal['scope']),None)
            if exact:
                found[proposal['id']]=dict(id=proposal['id'],match=exact['id'],relation='duplicate')
            elif eligible(proposal):
                pending.append(proposal)
            else:
                found[proposal['id']]=dict(id=proposal['id'],match='',relation='distinct')
        scopes={p['scope'] for p in pending}
        same_scope=[e for e in references if e['scope'] in scopes and eligible(e)]
        if pending and (same_scope or len(pending)>1):
            found.update(decisions(pending,same_scope,comparer=comparer,jobs=jobs))
        else:
            found.update({p['id']:dict(id=p['id'],match='',relation='distinct') for p in pending})
        for proposal,row in zip(proposals,rows[start:start+8]):
            planned.append(dict(row,_proposal=proposal['id'],_decision=found[proposal['id']]))
            references.append(dict(proposal,manual=0,local_only=0))
    return planned,expected


def route(db, row, resolved):
    decision=row.get('_decision',{})
    relation=decision.get('relation','distinct')
    target_id=decision.get('match','')
    if target_id.startswith('proposal-'):
        target_id=resolved.get(target_id,'')
    target=db.execute('SELECT * FROM items WHERE id=?',(target_id,)).fetchone()
    if not target or relation=='distinct':
        return None
    row['_target']=target['id']
    row['_source_topic']=learning._identity(row)[0]
    if relation in ('duplicate','covered'):
        if row['action']=='upsert' and (target['status']=='active' or relation=='covered'):
            return 'duplicate'
        if relation=='covered':
            relation='supplement'
        else:
            row['_canonical_topic']=target['topic']
            row['_canonical_stance']=target['stance']
            row['text']=target['text']
    if relation in REASONS:
        row['_review']=relation
        row['_canonical_topic']='llm-review-'+prefs._key(row['scope'],row['text'])[:24]
        row['_canonical_stance']='review'
    return None


def record(db, job, row, item_id):
    ensure(db)
    target=row.get('_target')
    if target:
        db.execute('INSERT OR REPLACE INTO comparison_links VALUES (?,?,?,?,?)',
                   (job['id'],prefs._key(row['evidence'],row['_proposal']),target,
                    row['_decision']['relation'],time.time()))
    return item_id


def _archive(db, item, target, relation):
    detail={'item':dict(item),'evidence':[dict(r) for r in db.execute('SELECT * FROM evidence WHERE id=?',(item['id'],))]}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='fact_support'").fetchone():
        detail['support']=[dict(r) for r in db.execute('SELECT * FROM fact_support WHERE item=?',(item['id'],))]
        for source in detail['support']:
            db.execute('INSERT OR IGNORE INTO comparison_archive_sources VALUES (?,?)',(item['id'],source['job']))
        db.execute('DELETE FROM fact_support WHERE item=?',(item['id'],))
    db.execute('INSERT OR REPLACE INTO comparison_archives VALUES (?,?,?,?,?)',
               (item['id'],target,relation,learning._seal(json.dumps(detail,ensure_ascii=False)),time.time()))
    # Candidate-only archival. No tombstone, project vote or mirror write is created.
    prefs._forget(db,item)


def sweep_once(*, comparer=None, item_id=None):
    """Recheck one unchanged historical candidate against active preferences."""
    with prefs._db(True) as db:
        learning._ensure(db)
        ensure(db)
        if not learning.enabled_value(db):return 0
        cooldown=db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()
        if cooldown and float(cooldown[0])>time.time():return 0
        items=snapshot(db)
        active=[i for i in items if i['status']=='active' and eligible(i)]
        work=None
        for item in items:
            if item_id is not None and item['id']!=item_id:continue
            if item['status']!='candidate' or item['manual'] or not eligible(item):continue
            existing=[i for i in active if i['scope']==item['scope']]
            if not existing:continue
            revision=signature([item]+existing)
            old=db.execute('SELECT * FROM comparison_sweeps WHERE id=?',(item['id'],)).fetchone()
            if old and (old['revision']==revision or old['next_attempt']>time.time()):continue
            work=(item,existing,revision)
            break
        if work is None:return 0
        expected=signature(items)
    item,existing,revision=work
    started=time.monotonic()
    try:
        result=decisions([item],existing,comparer=comparer)[item['id']]
        with prefs._db(True) as db:
            if not learning.enabled_value(db):return 0
            check(db,expected)
            relation=result['relation']
            if relation in ('duplicate','covered'):
                _archive(db,item,result['match'],relation)
            elif relation in REASONS:
                db.execute('UPDATE items SET reason=?,updated=? WHERE id=?',
                           (REASONS[relation],prefs._now(item['updated']),item['id']))
            current=db.execute('SELECT * FROM items WHERE id=?',(item['id'],)).fetchone()
            if current:
                updated=dict(current,local_only=item['local_only'])
                revision=signature([updated]+existing)
            db.execute('INSERT OR REPLACE INTO comparison_sweeps VALUES (?,?,0)',(item['id'],revision))
        prefs.activity.record('learn','duplicate' if relation in ('duplicate','covered') else
                              'comparison_review' if relation in REASONS else 'comparison_done',started)
        return 1
    except llm.ModelError as exc:
        wait=max(60,exc.retry_after,3600 if exc.reason in ('credential_error','auth_error') else 0)
        with prefs._db(True) as db:
            db.execute('INSERT OR REPLACE INTO comparison_sweeps VALUES (?,?,?)',(item['id'],'',time.time()+wait))
            if exc.reason in ('rate_limited','transport_error','http_error','credential_error','auth_error'):
                old=db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()
                deadline=max(time.time()+wait,float(old[0]) if old else 0)
                db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('api_not_before',?)",(str(deadline),))
        prefs.activity.record('learn','llm_retry',started)
        return 0
