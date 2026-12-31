"""Verified write times and opaque erasure obligations for checkpoints.

The project ledger and its task file share the checkpoint transaction. This
receipt contains no task body or permission. Its checksum detects inconsistent
copies; the local databases and their host are still the trust boundary.
"""
from dataclasses import asdict
from datetime import datetime, timezone
import json
import math
import re
import sqlite3

from .ledger import encode, fingerprint


def _identity(scope, directory, refs, *, tasks=False):
    # An old or foreign privacy database is not proof of continued visibility.
    # Require the same local authority file for any attributed checkpoint.
    files = [directory / 'ledger.sqlite3']
    if refs:
        files.append(directory.parent / 'privacy.sqlite3')
    if tasks:
        files.append(directory / 'tasks.sqlite3')
    stamps = []
    for path in files:
        stat = path.stat()
        if not stat.st_ino or path.resolve(strict=True) != path:
            raise ValueError('unknown checkpoint authority')
        stamps.append((stat.st_dev, stat.st_ino))
    return fingerprint([asdict(scope), stamps])


def save(db, directory, scope, task, origins):
    """Retain all sources, but expose a write time only for an active task."""
    authority = directory / 'ledger.sqlite3'
    if not authority.is_file():
        return  # Standalone TaskStore, no project reader to support.
    if not db.in_transaction or authority.resolve() != authority:
        raise ValueError('expected a project checkpoint transaction')
    db.execute('ATTACH DATABASE ? AS project', (authority.as_uri() + '?mode=rw',))
    if [r[0] for r in db.execute('SELECT scope FROM project.identity')] != [encode(asdict(scope))]:
        raise ValueError('checkpoint scope mismatch')
    key = fingerprint([asdict(scope), task['task_id']])
    refs = [ref for event, ref in origins]
    if origins:
        # Removal must remain verifiable after completion, a conflict, or a
        # replacement store reusing the same task ID. Never replace old rows.
        identity = _identity(scope, directory, refs, tasks=True)
        db.execute('''CREATE TABLE IF NOT EXISTS project.checkpoint_sources(
            ref TEXT NOT NULL, task TEXT NOT NULL, origin TEXT NOT NULL,
            PRIMARY KEY(ref,task,origin))''')
        db.executemany('INSERT OR IGNORE INTO project.checkpoint_sources VALUES (?,?,?)',
                       ((ref, key, fingerprint([identity, event])) for event, ref in origins))
    # A cross-database commit is crash-atomic with rollback journals. Keep
    # other host journal modes untouched and omit the optional receipt there.
    if any(db.execute('PRAGMA ' + name + '.journal_mode').fetchone()[0] != 'delete'
           for name in ('main', 'project')):
        if db.execute("SELECT 1 FROM project.sqlite_master WHERE name='checkpoint_times'").fetchone():
            db.execute('DELETE FROM project.checkpoint_times WHERE task=?', (key,))
        return
    db.execute('''CREATE TABLE IF NOT EXISTS project.checkpoint_times(
        task TEXT PRIMARY KEY, branch TEXT NOT NULL, verified REAL NOT NULL,
        refs TEXT NOT NULL, digest TEXT NOT NULL)''')
    if task['status'] != 'active':
        db.execute('DELETE FROM project.checkpoint_times WHERE task=?', (key,))
        return
    branch = fingerprint(task.get('branch') or '')
    values = (key, branch, float(task['recorded_at']), encode(sorted(set(refs))))
    digest = fingerprint([_identity(scope, directory, refs), values])
    db.execute('INSERT OR REPLACE INTO project.checkpoint_times VALUES (?,?,?,?,?)', (*values, digest))


def receipts(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoint_times'").fetchone():
        return ()
    return db.execute('SELECT task,branch,verified,refs,digest FROM checkpoint_times ORDER BY task')


def pending_erasure(db, ledger, task_scope):
    """Check the attached task store before trusting it to clear the target."""
    required = set()
    if db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='checkpoint_sources'").fetchone():
        required.update(map(tuple, db.execute('''SELECT task,ref,origin FROM main.checkpoint_sources
            JOIN erasing USING(ref)''')))
    # Older active checkpoints may have only a time receipt. It still proves
    # that a task exists, even if the current store is empty or missing.
    targets = {r[0] for r in db.execute('SELECT ref FROM erasing')}
    for key, _, _, raw, _ in receipts(db):
        required.update((key, ref, None) for ref in json.loads(raw) if ref in targets)
    if not required:
        return 0
    found = set()
    if task_scope is not None:
        identity = _identity(ledger.scope, ledger.directory, targets, tasks=True)
        rows = db.execute('''SELECT task,ref,event FROM work.task_origins
            JOIN work.task_events USING(scope,task,event) JOIN erasing USING(ref) WHERE scope=?''', (task_scope,))
        for task, ref, event in rows:
            key = fingerprint([asdict(ledger.scope), task])
            found.add((key, ref, fingerprint([identity, event])))
            found.add((key, ref, None))
    # Do not modify a substituted store. All target tasks await review.
    return 0 if required <= found else len({row[0] for row in required | found})


def notice(ledger, selector, branch):
    """Return only an unambiguous check time. Never recover an action or task."""
    try:
        wanted = fingerprint([asdict(ledger.scope), selector]) if selector else None
        allowed = {fingerprint(''), fingerprint(branch)}
        stamps = []
        with ledger.connect() as db:
            if db.execute('PRAGMA main.journal_mode').fetchone()[0] != 'delete':
                return None
            for key, assignment, stamp, origins, digest in receipts(db):
                refs = json.loads(origins)
                if (not isinstance(refs, list) or not all(isinstance(s, str) and re.fullmatch('[a-f0-9]{64}', s)
                                                          for s in refs)):
                    return None
                identity = _identity(ledger.scope, ledger.directory, refs)
                if (fingerprint([identity, (key, assignment, stamp, origins)]) != digest or
                        not math.isfinite(stamp) or stamp > ledger.clock()):
                    return None
                if assignment not in allowed or wanted and wanted != key:
                    continue
                if not any(db.execute('SELECT blocked(?)', (ref,)).fetchone()[0] for ref in refs):
                    stamps.append(stamp)
        if not stamps:
            return None
        text = '检查点暂不可用，已降级为只读。'
        if len(stamps) == 1:
            utc = datetime.fromtimestamp(stamps[0], timezone.utc).isoformat(timespec='seconds')
            text += f'上次核验检查点写入的时间为 {utc}。'
        return text + '当前进度待核验，恢复后请先复查原任务，不会自动执行。'
    except (sqlite3.Error, OSError, TypeError, ValueError, OverflowError):
        return None
