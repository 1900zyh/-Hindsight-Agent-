"""Transactional, encrypted LLM inbox and ordered preference updates."""

from datetime import datetime
import hashlib
import json
import re
import sqlite3
import time
import uuid

if __package__:
    from . import llm, prefs
else:
    import llm, prefs


SCHEMA = (
    'CREATE TABLE IF NOT EXISTS learning_config (id INTEGER PRIMARY KEY,enabled INTEGER NOT NULL)',
    'INSERT OR IGNORE INTO learning_config VALUES (1,0)',
    '''CREATE TABLE IF NOT EXISTS learning_turns (
        session TEXT, turn TEXT, state TEXT NOT NULL, PRIMARY KEY(session,turn))''',
    '''CREATE TABLE IF NOT EXISTS learning_jobs (
        id TEXT PRIMARY KEY, session TEXT, turn TEXT, project TEXT, project_name TEXT,
        payload BLOB, status TEXT, occurred REAL, created REAL, attempts INTEGER DEFAULT 0,
        next_attempt REAL DEFAULT 0, lease REAL DEFAULT 0, reason TEXT DEFAULT '',
        source TEXT, chunked INTEGER DEFAULT 0)''',
    'CREATE INDEX IF NOT EXISTS learning_ready ON learning_jobs(status,next_attempt,occurred)',
    '''CREATE TABLE IF NOT EXISTS learning_revisions (
        topic TEXT, scope TEXT, occurred REAL, PRIMARY KEY(topic,scope))''',
    '''CREATE TABLE IF NOT EXISTS learning_tombstones (
        topic TEXT, scope TEXT, fingerprint TEXT, occurred REAL, PRIMARY KEY(topic,scope))''',
    '''CREATE TABLE IF NOT EXISTS learning_proofs (
        source_id TEXT, topic TEXT, scope TEXT, project TEXT, occurred REAL, evidence BLOB,
        action TEXT, PRIMARY KEY(source_id,topic,scope,action))''',
    '''CREATE TABLE IF NOT EXISTS learning_context (
        id TEXT PRIMARY KEY, session TEXT, payload BLOB, occurred REAL)''',
    'CREATE TABLE IF NOT EXISTS learning_meta (key TEXT PRIMARY KEY,value TEXT)',
    'CREATE TABLE IF NOT EXISTS learning_suspensions (id TEXT PRIMARY KEY,state TEXT NOT NULL)',
)


def _ensure(db):
    for statement in SCHEMA:
        db.execute(statement)
    if not db.execute("SELECT 1 FROM learning_meta WHERE key='retry_policy_v2'").fetchone():
        old = db.execute("SELECT value FROM learning_meta WHERE key='last_error'").fetchone()
        # Remove only a positively identified legacy transport-wide lock.
        # Unknown, authentication and real provider rate limits stay intact.
        if old and old[0] in ('transport_error','http_error','timeout'):
            db.execute("DELETE FROM learning_meta WHERE key='api_not_before'")
        db.execute("INSERT INTO learning_meta VALUES ('retry_policy_v2','1')")
    from . import queue_review
    queue_review.migrate_legacy(db)


RETRY_REASONS = frozenset(('rate_limited','auth_error','credential_error','timeout','transport_error',
                          'http_error','configuration_error','invalid_reply','invalid_evidence','truncated_reply',
                          'lost_condition','invalid_comparison','comparison_stale','processing_error'))
GLOBAL_REASONS = frozenset(('rate_limited','auth_error','credential_error'))


def retry_failure(db, exc, reason, wait, stage):
    """Persist enum-only diagnostics. Only genuine shared failures stop the provider."""
    for key, value in (('last_error',reason),('provider_code',getattr(exc,'provider_code','')),
                       ('last_error_stage',stage),('last_error_phase',getattr(exc,'phase','')),
                       ('last_http_status',str(getattr(exc,'http_status',0)))):
        db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)',(key,value))
    if reason in GLOBAL_REASONS:
        old=db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()
        deadline=max(time.time()+wait,float(old[0]) if old else 0)
        db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('api_not_before',?)",(str(deadline),))
        db.execute("INSERT OR REPLACE INTO learning_meta VALUES ('api_cooldown_reason',?)",(reason,))


def enabled():
    with prefs._db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_config'").fetchone():
            return False
        return bool(db.execute('SELECT enabled FROM learning_config WHERE id=1').fetchone()[0])


def configure(value):
    if type(value) is not bool:
        raise ValueError('学习开关必须为布尔值。')
    with prefs._db(True) as db:
        _ensure(db)
        db.execute('UPDATE learning_config SET enabled=? WHERE id=1', (value,))
        if not value:
            pause(db)
        else:
            resume(db)


def _seal(text):
    # DPAPI is provided by the established Windows implementation.
    import win32crypt
    return win32crypt.CryptProtectData(text.encode('utf8'), 'DSH preference learning', None, None, None, 1)


def _unseal(blob):
    import win32crypt
    return win32crypt.CryptUnprotectData(bytes(blob), None, None, None, 1)[1].decode('utf8')


def pause(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_jobs'").fetchone():
        db.execute('CREATE TABLE IF NOT EXISTS learning_suspensions (id TEXT PRIMARY KEY,state TEXT NOT NULL)')
        db.execute("INSERT OR IGNORE INTO learning_suspensions SELECT id,status FROM learning_jobs "
                   "WHERE status IN ('waiting','ready','retry','running')")
        db.execute("UPDATE learning_jobs SET status='paused',lease=0 "
                   "WHERE status IN ('waiting','ready','retry','running')")
        db.execute('DELETE FROM learning_context')


def resume(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_suspensions'").fetchone():
        return
    for row in db.execute('SELECT s.id,s.state,j.session,j.turn FROM learning_suspensions s '
                          "JOIN learning_jobs j ON j.id=s.id WHERE j.status='paused'").fetchall():
        turn=db.execute('SELECT state FROM learning_turns WHERE session=? AND turn=?',(row['session'],row['turn'])).fetchone()
        if turn and turn[0]=='skip':
            db.execute("UPDATE learning_jobs SET status='cancelled',payload=NULL,reason='cancelled' WHERE id=?",(row['id'],))
        else:
            state='retry' if row['state']=='running' else row['state']
            if state=='waiting' and turn and turn[0]=='done':state='ready'
            db.execute('UPDATE learning_jobs SET status=?,lease=0 WHERE id=?',(state,row['id']))
    db.execute('DELETE FROM learning_suspensions')


def edited(db, item):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_jobs'").fetchone():
        return
    db.execute('INSERT OR REPLACE INTO learning_revisions VALUES (?,?,?)',
               (item['topic'], item['scope'], time.time()))


def removed(db, item):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_jobs'").fetchone():
        return
    now = time.time()
    db.execute('INSERT OR REPLACE INTO learning_tombstones VALUES (?,?,?,?)',
               (item['topic'], item['scope'], prefs._key(item['text']), now))
    db.execute('INSERT OR REPLACE INTO learning_revisions VALUES (?,?,?)',
               (item['topic'], item['scope'], now))


def _parts(text):
    if len(text) <= 7500:
        return [text]
    # Extremely long source messages retain their opening scope and overlap.
    # Their results remain candidates until reviewed or independently repeated.
    head = text[:400]
    return [head + '\n[同一消息的后续片段]\n' + text[start:start + 6500]
            for start in range(0, len(text), 6200)]


def enqueue(session, turn, project, text, occurred, *, source='hook', project_name=''):
    if not all(isinstance(v, str) and 1 <= len(v) <= 192 for v in (session, turn)):
        return None
    if not isinstance(project, str) or not re.fullmatch('[a-f0-9]{64}', project):
        return None
    if not isinstance(occurred, (int, float)) or not 0 < occurred <= time.time() + 300:
        return None
    clean = llm.prepare(text)
    if not clean:
        return None
    chunks = _parts(clean)
    sh, th = prefs._key(session), prefs._key(turn)
    sealed = [_seal(part) for part in chunks]
    result = None
    with prefs._db(True) as db:
        _ensure(db)
        if not prefs._enabled(db) or not db.execute('SELECT enabled FROM learning_config').fetchone()[0]:
            return None
        db.execute("INSERT OR IGNORE INTO learning_turns VALUES (?,?,'open')", (sh, th))
        state = db.execute('SELECT state FROM learning_turns WHERE session=? AND turn=?', (sh, th)).fetchone()[0]
        if state == 'skip':
            return None
        for index, (part, payload) in enumerate(zip(chunks, sealed)):
            result = prefs._key(session, turn, part)
            db.execute('''INSERT OR IGNORE INTO learning_jobs
                (id,session,turn,project,project_name,payload,status,occurred,created,source,chunked)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)''',
                (result, sh, th, project, str(project_name)[:80], payload,
                 'ready' if state == 'done' else 'waiting', float(occurred), time.time(),
                 source if source in ('hook','control') else 'scan', int(len(chunks) > 1)))
    return result


def finish_turn(session, turn, *, completed=True):
    with prefs._db(True) as db:
        _ensure(db)
        sh, th = prefs._key(session), prefs._key(turn)
        prior = db.execute('SELECT state FROM learning_turns WHERE session=? AND turn=?', (sh, th)).fetchone()
        state = 'done' if completed and (not prior or prior[0] != 'skip') else 'skip'
        db.execute('INSERT OR REPLACE INTO learning_turns VALUES (?,?,?)', (sh, th, state))
        if state == 'done':
            db.execute("UPDATE learning_jobs SET status='ready' WHERE session=? AND turn=? AND status='waiting'", (sh, th))
        else:
            from . import queue_review
            for row in db.execute('SELECT id FROM learning_jobs WHERE session=? AND turn=?',(sh,th)).fetchall():
                queue_review.discard(db,row['id'])
            db.execute("UPDATE learning_jobs SET status='cancelled',payload=NULL,reason='cancelled' "
                       "WHERE session=? AND turn=? AND status IN ('waiting','ready','retry','running','paused','review')", (sh, th))
            db.execute('DELETE FROM learning_context WHERE session=?', (sh,))


def _timestamp(value):
    try:
        return datetime.fromisoformat(value).timestamp()
    except (ValueError, TypeError):
        return 0


def _identity(row):
    if row.get('_canonical_topic'):
        return row['_canonical_topic'],row['_canonical_stance']
    label = prefs._manual_label(row['text'])
    topic = label[0] if label else row['topic']
    stance = label[1] if label else 'llm-' + prefs._key(row['text'])[:24]
    if topic not in {key[0] for key in prefs.detect.TEMPLATES}:
        topic = 'llm-' + topic.removeprefix('llm-')
    return topic, stance


def _equivalent(left, right):
    """Canonical wording plus conservative local semantic matching for duplicates."""
    if left == right:
        return True
    def fold(text):
        text = re.sub(r'[\W_]+', '', text.casefold())
        for old, new in (('可复现的操作步骤','复现步骤'), ('可复现操作步骤','复现步骤'),
                         ('复现操作步骤','复现步骤'), ('附带','附上'), ('提供','附上')):
            text = text.replace(old, new)
        return re.sub('所有项目|每个项目|项目|交付时|交付的时候|每次|默认|今后|以后|偏好|希望|都要|都|需要', '', text)
    if fold(left) == fold(right):
        return True
    # Never merge opposite polarity or distinct conditions by similarity alone.
    signs = lambda t: bool(re.search('不要|不再|不用|不能|不得|禁止|避免|省略|拒绝|never|not ', t))
    qualifiers = ('除非','如果','仅当','未经','只有','否则')
    if signs(left) != signs(right) or any(q in left or q in right for q in qualifiers):
        return False
    try:
        if __package__:
            from . import semantic
        else:
            import semantic
        return semantic.available() and semantic.similarity(left, right) >= .94
    except Exception:
        return False


def _apply(db, job, row):
    review=row.get('_review')
    if review:
        row=dict(row,explicit=False,verified=False,action='upsert')
    text, scope = prefs._validate(row['text'], row['scope'])
    topic, stance = _identity(row)
    same = db.execute('SELECT * FROM items WHERE text=? AND scope=?', (text, scope)).fetchone()
    if same:
        topic, stance = same['topic'], same['stance']
    active = prefs._find(db, topic, scope, 'active')
    candidate = prefs._find(db, topic, scope, 'candidate')
    if candidate and candidate['reason'] in ('与已有偏好存在补充，保留原项并等待审核','与已有偏好存在冲突，保留原项并等待审核'):
        review='supplement' if '补充' in candidate['reason'] else 'conflict'
        row['_review']=review
        row=dict(row,explicit=False,verified=False,action='upsert')
    for existing in (active, candidate):
        if existing and _equivalent(existing['text'], text):
            text, stance = existing['text'], existing['stance']
            break
    revision = db.execute('SELECT occurred FROM learning_revisions WHERE topic=? AND scope=?', (topic, scope)).fetchone()
    latest = revision[0] if revision else _timestamp(active['updated']) if active else 0
    if job['occurred'] < latest:
        return 'older_evidence'
    tomb = db.execute('SELECT occurred FROM learning_tombstones WHERE scope=? AND '
                      '(topic=? OR topic=? OR fingerprint=?) ORDER BY occurred DESC LIMIT 1',
                      (scope, topic, row.get('_source_topic',topic),prefs._key(text))).fetchone()
    if tomb and (job['occurred'] <= tomb[0] or not row['explicit']):
        return 'removed'
    direct = row['explicit'] and not job['chunked'] and row.get('verified',True)
    if row['action'] == 'retract':
        if not direct:
            return 'ambiguous_retraction'
        for item in (active, candidate):
            if item:
                prefs._forget(db, item)
        db.execute('INSERT OR REPLACE INTO learning_tombstones VALUES (?,?,?,?)',
                   (topic, scope, prefs._key(text), job['occurred']))
        db.execute('INSERT OR REPLACE INTO learning_revisions VALUES (?,?,?)', (topic, scope, job['occurred']))
        return 'retracted'
    if active and active['manual'] and row['action'] != 'correct':
        return 'manual_protected'
    fingerprint = prefs._key(topic, scope, stance)
    if db.execute('SELECT 1 FROM ignored WHERE fingerprint=?', (fingerprint,)).fetchone():
        if not direct:
            return 'removed'
        db.execute('DELETE FROM ignored WHERE fingerprint=?', (fingerprint,))
    if active and (active['text'] == text or active['stance'] == stance):
        if row.get('verified',True):
            db.execute('INSERT OR IGNORE INTO evidence VALUES (?,?)', (active['id'], job['project']))
            db.execute('INSERT OR REPLACE INTO learning_revisions VALUES (?,?,?)', (topic, scope, job['occurred']))
        return 'unchanged'
    if candidate and candidate['stance'] != stance:
        prefs._forget(db, candidate)
        candidate = None
    item_id = candidate['id'] if candidate else uuid.uuid4().hex
    if not candidate:
        db.execute("INSERT INTO items VALUES (?,?,?,?,?,'candidate',0,81,?,?)",
                   (item_id, topic, scope, stance, text, '大模型识别到的工作偏好，等待独立项目证据', prefs._now()))
    if row.get('verified',True):
        db.execute('INSERT OR IGNORE INTO evidence VALUES (?,?)', (item_id, job['project']))
    projects = db.execute('SELECT count(*) FROM evidence WHERE id=?', (item_id,)).fetchone()[0]
    if not direct and (projects < 3 or not row.get('verified',True)):
        if review:
            if __package__:
                from . import comparison
            else:
                import comparison
            db.execute('UPDATE items SET reason=? WHERE id=?',(comparison.REASONS[review],item_id))
        return 'candidate'
    if active:
        db.execute('DELETE FROM evidence WHERE id=?', (active['id'],))
        db.execute('UPDATE evidence SET id=? WHERE id=?', (active['id'], item_id))
        db.execute('DELETE FROM items WHERE id=?', (item_id,))
        item_id = active['id']
    reason = '明确的长期要求，经大模型识别和原文证据校验' if direct else '至少三个独立项目中表达了相同偏好'
    manual = int(bool(active and active['manual']))
    db.execute("UPDATE items SET status='active',text=?,stance=?,manual=?,score=?,reason=?,updated=? WHERE id=?",
               (text, stance, manual, 96 if direct else 90, reason, prefs._now(), item_id))
    db.execute('DELETE FROM learning_tombstones WHERE topic=? AND scope=?', (topic, scope))
    db.execute('INSERT OR REPLACE INTO learning_revisions VALUES (?,?,?)', (topic, scope, job['occurred']))
    if not prefs._is_local(db, item_id):
        prefs._queue(db, item_id, scope, text)
    return 'active'


def _take(*, job_id=None):
    now = time.time()
    with prefs._db(True) as db:
        _ensure(db)
        if not prefs._enabled(db) or not db.execute('SELECT enabled FROM learning_config').fetchone()[0]:
            return []
        db.execute('DELETE FROM learning_context WHERE occurred<?', (now - 86400,))
        not_before = db.execute("SELECT value FROM learning_meta WHERE key='api_not_before'").fetchone()
        if not_before and now < float(not_before[0]):
            return []
        db.execute("UPDATE learning_jobs SET status='retry',lease=0 WHERE status='running' AND lease<?", (now,))
        first = db.execute("SELECT * FROM learning_jobs WHERE status IN ('ready','retry') AND next_attempt<=? "
                           "AND (? IS NULL OR id=?) "
                           "ORDER BY (attempts>0),(source IN ('hook','control')) DESC,occurred,id LIMIT 1", (now,job_id,job_id)).fetchone()
        if first is None:
            return []
        rows = db.execute("SELECT * FROM learning_jobs WHERE session=? AND status IN ('ready','retry') "
                          "AND next_attempt<=? AND (? IS NULL OR id=?) AND (attempts>0)=? ORDER BY occurred,id LIMIT ?",
                          (first['session'], now, job_id, job_id, int(first['attempts']>0), 1 if first['attempts'] else 6)).fetchall()
        # Bound request size by encrypted payload size, allowing one long chunk.
        selected, size = [], 0
        for row in rows:
            if selected and size + len(row['payload']) > 20000:
                break
            selected.append(dict(row,lease=now+600))
            size += len(row['payload'])
            db.execute("UPDATE learning_jobs SET status='running',lease=?,attempts=attempts+1 WHERE id=?",
                       (now + 600, row['id']))
        return selected


def drain_once(*, extractor=None, job_id=None, comparer=None):
    jobs = _take(job_id=job_id)
    if not jobs:
        return 0
    started = time.monotonic()
    stage='discovery'
    try:
        messages = [{'id': job['id'], 'text': _unseal(job['payload'])} for job in jobs]
        fact_batch = jobs[0]['source']=='fact'
        # Previous direct user messages supply limited context, never stored preferences.
        with prefs._db() as db:
            context = db.execute('SELECT id,payload FROM learning_context WHERE session=? AND occurred<=? '
                                 'AND occurred>=? ORDER BY occurred DESC LIMIT 2',
                                 (jobs[0]['session'], min(j['occurred'] for j in jobs), time.time() - 86400)).fetchall()
        if fact_batch:
            context=[]
        known = {m['id'] for m in messages}
        for row in context:
            if row['id'] not in known:
                messages.insert(0, {'id': row['id'], 'text': _unseal(row['payload'])})
        if jobs[0]['source']=='control' and not context:
            if __package__:
                from . import facts
            else:
                import facts
            try:
                messages=facts.control_context(jobs[0])+messages
            except (OSError,ValueError,KeyError,sqlite3.Error):
                pass
        # Avoid an oversized request when recent context itself came from a
        # very long input. Current jobs always take precedence over context.
        while len(messages) > len(jobs) and (len(messages)>8 or sum(len(m['text']) for m in messages) > 18000):
            messages.pop(0)
        if fact_batch:
            if __package__:
                from . import facts
            else:
                import facts
            rows=facts.analyze(messages,jobs,extractor=extractor)
        else:
            rows = extractor(messages) if extractor else llm.extract(messages)
        if __package__:
            from . import comparison
        else:
            import comparison
        # Context sources explain references, their already-processed output is ignored.
        source_text = {m['id']: m['text'] for m in messages}
        order={job['id']:index for index,job in enumerate(jobs)}
        rows=sorted((row for row in rows if row.get('source_id') in order),key=lambda row:order[row['source_id']])
        for row in rows:
            if not isinstance(row.get('evidence'),str) or row['evidence'] not in source_text[row['source_id']]:
                raise llm.ModelError('invalid_evidence')
        stage='local_validation'
        from . import queue_review
        rows,held_rows=queue_review.partition(rows)
        stage='comparison'
        rows,expected=comparison.plan(rows,jobs,comparer=comparer)
        outcomes = []
        stages = []
        processed = 0
        resolved = {}
        stage='save'
        with prefs._db(True) as db:
            if not prefs._enabled(db) or not db.execute('SELECT enabled FROM learning_config').fetchone()[0]:
                pause(db)
                return 0
            comparison.check(db,expected)
            for job in jobs:
                current = db.execute('SELECT status,lease FROM learning_jobs WHERE id=?', (job['id'],)).fetchone()
                if not current or current[0] != 'running' or current[1]!=job['lease']:
                    continue
                processed += 1
                job_outcomes = []
                for row in rows:
                    if row.get('source_id') != job['id']:
                        continue
                    if not isinstance(row.get('evidence'), str) or row['evidence'] not in source_text[job['id']]:
                        raise llm.ModelError('invalid_evidence')
                    applied_job = dict(job)
                    if fact_batch and row.get('verified'):
                        applied_job['occurred']=row['event_time']
                        applied_job['chunked']=0
                    result = comparison.route(db,row,resolved) or _apply(db, applied_job, row)
                    outcomes.append(result)
                    job_outcomes.append(result)
                    proof_topic, _ = _identity(row)
                    matched=prefs._find(db,proof_topic,row['scope'],'active') or prefs._find(db,proof_topic,row['scope'],'candidate')
                    resolved[row['_proposal']]=row.get('_target','') if result=='duplicate' else matched['id'] if matched else ''
                    comparison.record(db,job,row,resolved[row['_proposal']])
                    db.execute('INSERT OR REPLACE INTO learning_proofs VALUES (?,?,?,?,?,?,?)',
                        (job['id'], proof_topic, row['scope'], job['project'], job['occurred'],
                         _seal(row['evidence']), row['action']))
                    if fact_batch:
                        if row.get('original_evidence'):
                            db.execute('INSERT OR REPLACE INTO fact_verification VALUES (?,?,?,?,?)',
                                (job['id'],proof_topic,row['scope'],_seal(row['original_evidence']),row['event_time']))
                        item=prefs._find(db,proof_topic,row['scope'],'active' if result in ('active','unchanged') else 'candidate')
                        if item and result in ('active','candidate'):
                            reason=(comparison.REASONS[row['_review']] if row.get('_review') else
                                    '项目事实已匹配用户原话' if row.get('verified') and row['explicit'] else
                                    '已核验的三个独立项目事实' if result=='active' else '项目事实待核验，候选仅供审核')
                            db.execute('UPDATE items SET reason=? WHERE id=?',(reason,item['id']))
                            db.execute('INSERT OR IGNORE INTO fact_support VALUES (?,?,?,?)',
                                       (item['id'],job['id'],int(row['explicit'] and not row.get('_review')),
                                        int(row.get('verified',False) and not row.get('_review'))))
                        elif item and result=='unchanged' and db.execute('SELECT 1 FROM fact_support WHERE item=?',(item['id'],)).fetchone():
                            db.execute('INSERT OR IGNORE INTO fact_support VALUES (?,?,?,?)',
                                       (item['id'],job['id'],int(row['explicit']),int(row.get('verified',False))))
                if not fact_batch:
                    db.execute('INSERT OR REPLACE INTO learning_context VALUES (?,?,?,?)',
                               (job['id'], job['session'], job['payload'], job['occurred']))
                db.execute('DELETE FROM learning_context WHERE session=? AND id NOT IN '
                           '(SELECT id FROM learning_context WHERE session=? ORDER BY occurred DESC LIMIT 2)',
                           (job['session'], job['session']))
                result=next((v for v in ('active','candidate','retracted','duplicate','unchanged','older_evidence','removed',
                                        'manual_protected','ambiguous_retraction') if v in job_outcomes),'no_match')
                if fact_batch:
                    detail=db.execute('SELECT stage FROM fact_diagnostics WHERE job=?',(job['id'],)).fetchone()
                    if detail:
                        stages.append(detail[0])
                        if result=='no_match':
                            result=detail[0]
                        db.execute('UPDATE fact_diagnostics SET outcome=?,updated=? WHERE job=?',
                                   (result,time.time(),job['id']))
                    if not any(row['source_id']==job['id'] for row,_ in held_rows):
                        db.execute('DELETE FROM fact_candidates WHERE job=?',(job['id'],))
                held=[(row,detail) for row,detail in held_rows if row['source_id']==job['id']]
                if held:
                    queue_review.hold(db,job['id'],held)
                    outcomes.append('local_validation')
                else:
                    queue_review.discard(db,job['id'])
                    db.execute("UPDATE learning_jobs SET status='done',payload=NULL,lease=0,reason=? WHERE id=?",
                               (result,job['id']))
            if not processed:
                return 0
            db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)', ('last_success', str(time.time())))
            db.execute("DELETE FROM learning_meta WHERE key IN ('last_error','provider_code','last_error_stage','last_error_phase','last_http_status')")
            db.execute("DELETE FROM learning_meta WHERE key='api_not_before' AND CAST(value AS REAL)<=?",(time.time(),))
            db.execute('DELETE FROM learning_context WHERE occurred<?', (time.time() - 86400,))
        reason = 'active' if 'active' in outcomes else 'candidate' if 'candidate' in outcomes else 'llm_done'
        if 'duplicate' in outcomes and reason=='llm_done':reason='duplicate'
        if reason!='active':
            reason=next((stage for stage in ('origin_missing','verification_rejected','verification_ambiguous',
                                            'discovery_empty') if stage in stages),reason)
        if 'local_validation' in outcomes:
            reason='local_validation'
        prefs.activity.record('learn', reason, started)
        return processed
    except Exception as exc:
        reason = exc.reason if isinstance(exc, llm.ModelError) and exc.reason in RETRY_REASONS else 'processing_error'
        wait = max(getattr(exc, 'retry_after', 0), min(3600, 15 * 2 ** min(8, max(j['attempts'] for j in jobs))))
        if reason == 'rate_limited':
            wait = max(60, wait)
        elif reason in ('credential_error', 'auth_error'):
            wait = max(3600, wait)
        with prefs._db(True) as db:
            owned = 0
            held = False
            for job in jobs:
                changed = db.execute("UPDATE learning_jobs SET status='retry',lease=0,reason=?,next_attempt=? "
                           "WHERE id=? AND status='running' AND lease=?", (reason, time.time() + wait, job['id'],job['lease'])).rowcount
                owned += changed
                if changed:
                    if __package__:
                        from . import queue_review
                    else:
                        import queue_review
                    held = queue_review.failed(db,job['id'],reason,getattr(exc,'detail','')) or held
            if owned:
                retry_failure(db,exc,reason,wait,stage)
        prefs.activity.record('learn', 'review_required' if held else 'llm_retry', started)
        return 0


def status():
    with prefs._db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_config'").fetchone():
            return {'enabled': False, 'model': llm.MODEL, 'counts': {}, 'projects': [], 'meta': {}}
        counts = dict(db.execute('SELECT status,count(*) FROM learning_jobs GROUP BY status'))
        projects = [dict(r) for r in db.execute('SELECT project,project_name,count(*) AS total,'
                    "sum(status IN ('ready','retry','running','waiting','paused')) AS pending FROM learning_jobs "
                    'GROUP BY project ORDER BY project_name')]
        meta = dict(db.execute('SELECT key,value FROM learning_meta'))
        diagnostics=[]
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='fact_diagnostics'").fetchone():
            diagnostics=[dict(r) for r in db.execute('SELECT stage,outcome,count(*) AS total FROM fact_diagnostics '
                                                    'GROUP BY stage,outcome ORDER BY stage,outcome')]
        return {'enabled': enabled_value(db), 'model': llm.MODEL, 'counts': counts, 'projects': projects,
                'meta': meta,'diagnostics':diagnostics}


def enabled_value(db):
    return bool(prefs._enabled(db) and db.execute('SELECT enabled FROM learning_config WHERE id=1').fetchone()[0])


def evidence(item_id):
    """Return redacted local evidence only in response to a manager request."""
    with prefs._db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_proofs'").fetchone():
            return []
        item = db.execute('SELECT topic,scope FROM items WHERE id=?', (item_id,)).fetchone()
        if item is None:
            return []
        rows = db.execute('SELECT p.*,j.project_name FROM learning_proofs p JOIN learning_jobs j ON j.id=p.source_id '
                          'WHERE p.topic=? AND p.scope=? ORDER BY p.occurred DESC LIMIT 5',
                          (item['topic'], item['scope'])).fetchall()
    result = []
    for row in rows:
        try:
            detail={'project': row['project_name'], 'at': row['occurred'],
                    'text': _unseal(row['evidence']), 'action': row['action']}
            with prefs._db() as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='fact_sources'").fetchone():
                    source=db.execute('SELECT bank,memory,document FROM fact_sources WHERE job=?',(row['source_id'],)).fetchone()
                    if source:
                        detail.update(bank=source['bank'],memory=source['memory'],document=source['document'])
                    original=db.execute('SELECT evidence FROM fact_verification WHERE job=? AND topic=? AND scope=?',
                                        (row['source_id'],row['topic'],row['scope'])).fetchone()
                    if original:
                        detail['text']+='\n已核验用户原话\n'+_unseal(original['evidence'])
            result.append(detail)
        except Exception:
            continue
    return result
