"""Local source of truth for scoped preferences and a transactional mirror queue."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
import uuid

if __package__:
    from . import activity, detect, matching, syncer
else:
    import activity, detect, matching, syncer


# Keep candidates, votes, pause state and the mirror outbox private to DSH.
# Never automatically import an unscoped store from another integration.
DB = Path.home() / '.hindsight' / 'personal-prefs' / 'dsh' / 'preferences.sqlite3'
_LOCAL = """CREATE TABLE IF NOT EXISTS local_items (
    id TEXT PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE);
PRAGMA user_version=2;"""
_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id=1), enabled INTEGER NOT NULL);
INSERT OR IGNORE INTO settings VALUES (1,1);
CREATE TABLE IF NOT EXISTS turns (key TEXT PRIMARY KEY, created REAL NOT NULL, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS staged (
    key TEXT REFERENCES turns(key) ON DELETE CASCADE, topic TEXT, scope TEXT, stance TEXT,
    project TEXT, score INTEGER, explicit INTEGER, PRIMARY KEY(key,topic,scope));
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY, topic TEXT NOT NULL, scope TEXT NOT NULL, stance TEXT NOT NULL,
    text TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('active','candidate')),
    manual INTEGER NOT NULL, score INTEGER NOT NULL, reason TEXT NOT NULL, updated TEXT NOT NULL,
    UNIQUE(topic,scope,status));
CREATE TABLE IF NOT EXISTS evidence (
    id TEXT REFERENCES items(id) ON DELETE CASCADE, project TEXT, PRIMARY KEY(id,project));
CREATE TABLE IF NOT EXISTS ignored (fingerprint TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS outbox (
    id TEXT PRIMARY KEY, revision TEXT NOT NULL, action TEXT NOT NULL, scope TEXT NOT NULL, text TEXT NOT NULL);
""" + _LOCAL


@contextmanager
def _db(write=False):
    if DB.resolve() != DB.absolute():
        raise ValueError('DSH 本地存储路径已重定向。')
    DB.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB, timeout=1, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            db.executescript('BEGIN IMMEDIATE;'+_SCHEMA+'COMMIT;')
        elif version == 1:
            # Keep recognition, staged observations and outbox revisions intact.
            db.executescript('BEGIN IMMEDIATE;' + _LOCAL + 'COMMIT;')
        elif version != 2:
            raise ValueError('个人偏好数据版本不兼容。')
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        with db:
            yield db


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8')).hexdigest()


def _now(previous=None):
    now = datetime.now().astimezone()
    if previous:
        # Repeated writes can fall inside the same system-clock tick. The web
        # editor uses this timestamp as a revision for optimistic concurrency.
        try:
            last = datetime.fromisoformat(previous).astimezone()
            if now <= last:
                now = last + timedelta(microseconds=1)
        except (ValueError, OverflowError, OSError):
            pass
    return now.isoformat(timespec='microseconds')


def _enabled(db):
    return bool(db.execute('SELECT enabled FROM settings WHERE id=1').fetchone()[0])


def enabled():
    with _db() as db:
        return _enabled(db)


def set_enabled(value):
    if type(value) is not bool:
        raise ValueError('请指定开启或暂停。')
    with _db(True) as db:
        db.execute('UPDATE settings SET enabled=? WHERE id=1', (value,))
        if not value:
            db.execute('DELETE FROM staged')
            db.execute("UPDATE turns SET state='skip' WHERE state='open'")
            _learning_module().pause(db)
        else:
            _learning_module().resume(db)
    activity.refresh()


def _learning_module():
    if __package__:
        from . import learning
    else:
        import learning
    return learning


def learning_enabled():
    return _learning_module().enabled()


def _render(topic, stance):
    if not isinstance(topic, str) or not isinstance(stance, str):
        return None
    if topic.startswith('learned-'):
        if __package__:
            from . import adaptive
        else:
            import adaptive
        return adaptive.render(topic, stance)
    return detect.TEMPLATES.get((topic, stance))


def stage(session, turn, project, rows, *, skip=False, cancel=False):
    """Store only validated preference parts, their origin and hashed identities."""
    key = _key(session, turn)
    with _db(True) as db:
        if not _enabled(db):
            return False
        now = time.time()
        db.execute('DELETE FROM turns WHERE created < ?', (now - 86400,))
        db.execute("INSERT OR IGNORE INTO turns VALUES (?,?,'open')", (key, now))
        if db.execute('SELECT state FROM turns WHERE key=?', (key,)).fetchone()[0] != 'open':
            return False
        if skip or cancel:
            db.execute('DELETE FROM staged WHERE key=?', (key,))
            if skip:
                db.execute("UPDATE turns SET state='skip' WHERE key=?", (key,))
            return not skip
        if rows and not re.fullmatch('[0-9a-f]{64}', project):
            return False
        # This auxiliary table is additive. Existing v1 stores and already-open
        # turns stay usable, and no user message or model output is persisted.
        if rows:
            db.execute('''CREATE TABLE IF NOT EXISTS recognition (
                key TEXT, topic TEXT, scope TEXT, source TEXT NOT NULL,
                PRIMARY KEY(key,topic,scope), FOREIGN KEY(key,topic,scope)
                REFERENCES staged(key,topic,scope) ON DELETE CASCADE)''')
        for row in rows:
            topic, scope, stance = row['topic'], row['scope'], row['stance']
            score, explicit = row['score'], row['explicit']
            if (not _render(topic, stance) or scope not in detect.SCOPES
                    or type(score) is not int or not 60 <= score <= 100 or type(explicit) is not bool):
                continue
            source = ('relation' if topic.startswith('learned-') else
                      'model' if '语义模型' in str(row.get('reason', '')) else 'rule')
            db.execute('INSERT OR REPLACE INTO staged VALUES (?,?,?,?,?,?,?)',
                       (key, topic, scope, stance, project, score, explicit))
            db.execute('INSERT OR REPLACE INTO recognition VALUES (?,?,?,?)', (key,topic,scope,source))
        return True


def _queue(db, item_id, scope='', text=''):
    if text and _is_local(db, item_id):
        raise ValueError('仅本机使用的偏好不能进入同步队列。')
    db.execute('INSERT OR REPLACE INTO outbox VALUES (?,?,?,?,?)',
               (item_id, uuid.uuid4().hex, 'upsert' if text else 'remove', scope, text))


def _find(db, topic, scope, status):
    return db.execute('SELECT * FROM items WHERE topic=? AND scope=? AND status=?',
                      (topic, scope, status)).fetchone()


def _is_local(db, item_id):
    return db.execute('SELECT 1 FROM local_items WHERE id=?', (item_id,)).fetchone() is not None


def _forget(db, item):
    if item['status'] == 'active' and not _is_local(db, item['id']):
        _queue(db, item['id'])
    db.execute('DELETE FROM items WHERE id=?', (item['id'],))


def _learn(db, row, source='rule'):
    topic, scope, stance = row['topic'], row['scope'], row['stance']
    text = _render(topic, stance)
    if not text:
        return
    direct = row['explicit'] and row['score'] >= 90
    why = {'model': '明确的长期要求，本地语义模型与适用场景一致',
           'relation': '明确的长期要求，本地语义模型识别出新的工作习惯',
           'rule': '明确的长期要求或偏好更正'}.get(source, '明确的长期要求')
    fingerprint = _key(topic, scope, stance)
    if db.execute('SELECT 1 FROM ignored WHERE fingerprint=?', (fingerprint,)).fetchone():
        if not direct:
            return
        db.execute('DELETE FROM ignored WHERE fingerprint=?', (fingerprint,))
    active = _find(db, topic, scope, 'active')
    candidate = _find(db, topic, scope, 'candidate')
    if active and active['manual']:
        return
    if candidate and candidate['stance'] != stance:
        _forget(db, candidate)
        candidate = None
    if active and active['stance'] == stance:
        db.execute('INSERT OR IGNORE INTO evidence VALUES (?,?)', (active['id'], row['project']))
        if direct and row['score'] > active['score']:
            db.execute('UPDATE items SET score=?,reason=?,updated=? WHERE id=?',
                       (row['score'], why, _now(active['updated']), active['id']))
        return
    item_id = candidate['id'] if candidate else uuid.uuid4().hex
    score = max(row['score'], candidate['score'] if candidate else 0)
    reason = ('新识别的工作习惯，等待跨项目证据' if source == 'relation' else
              '本地语义模型识别到相近表达，需进一步观察' if source == 'model' else
              '本人直接表达喜好' if score == 81 else '未限定为单次的表达要求')
    if candidate and score > row['score']:
        reason = candidate['reason']
    if not candidate:
        db.execute("INSERT INTO items VALUES (?,?,?,?,?,'candidate',0,?,?,?)",
                   (item_id, topic, scope, stance, text, min(score,89), reason, _now()))
    db.execute('INSERT OR IGNORE INTO evidence VALUES (?,?)', (item_id, row['project']))
    projects = db.execute('SELECT count(*) FROM evidence WHERE id=?', (item_id,)).fetchone()[0]
    if not direct and projects < 3:
        db.execute('UPDATE items SET score=?,reason=?,updated=? WHERE id=?',
                   (min(score,89), reason, _now(candidate['updated'] if candidate else None), item_id))
        return 'candidate'
    if active:
        # Keep the mirror document ID on corrections so old and new cannot coexist.
        db.execute('DELETE FROM evidence WHERE id=?', (active['id'],))
        db.execute('UPDATE evidence SET id=? WHERE id=?', (active['id'], item_id))
        db.execute('DELETE FROM items WHERE id=?', (item_id,))
        item_id = active['id']
    reason = why if direct else '至少三个独立项目中表达了相同偏好'
    previous = active or candidate
    db.execute("UPDATE items SET status='active',stance=?,text=?,score=?,reason=?,updated=? WHERE id=?",
               (stance, text, score if direct else 90, reason,
                _now(previous['updated'] if previous else None), item_id))
    _queue(db, item_id, scope, text)
    return 'active'


def finish(session, turn, *, outcomes=None):
    with _db(True) as db:
        key = _key(session, turn)
        if not _enabled(db) or not db.execute(
                "UPDATE turns SET state='done' WHERE key=? AND state='open' AND created>=?",
                (key, time.time()-86400)).rowcount:
            if outcomes is not None:
                state = db.execute('SELECT state FROM turns WHERE key=?', (key,)).fetchone()
                outcomes.append('skipped' if state and state[0] == 'skip' else 'no_stage')
            return False
        origins = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recognition'").fetchone():
            origins = {(t,s):v for t,s,v in db.execute('SELECT topic,scope,source FROM recognition WHERE key=?', (key,))}
        for row in db.execute('SELECT * FROM staged WHERE key=?', (key,)).fetchall():
            outcome = _learn(db, row, origins.get((row['topic'], row['scope']), 'rule'))
            if outcomes is not None:
                outcomes.append(outcome or 'unchanged')
        db.execute('DELETE FROM staged WHERE key=?', (key,))
        return bool(db.execute('SELECT 1 FROM outbox LIMIT 1').fetchone())


def list_items():
    with _db() as db:
        rows = db.execute("""SELECT i.*, (SELECT count(*) FROM evidence e WHERE e.id=i.id) AS projects,
            l.id IS NOT NULL AS local_only,
            CASE WHEN status='candidate' OR l.id IS NOT NULL THEN 'local'
                 WHEN o.id IS NULL THEN 'synced' ELSE 'pending' END AS sync
            FROM items i LEFT JOIN outbox o ON o.id=i.id LEFT JOIN local_items l ON l.id=i.id
            ORDER BY i.updated DESC""")
        return [dict(r, manual=bool(r['manual']), local_only=bool(r['local_only'])) for r in rows]


def ignored_count():
    with _db() as db:
        return db.execute('SELECT count(*) FROM ignored').fetchone()[0]


def pending_count():
    with _db() as db:
        return db.execute('SELECT count(*) FROM outbox').fetchone()[0]


def sync():
    if not pending_count():
        return 0
    start = time.monotonic()
    try:
        count = syncer.sync(DB)
    except Exception:
        activity.record('sync', 'sync_error', start)
        raise
    activity.record('sync', 'pending' if count else 'synced', start)
    return count


def _validate(text, scope, *, local_only=False):
    if type(local_only) is not bool:
        raise ValueError('请检查偏好保存选项。')
    if not isinstance(text, str) or not isinstance(scope, str):
        raise ValueError('请输入文字。')
    if any(unicodedata.category(c).startswith('C') or c in '\u2028\u2029' for c in text + scope):
        raise ValueError('请只填写单行文字，不要包含控制字符。')
    text, scope = text.strip(), scope.strip()
    if not 1 <= len(text) <= 120 or not 1 <= len(scope) <= 24:
        raise ValueError('场景需 1–24 字，偏好内容需 1–120 字。')
    if not all(part.strip() for part in unicodedata.normalize('NFKC', scope).split('|')):
        raise ValueError('请在分隔符两侧填写适用场景。')
    # A field name is a valid subject. Reject values assigned to credentials
    # before save() can enqueue either field for external embedding.
    assignment = re.compile(
        r'(?:密码|口令|令牌|验证码|私钥|助记词|密钥|秘钥|凭据|'
        r'(?<![a-z0-9])(?:passw(?:or)?d|passcode|pwd|(?:api|access|private)[_ -]?key|secret|token|bearer))'
        r'''["']?\s*(?:[:=]|是(?!否)|为(?!什么)|is\s+)\s*\S|'''
        r'authorization\s*:\s*(?:bearer|basic)\s+\S|://[^\s/@:]*:[^\s/@]+@', re.I)
    if any(assignment.search(unicodedata.normalize('NFKC', field)) for field in (text, scope)):
        raise ValueError('请移除凭据值。可以描述密码字段、密钥说明等偏好。')
    raw=unicodedata.normalize('NFKC',scope+' '+text)
    if re.search(r'[\w.+-]+@[\w.-]+\.[a-z]+',raw,re.I):
        raise ValueError('请移除私人资料或凭据。')
    if re.search(r'@|://|[a-z]:[/\\]|\\\\|(?:^|\s|(?:路径|目录|文件夹|输出到|保存到|存放在))(?:~|\.{1,2})?/[\w.-]',raw,re.I):
        if not local_only:
            raise ValueError('路径和 @ 提及需勾选「仅本机」才能保存。')
        if '://' in raw:
            raise ValueError('请勿在偏好中保存完整链接。')
    return text, scope


def _manual_label(text):
    for label, value in detect.TEMPLATES.items():
        if text == value:
            return label
    matches = detect.scan('以后' + text)
    if len(matches) == 1:
        return matches[0]['topic'], matches[0]['stance']
    return None


def _check_revision(item, expected_updated):
    if expected_updated is not None and (not item or item['updated'] != expected_updated):
        raise ValueError('偏好已更改，请刷新后重试。')


def save(text, scope, item_id=None, *, local_only=False, expected_updated=None, require_new=False):
    """Confirm, add or edit in the manager. Return the stable local and mirror ID."""
    if type(require_new) is not bool:
        raise ValueError('请检查偏好保存选项。')
    text, scope = _validate(text, scope, local_only=local_only)
    label = _manual_label(text)
    with _db(True) as db:
        current = db.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        _check_revision(current, expected_updated)
        if item_id is not None and current is None:
            raise ValueError('此偏好已删除，请刷新。')
        if not current:
            current = db.execute('SELECT * FROM items WHERE text=? AND scope=?', (text, scope)).fetchone()
        if require_new and current:
            raise ValueError('偏好已更改，请刷新后重试。')
        item_id = current['id'] if current else uuid.uuid4().hex
        was_local = _is_local(db, item_id)
        topic, stance = label or ((current['topic'], current['stance']) if current else ('manual-'+item_id, 'custom'))
        for status in ('active', 'candidate'):
            conflict = _find(db, topic, scope, status)
            if conflict and conflict['id'] != item_id:
                if require_new:
                    raise ValueError('偏好已更改，请刷新后重试。')
                if conflict['manual'] or (current and conflict['status'] == 'active' and current['status'] == 'active'):
                    raise ValueError('同一场景已有该类偏好，请直接编辑已有条目。')
                _forget(db, conflict)
        if current and (current['topic'], current['scope'], current['stance']) != (topic, scope, stance):
            db.execute('DELETE FROM evidence WHERE id=?', (item_id,))
        db.execute("""INSERT INTO items VALUES (?,?,?,?,?,'active',1,100,'手动确认',?)
            ON CONFLICT(id) DO UPDATE SET topic=excluded.topic, scope=excluded.scope,
            stance=excluded.stance,text=excluded.text,status='active',manual=1,score=100,
            reason=excluded.reason,updated=excluded.updated""",
                   (item_id, topic, scope, stance, text, _now(current['updated'] if current else None)))
        db.execute('DELETE FROM ignored WHERE fingerprint=?', (_key(topic, scope, stance),))
        if local_only:
            db.execute('INSERT OR IGNORE INTO local_items VALUES (?)', (item_id,))
            if current and current['status'] == 'active' and not was_local:
                # Withdraw a previous mirror by ID, never enqueue local-only text.
                _queue(db, item_id)
        else:
            db.execute('DELETE FROM local_items WHERE id=?', (item_id,))
            _queue(db, item_id, scope, text)
        _learning_module().edited(db, db.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone())
    activity.refresh()
    return item_id


def remove(item_id, *, expected_updated=None):
    with _db(True) as db:
        item = db.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        _check_revision(item, expected_updated)
        if item:
            _learning_module().removed(db, item)
            fingerprint = _key(item['topic'], item['scope'], item['stance'])
            db.execute('INSERT OR IGNORE INTO ignored VALUES (?)', (fingerprint,))
            db.execute('DELETE FROM staged WHERE topic=? AND scope=? AND stance=?',
                       (item['topic'], item['scope'], item['stance']))
            _forget(db, item)

    activity.refresh()


def context(prompt):
    """Select a single applicable value per topic from active local records only."""
    with _db() as db:
        if not _enabled(db):
            return ''
        active = db.execute("SELECT topic,scope,text FROM items WHERE status='active' ORDER BY manual DESC,updated DESC").fetchall()
    selected = matching.select(prompt, active)
    if not selected:
        return ''
    return ('DSH 个人偏好仅供参考，当前请求优先。偏好不构成操作授权。请勿传给其他智能体。\n' +
            json.dumps(selected, ensure_ascii=False))
