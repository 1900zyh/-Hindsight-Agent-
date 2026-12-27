"""Read Codex turn boundaries, action counts and public progress for an active turn."""
from contextlib import closing, contextmanager, suppress
from pathlib import Path
import re
import sqlite3
import time


MAX_INTERRUPTED = 8
_TURN_FIELDS = """
    SELECT t.turn_id, t.rollout_ordinal, t.status,
           t.first_user_item_id IS NOT NULL OR EXISTS (
               SELECT 1 FROM thread_items i
               WHERE i.thread_id=t.thread_id AND i.turn_id=t.turn_id
                 AND i.item_type='userMessage'
           )
    FROM thread_turns t
"""


def _input_boundary(db, session_id, origin, start, end):
    # User items may arrive before their turn rows. Without an item ordinal
    # (older schema or NULL), an unindexed input cannot safely be ruled out.
    columns = {row[1] for row in db.execute('PRAGMA table_info(thread_items)')}
    ordinal = 'i.rollout_ordinal' if 'rollout_ordinal' in columns else 'NULL'
    return db.execute(f'''
        SELECT 1 FROM thread_items i
        WHERE i.thread_id=? AND i.item_type='userMessage' AND i.turn_id IS NOT ?
          AND CASE WHEN typeof({ordinal})='integer' THEN {ordinal} BETWEEN ? AND ?
                   ELSE NOT EXISTS (
                       SELECT 1 FROM thread_turns t
                       WHERE t.thread_id=i.thread_id AND t.turn_id=i.turn_id
                         AND typeof(t.rollout_ordinal)='integer'
                   ) END
        LIMIT 1
    ''', (session_id, origin, start, end)).fetchone() is not None


def _chain(db, session_id, turn_id):
    """Require an unbroken sequence ending at the first actual input, newest first."""
    current = db.execute(_TURN_FIELDS + ' WHERE t.thread_id=? AND t.turn_id=? LIMIT 2',
                         (session_id, turn_id)).fetchall()
    if len(current) != 1:
        return []
    _, current_ordinal, status, has_user = current[0]
    if type(current_ordinal) is not int or status not in ('inProgress', 'completed'):
        return []
    if has_user:
        return [turn_id]
    # Only a resume with no fresh user input can consume the interrupted request.
    ordinal = current_ordinal
    rows = db.execute(_TURN_FIELDS + '''
        WHERE t.thread_id=? AND t.rollout_ordinal<=? AND t.turn_id IS NOT ?
        ORDER BY t.rollout_ordinal DESC LIMIT ?
    ''', (session_id, ordinal, turn_id, MAX_INTERRUPTED + 1)).fetchall()
    chain = [turn_id]
    for i, (previous, position, status, has_user) in enumerate(rows[:MAX_INTERRUPTED]):
        if (status != 'interrupted' or type(position) is not int or position >= ordinal
                or not isinstance(previous, str) or not previous.strip() or previous in chain
                or (i + 1 < len(rows) and rows[i + 1][1] == position)):
            break
        chain.append(previous)
        if has_user:
            if _input_boundary(db, session_id, previous, position, current_ordinal):
                return []
            return chain
        ordinal = position
    return []


# Each label is fixed. No text, arguments, paths, returned data, agent identities
# or free-form statuses are selected for action counts. In particular, a zero exit
# status alone does not establish which tests ran or whether they passed.
_LABELS = {
    'commandExecution': '命令执行',
    'fileChange': '文件变更',
    'mcpToolCall': 'MCP 工具调用',
    'dynamicToolCall': '动态工具调用',
    'webSearch': '网页检索',
    'subAgentActivity': '子任务活动',
}


def _actions(db, session_id, turns):
    # Aggregate in SQLite. A repeated item in a resumed turn counts only once.
    # Failed status takes precedence over completed if projections disagree.
    rows = db.execute('''
        WITH actions AS (
            SELECT item_type, item_id, MAX(CASE
                WHEN item_type IN ('subAgentActivity','webSearch') THEN 0
                WHEN NOT json_valid(item_json) THEN 0
                WHEN json_extract(item_json,'$.status') IN
                     ('failed','declined','interrupted','canceled','cancelled') THEN 2
                WHEN item_type='commandExecution' AND json_type(item_json,'$.exitCode')='integer'
                    THEN CASE WHEN json_extract(item_json,'$.exitCode')=0 THEN 1 ELSE 2 END
                WHEN item_type<>'commandExecution' AND json_extract(item_json,'$.status')='completed' THEN 1
                ELSE 0 END) AS outcome
            FROM thread_items
            WHERE thread_id=? AND turn_id IN (''' + ','.join('?' for _ in turns) + ''')
              AND item_type IN (''' + ','.join('?' for _ in _LABELS) + ''')
              AND item_id IS NOT NULL AND item_id<>''
            GROUP BY item_type, item_id
        )
        SELECT item_type, COUNT(*), SUM(outcome=1), SUM(outcome=2)
        FROM actions GROUP BY item_type
    ''', (session_id, *turns, *_LABELS))
    parts = []
    for kind, count, ok, failed in rows:
        part = f'{_LABELS[kind]} {count} 次'
        detail = []
        if ok:
            detail.append(('成功' if kind == 'commandExecution' else '完成') + f' {ok} 次')
        if failed:
            detail.append(f'失败或中止 {failed} 次')
        if detail:
            part += '（' + '，'.join(detail) + '）'
        parts.append(part)
    return '、'.join(parts)


@contextmanager
def _snapshot(home, session_id, turn_id):
    if not all(isinstance(x, str) and x.strip() for x in (session_id, turn_id)):
        raise ValueError('Missing turn identity')
    candidates = [p for p in Path(home).glob('thread_history_*.sqlite')
                  if re.fullmatch(r'thread_history_[0-9]+\.sqlite', p.name)]
    # Never fall back to stale history when the latest projection is unavailable.
    path = max(candidates, key=lambda p: int(p.stem.rsplit('_', 1)[-1]), default=None)
    if path is None or path.is_symlink() or not path.is_file():
        raise FileNotFoundError('Missing history projection')
    uri = path.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=0.10)) as db:
        db.execute('PRAGMA query_only=ON')
        deadline = time.monotonic() + 0.35
        db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
        db.execute('BEGIN')  # One consistent snapshot, even as Codex appends items.
        yield db, _chain(db, session_id, turn_id)


def context_for(home: Path, session_id: str, turn_id: str) -> tuple[list[str], str]:
    """Return interrupted predecessor IDs and a safe summary, or no context.

    Callers must still require a matching project/session/turn state and honor
    its opt-out and completion markers. No scan for similarly timed turns.
    """
    try:
        with _snapshot(home, session_id, turn_id) as (db, chain):
            if chain:
                # Optional counts may time out or lack columns after an upgrade.
                # The independently verified source remains usable in that case.
                try:
                    summary = _actions(db, session_id, chain)
                except sqlite3.Error:
                    summary = ''
                return chain[1:], summary
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        pass
    return [], ''


def commentary_for(home: Path, session_id: str, turn_id: str, previous_ids: list[str]) -> list[str]:
    """Read only public progress messages of the caller's verified active chain.

    The Stop hook checks opt-outs before calling, then sanitizes these transient
    messages before extracting any progress. Never log the returned text.
    """
    try:
        with _snapshot(home, session_id, turn_id) as (db, chain):
            if not chain or chain[1:] != previous_ids:
                return []
            # JSON can contain an unpaired surrogate. Decode the selected lines
            # individually so one malformed message cannot erase all progress.
            db.text_factory = bytes
            rows = db.execute('''
                SELECT json_extract(item_json,'$.text')
                FROM thread_items
                WHERE thread_id=? AND turn_id IN (''' + ','.join('?' for _ in chain) + ''')
                  AND item_type='agentMessage' AND typeof(rollout_ordinal)='integer'
                  AND CASE
                      WHEN NOT json_valid(item_json) THEN 0
                      WHEN json_extract(item_json,'$.phase') IS NOT 'commentary' THEN 0
                      WHEN json_type(item_json,'$.text') IS NOT 'text' THEN 0
                      ELSE length(json_extract(item_json,'$.text')) BETWEEN 1 AND 1600
                           AND instr(json_extract(item_json,'$.text'),char(0))=0
                           AND trim(json_extract(item_json,'$.text'),char(9,10,11,12,13,32,160,12288))<>''
                      END
                ORDER BY rollout_ordinal DESC LIMIT 12
            ''', (session_id, *chain)).fetchall()
            messages = []
            for (raw,) in reversed(rows):
                with suppress(UnicodeDecodeError):
                    text = raw.decode('utf-8')
                    if text.strip():
                        messages.append(text)
            return messages
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        return []
