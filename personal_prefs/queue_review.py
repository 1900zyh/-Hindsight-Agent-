"""Bounded content failures and explicit retries. No source text is exposed."""
import re
import time

if __package__:
    from . import llm, prefs
else:
    import llm, prefs

LIMIT = 3
CONTENT_ERRORS = frozenset(('invalid_reply','invalid_evidence','truncated_reply','lost_condition','invalid_comparison'))


def ensure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS learning_failures (
        job TEXT PRIMARY KEY,reason TEXT,detail TEXT,consecutive INTEGER,manual_once INTEGER,updated REAL)''')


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
    """Retain old repeatedly rejected work without inventing a failure streak."""
    ensure(db)
    if db.execute("SELECT 1 FROM learning_meta WHERE key='content_review_v1'").fetchone():return
    for row in db.execute("SELECT id,reason FROM learning_jobs WHERE status='retry' AND attempts>=3").fetchall():
        if row['reason'] not in CONTENT_ERRORS:continue
        db.execute('INSERT OR IGNORE INTO learning_failures VALUES (?,?,?,0,0,?)',
                   (row['id'],row['reason'],'legacy_validation_failure',time.time()))
        db.execute("UPDATE learning_jobs SET status='review',lease=0,next_attempt=0 WHERE id=?",(row['id'],))
    db.execute("INSERT INTO learning_meta VALUES ('content_review_v1','1')")


def summary(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_failures'").fetchone():
        return dict(reviewCount=0,reviewItems=[])
    count=db.execute("SELECT count(*) FROM learning_jobs WHERE status='review'").fetchone()[0]
    rows=db.execute("SELECT j.id,j.reason,j.attempts,f.detail,f.consecutive FROM learning_jobs j "
                    "LEFT JOIN learning_failures f ON f.job=j.id WHERE j.status='review' ORDER BY j.occurred,j.id LIMIT 20")
    items=[dict(id=r['id'],reason=r['reason'] if r['reason'] in CONTENT_ERRORS else 'invalid_reply',
                detail=r['detail'] if r['detail'] in llm.VALIDATION_DETAILS else '',
                attempts=r['attempts'],consecutive=r['consecutive'] or 0) for r in rows]
    return dict(reviewCount=count,reviewItems=items)


def retry(job_id):
    """Release exactly one reviewed task for one explicit attempt, respecting shared limits."""
    if not isinstance(job_id,str) or not re.fullmatch('[a-f0-9]{64}',job_id):raise ValueError('invalid')
    if __package__:
        from . import learning,service
    else:
        import learning,service
    with prefs._db(True) as db:
        learning._ensure(db)
        if not learning.enabled_value(db):raise ValueError('extraction_paused')
        row=db.execute('SELECT status,payload FROM learning_jobs WHERE id=?',(job_id,)).fetchone()
        if not row or row['payload'] is None:raise ValueError('invalid')
        if row['status']=='review':
            db.execute("UPDATE learning_jobs SET status='ready',lease=0,next_attempt=0 WHERE id=?",(job_id,))
            db.execute('UPDATE learning_failures SET consecutive=0,manual_once=1 WHERE job=?',(job_id,))
            # Reopen only the existing progress snapshot. Do not initiate a scan.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='manual_extraction'").fetchone():
                db.execute('INSERT OR IGNORE INTO manual_jobs VALUES (?)',(job_id,))
                db.execute('UPDATE manual_extraction SET finished=0 WHERE id=1')
                db.execute("DELETE FROM learning_meta WHERE key='manual_result'")
        elif row['status'] not in ('ready','running','retry'):
            raise ValueError('invalid')
    service.start()


def decorate(db, result):
    result.update(summary(db))
    if result['reviewCount'] and result['state']=='completed':result['state']='review'
    return result
