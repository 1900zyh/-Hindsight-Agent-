"""Resume eligible Codex JSONL sessions without learning machine messages."""

from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

if __package__:
    from . import learning, prefs, project
else:
    import learning, prefs, project


def _ensure(db):
    learning._ensure(db)
    db.execute('''CREATE TABLE IF NOT EXISTS learning_cursors (
        path TEXT PRIMARY KEY, identity TEXT, offset INTEGER, state TEXT, checked REAL)''')


def _resolved(raw):
    # Codex persists Windows extended-length paths while project roots usually
    # use normal drive paths. Compare the same representation on both sides.
    return Path(str(Path(str(raw).removeprefix('\\\\?\\')).resolve()).removeprefix('\\\\?\\'))


def _registry():
    state = project._state()
    if state is None:
        raise ValueError('registry_unavailable')
    with closing(sqlite3.connect(state.as_uri() + '?mode=ro', uri=True, timeout=.3)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        roots = [_resolved(row[0]) for row in db.execute('SELECT path FROM project_roots')]
        rows = db.execute('''SELECT id,rollout_path,cwd,source,originator,thread_source,updated_at
            FROM threads t WHERE attached_thread_parent_id IS NULL AND agent_role IS NULL
              AND agent_nickname IS NULL AND agent_path IS NULL
              AND NOT EXISTS (SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=t.id)''').fetchall()
    result = []
    for row in rows:
        if ((row['source'], row['originator']) not in project._CODEX_CLIENTS
                or row['thread_source'] not in (None, 'user', 'agent_created_thread')):
            continue
        cwd = _resolved(row['cwd'])
        if not any(cwd == root or root in cwd.parents for root in roots):
            continue
        result.append(dict(row))
    return result


def _path(raw):
    if not isinstance(raw, str) or not Path(raw).is_absolute():
        raise ValueError('invalid_rollout')
    original = Path(raw.removeprefix('\\\\?\\'))
    home = _resolved(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    # Validate the original components before resolving so a junction cannot
    # conceal an out-of-scope transcript target.
    for component in (original, *original.parents):
        if _resolved(component) == home:
            break
        project._present(component)
    path = _resolved(original)
    if not any(root in path.parents for root in (home / 'sessions', home / 'archived_sessions')):
        raise ValueError('invalid_rollout')
    # A relocated CODEX_HOME is allowed, individual rollout links are not.
    if path.suffix != '.jsonl' or not path.is_file():
        raise ValueError('invalid_rollout')
    return path


def _time(raw):
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError, AttributeError):
        return 0


def _automatic(payload):
    if any(payload.get(k) for k in ('is_automation','is_subagent','parent_thread_id','subagent_id')):
        return True
    value = payload.get('turn_attribution')
    if isinstance(value, dict):
        return (value.get('type') in ('automation','subagent','system','agent')
                or value.get('trigger') in ('automation','schedule')
                or any(value.get(k) for k in ('automation_id','parent_thread_id','subagent_id')))
    return value in ('automation','subagent','system','agent')


def _consume(row, path, *, max_bytes=4 * 1024 * 1024):
    token = prefs._key(str(path))
    with prefs._db(True) as db:
        _ensure(db)
        saved = db.execute('SELECT * FROM learning_cursors WHERE path=?', (token,)).fetchone()
    stat = path.stat()
    with path.open('rb') as stream:
        signature = f'{stat.st_dev}:{stat.st_ino}:' + hashlib.sha256(stream.read(256)).hexdigest()
        cursor = saved['offset'] if saved and saved['identity'] == signature and saved['offset'] <= stat.st_size else 0
        state = json.loads(saved['state']) if cursor else {'turn': '', 'verified': False, 'automatic': False}
        stream.seek(cursor)
        budget, messages, skipped = 0, 0, 0
        owner = project.key(row['cwd'])
        while budget < max_bytes:
            at = stream.tell()
            line = stream.readline(2 * 1024 * 1024 + 1)
            if not line:
                break
            budget += len(line)
            if not line.endswith(b'\n'):
                # Large machine records are skipped through their next newline.
                # A partially written final line is retried next tick.
                if len(line) > 2 * 1024 * 1024:
                    while line and not line.endswith(b'\n'):
                        line = stream.readline(1024 * 1024)
                    cursor = stream.tell() if line else at
                    skipped += 1
                    continue
                break
            cursor = stream.tell()
            try:
                item = json.loads(line)
            except (ValueError, UnicodeError):
                skipped += 1
                continue
            payload, kind = item.get('payload'), item.get('type')
            if not isinstance(payload, dict):
                continue
            if kind == 'session_meta':
                state['verified'] = payload.get('id') == row['id']
                if not state['verified']:
                    raise ValueError('session_mismatch')
                continue
            if not state.get('verified'):
                continue
            event = payload.get('type')
            if kind == 'event_msg' and event == 'task_started':
                state['turn'] = payload.get('turn_id') or ''
                state['automatic'] = _automatic(payload)
                continue
            if kind == 'turn_context':
                state['turn'] = payload.get('turn_id') or state.get('turn') or ''
                state['automatic'] = state.get('automatic', False) or _automatic(payload)
                continue
            turn = payload.get('turn_id') or state.get('turn')
            if not turn:
                continue
            if kind == 'event_msg' and event in ('task_complete','turn_aborted','task_aborted','task_cancelled'):
                learning.finish_turn(row['id'], turn, completed=event == 'task_complete' and not state.get('automatic'))
                continue
            if state.get('automatic'):
                skipped += 1
                continue
            text = None
            if kind == 'response_item' and event == 'message' and payload.get('role') == 'user':
                text = '\n'.join(part.get('text', '') for part in payload.get('content', [])
                                 if isinstance(part, dict) and part.get('type') in ('input_text','text')
                                 and isinstance(part.get('text'), str))
            elif kind == 'event_msg' and event == 'user_message':
                text = payload.get('message')
            if isinstance(text, str):
                # Explicit privacy controls also cancel earlier messages in this turn.
                direct = text.split('\n## My request:\n', 1)[-1] if text.startswith('# Files mentioned by the user:') else text
                if learning.llm._OPT_OUT.search(direct) and not learning.llm._ENVELOPE.search(direct):
                    learning.finish_turn(row['id'], turn, completed=False)
                    skipped += 1
                elif learning.enqueue(row['id'], turn, owner, text, _time(item.get('timestamp')),
                                      source='scan', project_name=Path(row['cwd']).name):
                    messages += 1
                else:
                    skipped += 1
    with prefs._db(True) as db:
        _ensure(db)
        db.execute('INSERT OR REPLACE INTO learning_cursors VALUES (?,?,?,?,?)',
                   (token, signature, cursor, json.dumps(state), time.time()))
    return messages, skipped


def scan_once(limit_threads=100):
    counts = dict(threads=0, messages=0, skipped=0, errors=0)
    if not learning.enabled():
        return counts
    try:
        rows = _registry()
        with prefs._db(True) as db:
            _ensure(db)
            checked = dict(db.execute('SELECT path,checked FROM learning_cursors'))
        rows.sort(key=lambda row: (checked.get(prefs._key(str(_resolved(row['rollout_path']))), 0),
                                   -float(row.get('updated_at') or 0)))
    except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
        counts['errors'] = 1
        rows = []
    for row in rows[:max(1, limit_threads)]:
        try:
            messages, skipped = _consume(row, _path(row['rollout_path']))
            counts['threads'] += 1
            counts['messages'] += messages
            counts['skipped'] += skipped
        except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
            counts['errors'] += 1
    with prefs._db(True) as db:
        _ensure(db)
        db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)', ('last_scan', str(time.time())))
        db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)', ('scan_threads', str(counts['threads'])))
        db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)', ('scan_errors', str(counts['errors'])))
    return counts
