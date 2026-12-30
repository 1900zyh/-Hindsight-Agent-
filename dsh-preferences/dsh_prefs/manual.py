"""A coalesced manual request for the existing singleton preference worker."""
import json
import time
import uuid

if __package__:
    from . import facts, learning, prefs, queue_review
else:
    import facts, learning, prefs


ACTIVE = ('ready','retry','running','waiting','paused')


def ensure(db):
    learning._ensure(db)
    db.execute('''CREATE TABLE IF NOT EXISTS manual_extraction (
        id INTEGER PRIMARY KEY CHECK(id=1),token TEXT,requested REAL,scan_started REAL,
        scan_done REAL,finished REAL,error TEXT)''')
    db.execute('CREATE TABLE IF NOT EXISTS manual_jobs (id TEXT PRIMARY KEY)')
    db.execute('CREATE TABLE IF NOT EXISTS manual_items (id TEXT PRIMARY KEY,status TEXT)')
    db.execute('''CREATE TABLE IF NOT EXISTS manual_options (
        id INTEGER PRIMARY KEY CHECK(id=1),token TEXT,mode TEXT,scanned INTEGER DEFAULT 0)''')


def _remaining(db):
    return db.execute("SELECT count(*) FROM manual_jobs m JOIN learning_jobs j ON j.id=m.id "
                      "WHERE j.status IN ('ready','retry','running','waiting','paused')").fetchone()[0]


def request(mode='incremental'):
    """Queue a request only. The web worker never runs scans or model calls."""
    if mode not in ('full','incremental') or not isinstance(mode,str):
        raise ValueError('invalid_mode')
    if not facts.mode() or not learning.enabled() or not prefs.enabled():
        raise ValueError('extraction_paused')
    with prefs._db(True) as db:
        ensure(db)
        if not prefs._enabled(db) or not db.execute('SELECT enabled FROM learning_config').fetchone()[0]:
            raise ValueError('extraction_paused')
        old=db.execute('SELECT * FROM manual_extraction WHERE id=1').fetchone()
        options=db.execute('SELECT * FROM manual_options WHERE id=1').fetchone()
        old_mode=options['mode'] if old and options and options['token']==old['token'] else 'incremental'
        unfinished=bool(old and not old['finished'] and (not old['scan_done'] or _remaining(db)))
        if unfinished and old_mode!=mode:
            raise ValueError('extraction_busy')
        if unfinished:
            token=old['token']
            db.execute("UPDATE manual_extraction SET error='' WHERE token=?",(token,))
        else:
            token=uuid.uuid4().hex
            db.execute('DELETE FROM manual_jobs')
            db.execute('DELETE FROM manual_items')
            db.execute("DELETE FROM learning_meta WHERE key='manual_result'")
            db.execute("INSERT INTO manual_jobs SELECT id FROM learning_jobs WHERE source IN ('fact','control') "
                       "AND status IN ('ready','retry','running')")
            db.execute('INSERT INTO manual_items SELECT id,status FROM items')
            db.execute('INSERT OR REPLACE INTO manual_extraction VALUES (1,?,?,0,0,0,?)',
                       (token,time.time(),''))
            db.execute('INSERT OR REPLACE INTO manual_options VALUES (1,?,?,0)',(token,mode))
            if mode=='full':
                facts.ensure(db)
                db.execute('DELETE FROM fact_full_windows')
    if __package__:
        from . import service
    else:
        import service
    if not service.start():
        with prefs._db(True) as db:
            db.execute("UPDATE manual_extraction SET error='worker_unavailable' WHERE token=?",(token,))
    return status()


def tick():
    """The existing daemon consumes the request, without resetting API cooldown."""
    with prefs._db(True) as db:
        ensure(db)
        row=db.execute('SELECT * FROM manual_extraction WHERE id=1').fetchone()
        if not row or row['scan_done'] or row['error'] or not prefs._enabled(db):
            return False
        first=not row['scan_started']
        token=row['token']
        options=db.execute('SELECT * FROM manual_options WHERE id=1 AND token=?',(token,)).fetchone()
        full=bool(options and options['mode']=='full')
        if first:
            db.execute('UPDATE manual_extraction SET scan_started=? WHERE token=?',(time.time(),token))
    try:
        result=facts.scan_once(poll=first,historical=True) if full else facts.scan_once(poll=first)
        with prefs._db(True) as db:
            current=db.execute('SELECT token FROM manual_extraction WHERE id=1').fetchone()
            if not current or current[0]!=token:
                return True
            db.execute('UPDATE manual_options SET scanned=scanned+? WHERE id=1 AND token=?',
                       (result.get('facts',0),token))
            windows='fact_full_windows' if full else 'fact_windows'
            db.execute("INSERT OR IGNORE INTO manual_jobs SELECT id FROM learning_jobs "
                       "WHERE source IN ('fact','control') AND status IN ('ready','retry','running')")
            if result['errors']:
                db.execute("UPDATE manual_extraction SET error='scan_failed' WHERE token=?",(token,))
            elif not db.execute('SELECT 1 FROM '+windows+' WHERE end>0 LIMIT 1').fetchone():
                db.execute("INSERT OR IGNORE INTO manual_jobs SELECT id FROM learning_jobs "
                           "WHERE source IN ('fact','control') AND status IN ('ready','retry','running')")
                db.execute('UPDATE manual_extraction SET scan_done=? WHERE token=?',(time.time(),token))
        return True
    except Exception:
        with prefs._db(True) as db:
            db.execute("UPDATE manual_extraction SET error='scan_failed' WHERE token=?",(token,))
        return True


def status():
    """Fixed public fields only. Never expose project IDs, texts, paths or tokens."""
    now=time.time()
    with prefs._db() as db:
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='manual_extraction'").fetchone()
        result=dict(version=1,state='idle',requestedAt=0,retryAt=0,total=0,pending=0,processed=0,
                    newCandidates=0,newActive=0,error='',retryReason='',mode='incremental',
                    defaultMode='full',scanned=0,finishedAt=0)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_meta'").fetchone():
            completed=db.execute("SELECT value FROM learning_meta WHERE key='manual_full_completed'").fetchone()
            if completed:
                result['defaultMode']='incremental'
        configured=db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_config'").fetchone()
        enabled=bool(prefs._enabled(db) and configured and db.execute('SELECT enabled FROM learning_config').fetchone()[0])
        if not enabled:
            result['state']='paused'
        if not exists:
            return queue_review.decorate(db,result)
        run=db.execute('SELECT * FROM manual_extraction WHERE id=1').fetchone()
        if not run:
            return queue_review.decorate(db,result)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='manual_options'").fetchone():
            options=db.execute('SELECT * FROM manual_options WHERE id=1 AND token=?',(run['token'],)).fetchone()
            if options:
                result.update(mode=options['mode'],scanned=options['scanned'])
        if run['finished']:
            saved=db.execute("SELECT value FROM learning_meta WHERE key='manual_result'").fetchone()
            if saved:
                saved={**result,**json.loads(saved[0])}
                saved['defaultMode']=result['defaultMode']
                saved['finishedAt']=round(run['finished']*1000)
                if not enabled:
                    saved.update(state='paused',retryAt=0)
                return queue_review.decorate(db,saved)
        total=db.execute('SELECT count(*) FROM manual_jobs').fetchone()[0]
        remaining=_remaining(db)
        processed=db.execute("SELECT count(*) FROM manual_jobs m JOIN learning_jobs j ON j.id=m.id WHERE j.status='done'").fetchone()[0]
        touched=('EXISTS(SELECT 1 FROM learning_proofs p JOIN manual_jobs m ON m.id=p.source_id '
                 'WHERE p.topic=i.topic AND p.scope=i.scope)')
        new_candidates=db.execute("SELECT count(*) FROM items i WHERE i.status='candidate' AND "+touched+
            ' AND NOT EXISTS(SELECT 1 FROM manual_items b WHERE b.id=i.id)').fetchone()[0]
        new_active=db.execute("SELECT count(*) FROM items i WHERE i.status='active' AND "+touched+
            " AND NOT EXISTS(SELECT 1 FROM manual_items b WHERE b.id=i.id AND b.status='active')").fetchone()[0]
        cooldown=db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()
        retry=float(cooldown[0]) if cooldown else 0
        reason_row=db.execute("SELECT value FROM learning_meta WHERE key='api_cooldown_reason'").fetchone()
        if not reason_row:
            reason_row=db.execute("SELECT value FROM learning_meta WHERE key='last_error'").fetchone()
        reasons=getattr(learning,'RETRY_REASONS',('rate_limited','auth_error','transport_error','credential_error','http_error'))
        retry_reason=reason_row[0] if reason_row and reason_row[0] in reasons else ''
        running=db.execute("SELECT 1 FROM manual_jobs m JOIN learning_jobs j ON j.id=m.id WHERE j.status='running' LIMIT 1").fetchone()
        if retry<=now:
            retry,retry_reason=0,''
            due=db.execute("SELECT 1 FROM manual_jobs m JOIN learning_jobs j ON j.id=m.id "
                           "WHERE j.status IN ('ready','retry') AND j.next_attempt<=? LIMIT 1",(now,)).fetchone()
            if not due and not running:
                future=db.execute("SELECT j.next_attempt,j.reason FROM manual_jobs m JOIN learning_jobs j ON j.id=m.id "
                                  "WHERE j.status IN ('ready','retry') AND j.next_attempt>? ORDER BY j.next_attempt LIMIT 1",(now,)).fetchone()
                if future:
                    retry,retry_reason=future[0],future[1] if future[1] in reasons else ''
        if not enabled:
            state='paused'
        elif run['error']:
            state='error'
        elif not run['scan_done']:
            state='checking'
        elif remaining and retry>now and not running:
            state='waiting'
        elif remaining:
            state='extracting'
        else:
            state='completed'
        error=run['error']
        if state in ('checking','extracting','waiting') and now-run['requested']>90:
            if __package__:
                from . import service
            else:
                import service
            if not service._worker_locked():
                state,error='error','worker_unavailable'
        result.update(state=state,requestedAt=round(run['requested']*1000),retryAt=round(retry*1000) if state=='waiting' else 0,
                      total=total,pending=remaining,processed=processed,newCandidates=new_candidates,newActive=new_active,error=error,
                      retryReason=retry_reason if state=='waiting' else '')
        return queue_review.decorate(db,result)


def finish():
    snapshot=status()
    if snapshot['state']!='completed':
        return
    with prefs._db(True) as db:
        run=db.execute('SELECT * FROM manual_extraction WHERE id=1').fetchone()
        if (run and not run['finished'] and run['scan_done'] and not run['error']
                and not _remaining(db) and round(run['requested']*1000)==snapshot['requestedAt']):
            db.execute('UPDATE manual_extraction SET finished=? WHERE id=1',(time.time(),))
            db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('manual_result',?)",(json.dumps(snapshot),))
            if snapshot['mode']=='full':
                db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('manual_full_completed',?)",(str(time.time()),))
