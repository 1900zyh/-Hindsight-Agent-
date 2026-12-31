"""Erase attributed payloads from a quiescent local guard project.

The host must supply the authoritative Ledger, attest to deletion of this turn
and its descendants, and have already excluded them through PrivacyStore.
Keep stable, non-content IDs for scope, event replay, claims, source checks,
operation deduplication and grants. Do not use personal text as an ID.

An old backup with different payloads fails Ledger.restore's prefix check.
Use a fresh backup after erasure and keep the independent exclusion authority.
This is neither a backup retention service nor media sanitization.
"""
import json
import os
import time

from .checkpoint_time import pending_erasure
from .ledger import Ledger, encode, fingerprint
from .pages import Pages
from .privacy import PrivacyStore
from .tasks import TaskStore
from .turns import turn_key


def _regular(path):
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError('expected a dedicated local database')


def _events(db, ledger):
    # Do not delete rows. An excluded amendment must still separate an old
    # conclusion from current evidence. Expire the empty payload at its start
    # as a second barrier even if an outdated privacy file were later supplied.
    rows = db.execute('''SELECT rev, effective, payload FROM main.events
        WHERE json_extract(payload,'$.turn_ref') IN (SELECT ref FROM erasing)''').fetchall()
    for rev, start, data in rows:
        original = json.loads(data)
        tombstone = dict(source=original['source'], turn_ref=original['turn_ref'], kind=original['kind'],
                         value=None, fragment='', aliases=[], via='', reason=None, links=[], until=start)
        db.execute('UPDATE main.events SET payload=? WHERE rev=?', (encode(tombstone), rev))
    # Only invalidate a changed projection. A retry must leave independently
    # refreshed pages alone even when they use the same claim key.
    pages = Pages(ledger)
    affected = db.execute('''SELECT page,evidence FROM main.pages WHERE status='verified'
        AND page IN (SELECT page FROM main.bindings JOIN main.events USING(claim)
                     WHERE json_extract(payload,'$.turn_ref') IN (SELECT ref FROM erasing))''')
    for page, digest in affected.fetchall():
        if fingerprint(pages._project(db, page)) != digest:
            db.execute("UPDATE main.pages SET status='stale',stamp='',digest='',evidence='' WHERE page=?", (page,))
            db.execute("UPDATE main.jobs SET state='pending',reason='evidence_changed' "
                       "WHERE page=? AND state='verified' AND rev="
                       "(SELECT max(rev) FROM main.jobs WHERE page=?)", (page, page))
    return len(rows)


def _tasks(db, scope):
    # Snapshots inherit fields from prior patches. Do not guess which values
    # belong to a different turn or remove an unresolved operation's evidence.
    groups = db.execute('''SELECT e.task, count(*), count(x.ref) FROM work.task_events e
        LEFT JOIN work.task_origins o USING(scope,task,event)
        LEFT JOIN erasing x ON x.ref=o.ref WHERE e.scope=?
        GROUP BY e.task HAVING count(x.ref)>0''', (scope,)).fetchall()
    done = mixed = pending = 0
    for task, total, affected in groups:
        if total != affected:
            mixed += 1
            continue
        key = scope, task
        if (db.execute("SELECT 1 FROM work.task_receipts WHERE scope=? AND task=? AND state='unknown'",
                       key).fetchone() or db.execute('SELECT 1 FROM work.task_leases WHERE scope=? AND task=? '
                                                     'AND expires>?', (*key, time.time())).fetchone()):
            pending += 1
            continue
        # The origin rows and event keys must survive. Keeping the original
        # proposal groups also prevents a sibling from becoming unambiguous.
        db.execute('''UPDATE work.task_events SET patch='{}', session='', conflicts='[]',
            snapshot=CASE WHEN revision IS NOT NULL THEN '{"status":"paused"}' END
            WHERE scope=? AND task=?''', key)
        db.execute("UPDATE work.task_plans SET action='',state='revoked' WHERE scope=? AND task=?", key)
        db.execute("UPDATE work.task_receipts SET action='',evidence=NULL WHERE scope=? AND task=?", key)
        db.execute('DELETE FROM work.task_leases WHERE scope=? AND task=?', key)
        done += 1
    return done, mixed, pending


def erase_project(ledger: Ledger, turn_id: str, *, authorized: bool = False) -> dict:
    """Redact one already blocked project turn and its attributed descendants.

    Only the project's own ledger and checkpoint DB participate. Counts include
    already redacted rows on retry. A partial result must remain under review.
    No command-line, tool, raw path, SQL or remote deletion interface is exposed.
    """
    if authorized is not True:
        raise PermissionError('explicit deletion authority required')
    if not isinstance(ledger, Ledger):
        raise TypeError('expected a project ledger')
    scope = ledger.scope
    directory = scope.directory(ledger.directory.parent.parent)
    if ledger.directory != directory or ledger.path != directory / 'ledger.sqlite3':
        raise ValueError('unexpected project location')
    policy = directory.parent / 'privacy.sqlite3'
    work = directory / 'tasks.sqlite3'
    _regular(ledger.path)
    _regular(policy)
    has_tasks = os.path.lexists(work)
    if has_tasks:
        _regular(work)
    with PrivacyStore(policy, scope.client, readonly=True) as privacy:
        root = privacy.turn_ref(turn_key(scope.project, turn_id))
    with ledger.connect(write=True) as db:
        db.execute('''CREATE TEMP TABLE erasing AS WITH RECURSIVE targets(ref) AS (
            SELECT ? UNION SELECT child FROM privacy.lineage JOIN targets ON parent=ref
        ) SELECT ref FROM targets''', (root,))
        if db.execute('SELECT ref FROM erasing EXCEPT SELECT turn FROM privacy.blocked').fetchone():
            raise PermissionError('exclude the complete source lineage before erasing it')
        if has_tasks:
            db.execute('ATTACH DATABASE ? AS work', (work.as_uri() + '?mode=rw',))
        # Multi-file commit and removal of journal files rely on rollback
        # journaling. Never change an existing installation's journal mode.
        if (db.execute('PRAGMA main.journal_mode').fetchone()[0] != 'delete'
                or has_tasks and db.execute('PRAGMA work.journal_mode').fetchone()[0] != 'delete'):
            raise ValueError('requires offline rollback-journal databases')
        if db.execute('PRAGMA secure_delete=ON').fetchone()[0] != 1:
            raise RuntimeError('could not enable SQLite payload clearing')
        if db.execute('SELECT 1 FROM main.worker WHERE slot=1 AND expires>?', (ledger.clock(),)).fetchone():
            raise RuntimeError('stop the active refresh before erasing')
        task_scope = TaskStore(work, scope.client, scope.project).scope if has_tasks else None
        pending = pending_erasure(db, ledger, task_scope)
        count = _events(db, ledger)
        done = mixed = 0
        if has_tasks and not pending:
            done, mixed, pending = _tasks(db, task_scope)
    return dict(events=count, tasks=done, mixed_tasks=mixed, pending_tasks=pending,
                status='partial' if mixed or pending else 'cleared' if count or done else 'unverified',
                outside_control=['technical_ids', 'unattributed_data', 'task_experiences', 'process_memory',
                                 'backups', 'external_stores', 'media_recovery'])
