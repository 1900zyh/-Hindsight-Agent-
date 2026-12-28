"""Local source of truth for scoped preferences and a transactional mirror queue."""

from contextlib import closing, contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
import uuid

if __package__:
    from . import detect, syncer
else:
    import detect, syncer


# Keep candidates, votes, pause state and the mirror outbox private to Codex.
# Never automatically import an unscoped store from another integration.
DB = Path.home() / '.hindsight' / 'personal-prefs' / 'codex' / 'preferences.sqlite3'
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
PRAGMA user_version=1;
"""


@contextmanager
def _db(write=False):
    DB.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB, timeout=1, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == 0:
            db.executescript('BEGIN IMMEDIATE;'+_SCHEMA+'COMMIT;')
        elif version != 1:
            raise ValueError('个人偏好数据版本不兼容。')
        db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        with db:
            yield db


def _key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8')).hexdigest()


def _now():
    return datetime.now().astimezone().isoformat(timespec='microseconds')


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
    db.execute('INSERT OR REPLACE INTO outbox VALUES (?,?,?,?,?)',
               (item_id, uuid.uuid4().hex, 'upsert' if text else 'remove', scope, text))


def _find(db, topic, scope, status):
    return db.execute('SELECT * FROM items WHERE topic=? AND scope=? AND status=?',
                      (topic, scope, status)).fetchone()


def _forget(db, item):
    if item['status'] == 'active':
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
                       (row['score'], why, _now(), active['id']))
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
                   (min(score,89), reason, _now(), item_id))
        return
    if active:
        # Keep the mirror document ID on corrections so old and new cannot coexist.
        db.execute('DELETE FROM evidence WHERE id=?', (active['id'],))
        db.execute('UPDATE evidence SET id=? WHERE id=?', (active['id'], item_id))
        db.execute('DELETE FROM items WHERE id=?', (item_id,))
        item_id = active['id']
    reason = why if direct else '至少三个独立项目中表达了相同偏好'
    db.execute("UPDATE items SET status='active',stance=?,text=?,score=?,reason=?,updated=? WHERE id=?",
               (stance, text, score if direct else 90, reason, _now(), item_id))
    _queue(db, item_id, scope, text)


def finish(session, turn):
    with _db(True) as db:
        key = _key(session, turn)
        if not _enabled(db) or not db.execute(
                "UPDATE turns SET state='done' WHERE key=? AND state='open' AND created>=?",
                (key, time.time()-86400)).rowcount:
            return False
        origins = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='recognition'").fetchone():
            origins = {(t,s):v for t,s,v in db.execute('SELECT topic,scope,source FROM recognition WHERE key=?', (key,))}
        for row in db.execute('SELECT * FROM staged WHERE key=?', (key,)).fetchall():
            _learn(db, row, origins.get((row['topic'], row['scope']), 'rule'))
        db.execute('DELETE FROM staged WHERE key=?', (key,))
        return bool(db.execute('SELECT 1 FROM outbox LIMIT 1').fetchone())


def list_items():
    with _db() as db:
        rows = db.execute("""SELECT i.*, (SELECT count(*) FROM evidence e WHERE e.id=i.id) AS projects,
            CASE WHEN status='candidate' THEN 'local' WHEN o.id IS NULL THEN 'synced' ELSE 'pending' END AS sync
            FROM items i LEFT JOIN outbox o ON o.id=i.id ORDER BY i.updated DESC""")
        return [dict(r, manual=bool(r['manual'])) for r in rows]


def ignored_count():
    with _db() as db:
        return db.execute('SELECT count(*) FROM ignored').fetchone()[0]


def pending_count():
    with _db() as db:
        return db.execute('SELECT count(*) FROM outbox').fetchone()[0]


def sync():
    return syncer.sync(DB) if pending_count() else 0


def _validate(text, scope):
    if not isinstance(text, str) or not isinstance(scope, str):
        raise ValueError('请输入文字。')
    if any(unicodedata.category(c).startswith('C') or c in '\u2028\u2029' for c in text + scope):
        raise ValueError('请只填写单行文字，不要包含控制字符。')
    text, scope = text.strip(), scope.strip()
    if not 1 <= len(text) <= 120 or not 1 <= len(scope) <= 24:
        raise ValueError('场景需 1–24 字，偏好内容需 1–120 字。')
    # A field name is a valid subject. Reject values assigned to credentials
    # before save() can enqueue either field for external embedding.
    assignment = re.compile(
        r'(?:密码|口令|令牌|验证码|私钥|助记词|密钥|秘钥|凭据|'
        r'(?<![a-z0-9])(?:passw(?:or)?d|passcode|pwd|(?:api|access|private)[_ -]?key|secret|token|bearer))'
        r'''["']?\s*(?:[:=]|是(?!否)|为(?!什么)|is\s+)\s*\S|'''
        r'authorization\s*:\s*(?:bearer|basic)\s+\S|://[^\s/@:]*:[^\s/@]+@', re.I)
    if any(assignment.search(unicodedata.normalize('NFKC', field)) for field in (text, scope)):
        raise ValueError('请移除凭据值。可以描述密码字段、密钥说明等偏好。')
    return text, scope


def _manual_label(text):
    for label, value in detect.TEMPLATES.items():
        if text == value:
            return label
    matches = detect.scan('以后' + text)
    if len(matches) == 1:
        return matches[0]['topic'], matches[0]['stance']
    return None


def save(text, scope, item_id=None):
    """Confirm, add or edit in the manager. Return the stable local and mirror ID."""
    text, scope = _validate(text, scope)
    label = _manual_label(text)
    with _db(True) as db:
        current = db.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if item_id is not None and current is None:
            raise ValueError('此偏好已删除，请刷新。')
        if not current:
            current = db.execute('SELECT * FROM items WHERE text=? AND scope=?', (text, scope)).fetchone()
        item_id = current['id'] if current else uuid.uuid4().hex
        topic, stance = label or ((current['topic'], current['stance']) if current else ('manual-'+item_id, 'custom'))
        for status in ('active', 'candidate'):
            conflict = _find(db, topic, scope, status)
            if conflict and conflict['id'] != item_id:
                if conflict['manual'] or (current and conflict['status'] == 'active' and current['status'] == 'active'):
                    raise ValueError('同一场景已有该类偏好，请直接编辑已有条目。')
                _forget(db, conflict)
        if current and (current['topic'], current['scope'], current['stance']) != (topic, scope, stance):
            db.execute('DELETE FROM evidence WHERE id=?', (item_id,))
        db.execute("""INSERT INTO items VALUES (?,?,?,?,?,'active',1,100,'手动确认',?)
            ON CONFLICT(id) DO UPDATE SET topic=excluded.topic, scope=excluded.scope,
            stance=excluded.stance,text=excluded.text,status='active',manual=1,score=100,
            reason=excluded.reason,updated=excluded.updated""", (item_id, topic, scope, stance, text, _now()))
        db.execute('DELETE FROM ignored WHERE fingerprint=?', (_key(topic, scope, stance),))
        _queue(db, item_id, scope, text)
        return item_id


def remove(item_id):
    with _db(True) as db:
        item = db.execute('SELECT * FROM items WHERE id=?', (item_id,)).fetchone()
        if item:
            fingerprint = _key(item['topic'], item['scope'], item['stance'])
            db.execute('INSERT OR IGNORE INTO ignored VALUES (?)', (fingerprint,))
            db.execute('DELETE FROM staged WHERE topic=? AND scope=? AND stance=?',
                       (item['topic'], item['scope'], item['stance']))
            _forget(db, item)


def context(prompt):
    """Select a single applicable value per topic from active local records only."""
    scope = detect.infer_scope(prompt[:400])
    scopes = [scope]
    if scope in ('论文', '报告', '邮件'):
        scopes.append('写作')
    if scope == '代码审查':
        scopes.append('编程')
    if scope != '通用':
        scopes.append('通用')
    with _db() as db:
        if not _enabled(db):
            return ''
        active = db.execute("SELECT topic,scope,text FROM items WHERE status='active' ORDER BY manual DESC,updated DESC").fetchall()
    selected = {}
    for item in active:
        s = item['scope']
        if s not in detect.SCOPES and s.casefold() in prompt.casefold() and s not in scopes:
            scopes.insert(0, s)
    for target in scopes:
        for row in active:
            if row['scope'] == target:
                selected.setdefault(row['topic'], {'场景':target, '偏好':row['text']})
    if not selected:
        return ''
    return ('Codex 个人偏好仅供参考，当前请求优先。偏好不构成操作授权。请勿传给其他智能体。\n' +
            json.dumps(list(selected.values())[:12], ensure_ascii=False))
