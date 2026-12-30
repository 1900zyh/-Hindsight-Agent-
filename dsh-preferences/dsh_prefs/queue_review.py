"""Hold deterministic local validation failures without weakening save rules."""
import json
import re
import time

from . import prefs, llm

DETAILS = frozenset(('local_only_required','credentials_rejected','content_invalid')) | llm.VALIDATION_DETAILS
REASONS = dict(local_only_required='内容含路径或 @ 提及，需要人工确认仅本机保存',
               credentials_rejected='内容涉及私人资料或凭据，需要人工调整',
               content_invalid='内容或适用范围未通过本地保存校验')


LIMIT = 3
CONTENT_ERRORS = frozenset(('invalid_reply','invalid_evidence','truncated_reply','lost_condition','invalid_comparison'))


def ensure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS learning_failures (
        job TEXT PRIMARY KEY,reason TEXT,detail TEXT,consecutive INTEGER,manual_once INTEGER,updated REAL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS learning_validation_reviews (
        job TEXT,row_key TEXT,detail TEXT,payload BLOB,updated REAL,PRIMARY KEY(job,row_key))''')


def validation_detail(row):
    try:
        prefs._validate(row.get('text'),row.get('scope'))
    except ValueError as exc:
        hint=str(exc)
        return ('local_only_required' if '仅本机' in hint else
                'credentials_rejected' if '凭据' in hint or '私人' in hint else 'content_invalid')
    return ''


def partition(rows):
    accepted,held=[],[]
    for row in rows:
        detail=validation_detail(row)
        if detail:
            held.append((row,detail))
        else:
            accepted.append(row)
    return accepted,held


def hold(db,job,rows):
    """The caller owns this job's lease and transaction. Only encrypted rows persist."""
    from . import learning
    ensure(db)
    for row,detail in rows:
        if detail not in DETAILS:
            raise ValueError('invalid_validation_detail')
        key=prefs._key(row.get('source_id'),row.get('topic'),row.get('scope'),row.get('text'),row.get('action'))
        db.execute('INSERT OR REPLACE INTO learning_validation_reviews VALUES (?,?,?,?,?)',
                   (job,key,detail,learning._seal(json.dumps(row,ensure_ascii=False)),time.time()))
    detail=rows[0][1]
    db.execute('INSERT OR REPLACE INTO learning_failures VALUES (?,?,?,?,?,?)',
               (job,'local_validation',detail,1,0,time.time()))
    db.execute("UPDATE learning_jobs SET status='review',lease=0,next_attempt=0,reason='local_validation' WHERE id=?",(job,))


def failed(db, job, reason, detail=''):
    """Called only after the caller conditionally updates its owned lease."""
    ensure(db)
    detail=detail if detail in llm.VALIDATION_DETAILS else ''
    old=db.execute('SELECT * FROM learning_failures WHERE job=?',(job,)).fetchone()
    count=(old['consecutive']+1 if old and old['reason'] in CONTENT_ERRORS else 1) if reason in CONTENT_ERRORS else 0
    manual=old['manual_once'] if old else 0
    db.execute('INSERT OR REPLACE INTO learning_failures VALUES (?,?,?,?,?,?)',
               (job,reason,detail,count,manual,time.time()))
    if reason in CONTENT_ERRORS and (count>=LIMIT or manual):
        db.execute("UPDATE learning_jobs SET status='review',lease=0,next_attempt=0 WHERE id=? AND status='retry'",(job,))
        return True
    return False


def migrate_legacy(db):
    """Reclassify only cached jobs positively identified as all-local validation failures."""
    ensure(db)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='fact_candidates'").fetchone():
        return
    from . import learning
    if not db.execute("SELECT 1 FROM learning_meta WHERE key='content_review_v1'").fetchone():
        for row in db.execute("SELECT id,reason FROM learning_jobs WHERE status='retry' AND attempts>=3").fetchall():
            if row['reason'] in CONTENT_ERRORS:
                db.execute('INSERT OR IGNORE INTO learning_failures VALUES (?,?,?,0,0,?)',
                           (row['id'],row['reason'],'legacy_validation_failure',time.time()))
                db.execute("UPDATE learning_jobs SET status='review',lease=0,next_attempt=0 WHERE id=?",(row['id'],))
        db.execute("INSERT INTO learning_meta VALUES ('content_review_v1','1')")
    jobs=db.execute("SELECT j.id,c.payload FROM learning_jobs j JOIN fact_candidates c ON c.job=j.id "
                    "WHERE j.status='retry' AND j.reason='processing_error' LIMIT 100").fetchall()
    for job in jobs:
        try:
            rows=json.loads(learning._unseal(job['payload']))
            if not isinstance(rows,list) or not rows or not all(isinstance(row,dict) for row in rows):
                continue
            accepted,held=partition(rows)
        except (ValueError,TypeError,KeyError,OSError):
            continue
        if held and not accepted:
            hold(db,job['id'],held)
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='fact_diagnostics'").fetchone():
                db.execute("UPDATE fact_diagnostics SET outcome='local_validation',updated=? WHERE job=?",
                           (time.time(),job['id']))
    pending=db.execute("SELECT 1 FROM learning_jobs WHERE status='retry' AND reason='processing_error' LIMIT 1").fetchone()
    if jobs and not pending:
        db.execute("DELETE FROM learning_meta WHERE key='last_error' AND value='processing_error'")


def summary(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_validation_reviews'").fetchone():
        return dict(reviewCount=0,reviewItems=[])
    count=db.execute("SELECT count(*) FROM learning_jobs WHERE status='review'").fetchone()[0]
    rows=db.execute("SELECT j.id,j.reason,j.attempts,f.detail,f.consecutive,"
                    "(SELECT count(*) FROM learning_validation_reviews v WHERE v.job=j.id) AS entries "
                    "FROM learning_jobs j LEFT JOIN learning_failures f ON f.job=j.id "
                    "WHERE j.status='review' ORDER BY j.occurred,j.id LIMIT 20")
    return dict(reviewCount=count,reviewItems=[dict(id=r['id'],reason=r['reason'] if r['reason'] in CONTENT_ERRORS else 'local_validation',
        detail=r['detail'] if r['detail'] in DETAILS else 'content_invalid',attempts=r['attempts'],
        consecutive=r['consecutive'] or 0,entries=r['entries']) for r in rows])


def decorate(db,result):
    result.update(summary(db))
    if result['reviewCount'] and result['state']=='completed':
        result['state']='review'
    return result


def retry(job_id):
    """Retry one existing task explicitly. Local validation remains mandatory."""
    from . import learning,service
    if not isinstance(job_id,str) or not re.fullmatch('[a-f0-9]{64}',job_id):
        raise ValueError('invalid')
    with prefs._db(True) as db:
        learning._ensure(db)
        if not learning.enabled_value(db):
            raise ValueError('extraction_paused')
        row=db.execute('SELECT status,payload FROM learning_jobs WHERE id=?',(job_id,)).fetchone()
        if not row or row['payload'] is None:
            raise ValueError('invalid')
        if row['status']=='review':
            # A completed discovery is reused. No full scan or automatic approval.
            db.execute("UPDATE learning_jobs SET status='ready',lease=0,next_attempt=0 WHERE id=?",(job_id,))
            db.execute('UPDATE learning_failures SET consecutive=0,manual_once=1 WHERE job=?',(job_id,))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='manual_extraction'").fetchone():
                db.execute('INSERT OR IGNORE INTO manual_jobs VALUES (?)',(job_id,))
                db.execute('UPDATE manual_extraction SET finished=0 WHERE id=1')
                db.execute("DELETE FROM learning_meta WHERE key='manual_result'")
        elif row['status'] not in ('ready','running','retry'):
            raise ValueError('invalid')
    service.start()


def discard(db,job):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_validation_reviews'").fetchone():
        db.execute('DELETE FROM learning_validation_reviews WHERE job=?',(job,))
        db.execute('DELETE FROM learning_failures WHERE job=?',(job,))
