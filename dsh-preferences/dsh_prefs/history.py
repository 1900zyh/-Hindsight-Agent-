"""Optional one-off import. Only the DSH Desktop user's own completed messages qualify."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import http.client
import io
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import quote, urlencode

from . import bank, hook, prefs, workspace
from .settings import api_port


class HistoryError(RuntimeError):
    pass


def _get(suffix):
    with closing(http.client.HTTPConnection('127.0.0.1', api_port(), timeout=12)) as conn:
        conn.request('GET', '/v1/default/banks' + suffix)
        response = conn.getresponse()
        raw = response.read(16_777_217)
        if response.status != 200 or len(raw) > 16_777_216:
            raise HistoryError('未能完整读取本机 Hindsight 目录。')
        return json.loads(raw)


def _pages(path, key, field, **query):
    seen = set()
    while True:
        page = _get(path + '?' + urlencode({**query, 'limit': 50, 'offset': len(seen)}))
        rows, total = page[key], page['total']
        if not isinstance(rows, list) or type(total) is not int or page.get('offset', len(seen)) != len(seen):
            raise HistoryError('目录分页异常。')
        for row in rows:
            if row[field] in seen:
                raise HistoryError('目录发生变化，请重新预览。')
            seen.add(row[field])
            yield row
        if len(seen) == total:
            return
        if not rows or len(seen) > total:
            raise HistoryError('目录不完整。')


def _session(row, bid):
    meta = row.get('document_metadata')
    tags = row.get('tags')
    if (not isinstance(meta, dict) or not isinstance(tags, list)
            or not all(isinstance(t, str) for t in tags)):
        return None
    sid = meta.get('session_id')
    if (isinstance(sid, str) and re.fullmatch(r'[\w.-]{1,160}', sid) and sid not in ('.', '..')
            and row.get('bank_id') == bid and row.get('id') == 'conversation:' + sid
            and meta.get('source') == 'chat' and meta.get('harness') == 'dsh'
            and {t for t in tags if t.startswith('source:')} == {'source:chat'}
            and {t for t in tags if t.startswith('harness:')} == {'harness:dsh'}):
        return sid
    return None


def _paths(base, wanted):
    # Match filenames against verified DSH session IDs. Never open an unrelated session.
    found = defaultdict(list)
    if not base.exists() or workspace._link(base) or not base.is_dir():
        return found
    base = base.resolve(strict=True)
    for group in base.iterdir():
        if workspace._link(group) or not group.is_dir():
            continue
        for folder in group.iterdir():
            if folder.name not in wanted or workspace._link(folder) or not folder.is_dir():
                continue
            for path in folder.glob('*.jsonl.zstd'):
                if not workspace._link(path) and path.is_file() and path.resolve().is_relative_to(base):
                    found[folder.name].append(path)
    return found


def _owner(data):
    source = data.get('source') or {}
    return (isinstance(source, dict) and data.get('role') == 'user' and source.get('kind') == 'user'
            and isinstance(data.get('id'), str) and data['id'].strip()
            and isinstance(source.get('rpcId'), str) and source['rpcId'].strip()
            and 'principal' not in source and 'form' not in source)


def _texts(stream, sid, key):
    """Never interpret plugin, tool, assistant, replay or aborted messages as evidence."""
    head = json.loads(stream.readline(131072))
    if (head.get('type') != 'session' or head.get('id') != sid or head.get('isSeeded') is not False
            or 'origin' in head or 'parentSession' in head or head.get('delegationDepth', 0) != 0
            or workspace.project_key(head.get('cwd')) != key):
        return None
    current, pending, accepted = None, [], []
    size = 0
    while line := stream.readline(8_388_609):
        size += len(line)
        if len(line) > 8_388_608 or size > 128_000_000:
            raise HistoryError('会话超过本地扫描上限。')
        event = json.loads(line)
        kind = event.get('type')
        if kind not in ('turn/start', 'turn/end', 'user/message'):
            continue
        data = event['data']
        if kind == 'turn/start':
            turn = data.get('turn')
            current, pending = (turn if type(turn) is int and turn > 0 else None), []
        elif current is not None and kind == 'user/message' and _owner(data):
            blocks = data.get('content', [])
            if len(blocks) == 1 and blocks[0].get('type') == 'text' and isinstance(blocks[0].get('text'), str):
                pending.append(blocks[0]['text'].strip())
        elif kind == 'turn/end':
            if (current is not None and type(data.get('turn')) is int and current == data.get('turn') and
                    (data.get('reason') or {}).get('kind') == 'completed'):
                accepted.append(pending)
            current, pending = None, []
    return accepted


@contextmanager
def _open_session(path):
    try:
        from compression import zstd
    except ImportError:
        try:
            import zstandard
        except ImportError:
            raise HistoryError('历史提取需要 Python 3.14 或 requirements-history.txt 中的依赖。') from None
        try:
            # zstandard's raw reader supports readinto(), but not readline().
            # DSH can append several independent frames to the same JSONL file.
            with path.open('rb') as raw, zstandard.ZstdDecompressor().stream_reader(
                raw, read_across_frames=True, closefd=False
            ) as stream, io.BufferedReader(stream) as buffered:
                yield buffered
        except zstandard.ZstdError:
            raise OSError('无法读取压缩会话。') from None
    else:
        try:
            with zstd.open(path, 'rb') as stream:
                yield stream
        except zstd.ZstdError:
            raise OSError('无法读取压缩会话。') from None


def collect(home):
    routes = set()
    for prefix in ('coding-agent::', 'dsh-', 'dsh::'):
        for row in _pages('', 'banks', 'bank_id', q=prefix):
            bid = row['bank_id']
            if bid.startswith(prefix) and len(bid) > len(prefix) and not re.search(r'[/\\\x00-\x1f]', bid):
                routes.add(bid)
    sessions = defaultdict(set)
    for bid in sorted(routes):
        for row in _pages('/' + quote(bid, safe='') + '/documents', 'items', 'id'):
            sid = _session(row, bid)
            if sid:
                sessions[sid].add(workspace.digest_bank(bid))
    paths = _paths(home / 'sessions', sessions) if sessions else {}
    evidence = defaultdict(dict)
    stats = Counter(projects=len(routes), documents=len(sessions), sessions=0, messages=0, skipped=0)
    for sid, owners in sessions.items():
        if len(owners) != 1 or len(paths.get(sid, [])) != 1:
            stats['skipped'] += 1
            continue
        key, = owners
        try:
            with _open_session(paths[sid][0]) as stream:
                turns = _texts(stream, sid, key)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, EOFError):
            turns = None
        if turns is None:
            stats['skipped'] += 1
            continue
        stats['sessions'] += 1
        for messages in turns:
            stats['messages'] += len(messages)
            choices = []
            for msg in messages:
                disposition, rows = hook.classify(msg)
                if disposition == 'skip':
                    choices.clear()
                    break
                if disposition == 'replace':
                    choices.clear()
                choices.extend(rows)
            for row in choices:
                label = (row['topic'], row['scope'], row['stance'])
                if row['score'] > evidence[label].get(key, {}).get('score', 0):
                    evidence[label][key] = row
    return stats, evidence


def merge(evidence, db):
    """Add previously unseen topics only. Conflicts and all user edits take priority."""
    groups = Counter((topic, scope) for topic, scope, _ in evidence)
    summary = Counter()
    if not prefs._enabled(db):
        raise HistoryError('DSH 偏好已暂停，未导入。')
    for (topic, scope, stance), projects in sorted(evidence.items()):
        pair = (topic, scope)
        if (groups[pair] != 1 or db.execute('SELECT 1 FROM items WHERE topic=? AND scope=?', pair).fetchone()
                or db.execute('SELECT 1 FROM staged WHERE topic=? AND scope=?', pair).fetchone()
                or db.execute('SELECT 1 FROM ignored WHERE fingerprint=?', (prefs._key(*pair, stance),)).fetchone()):
            summary['protected'] += 1
            continue
        for project, row in sorted(projects.items()):
            if (not re.fullmatch('[a-f0-9]{64}', project) or (row['topic'], row['scope'], row['stance']) != (*pair, stance)
                    or scope not in hook.detect.SCOPES or (topic, stance) not in hook.detect.TEMPLATES):
                raise HistoryError('偏好识别结果异常。')
            prefs._learn(db, dict(row, project=project))
        summary['active' if prefs._find(db, *pair, 'active') else 'candidate'] += 1
    return summary


def run(home: Path, apply: bool = False):
    if prefs.DB.is_file():
        with closing(sqlite3.connect(prefs.DB.as_uri() + '?mode=ro', uri=True)) as local:
            if not prefs._enabled(local):
                raise HistoryError('DSH 偏好已暂停，未扫描历史。')
    if not bank._Client(5, 0).ready():
        raise HistoryError('找不到 DSH 个人偏好库，请先安装。')
    stats, evidence = collect(home)
    print('DSH 项目 {projects} 个，绑定对话 {documents} 个，核验会话 {sessions} 个，用户纯文本消息 {messages} 条，未纳入会话 {skipped} 个。'.format(**stats))
    # A preview uses a private in-memory copy and leaves no on-disk votes.
    if apply:
        with prefs._db(True) as db:
            counts = merge(evidence, db)
    else:
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            if prefs.DB.exists():
                with closing(sqlite3.connect(prefs.DB.as_uri() + '?mode=ro', uri=True)) as real:
                    real.backup(db)
                if db.execute('PRAGMA user_version').fetchone()[0] == 1:
                    db.executescript(prefs._LOCAL)
            else:
                db.executescript(prefs._SCHEMA)
            counts = merge(evidence, db)
    print(('已导入' if apply else '预览') + f"，生效 {counts['active']} 条，候选 {counts['candidate']} 条，冲突或已处理 {counts['protected']} 条。")
    if apply and counts['active']:
        print('待同步', prefs.sync())
    return counts
