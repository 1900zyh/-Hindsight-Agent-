"""Restore one project offline without reopening the original backup for use.

Run python -m memory_guard.recovery --help for the command line. Capture a
snapshot first with Ledger.backup(path). Recovery requires the independent,
current authority and its client privacy store. The backup alone cannot tell
which claims were later withdrawn.

An isolated copy gets the corrected event history, evidence holds, budget
usage, pending page bindings and opaque exclusions. No cached page, preference
body, task, execution grant, session or worker lease is imported. Automatic
preference learning starts paused. The copy is current at publication, not a
live replica. Recheck evidence and task state before resuming work.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from itertools import zip_longest
import os
import re
from pathlib import Path
import sqlite3
import sys
import tempfile

from .ledger import Ledger, Scope, encode
from .privacy import PrivacyStore


# Revision alone does not change for a quarantined source, a new page binding,
# or a charged/uncertain refresh. These must also match at publication time.
_REPLAY = (
    'SELECT * FROM source_holds ORDER BY source',
    'SELECT * FROM bindings ORDER BY page,claim',
    'SELECT * FROM usage ORDER BY day,job',
    'SELECT * FROM worker WHERE slot=0',
)


_SAFETY_MARKER = 'trial-safety-stop'


def _check_safety(directory):
    # Even a damaged or partially written marker blocks publication. Only a
    # verified absence is acceptable, including for the standalone command.
    try:
        (directory / _SAFETY_MARKER).lstat()
    except FileNotFoundError:
        return
    raise PermissionError('safety stop')


@contextmanager
def _publication_lock(directory):
    """Serialize the final rename with a safety stop across host processes.

    Keep this lock independent of the ledger. A stop must work even inside a
    writer callback or while the caller is checking and replaying an archive.
    The lock file holds no data and a dead process cannot leave a lease.
    """
    path = directory / 'trial-publication.sqlite3'
    if os.path.lexists(path) and (path.resolve(strict=True) != path or not path.is_file()
                                 or path.stat().st_nlink != 1 or path.stat().st_size):
        raise ValueError('invalid publication lock')
    with closing(sqlite3.connect(path.as_uri() + '?mode=rwc', uri=True, timeout=2)) as db:
        db.execute('BEGIN IMMEDIATE')
        yield


def _exclusions(path, client):
    if not path.is_file():
        raise ValueError('current privacy authority is required')
    with PrivacyStore(path, client, readonly=True) as privacy:
        return privacy.tombstones()


def _lineage(db):
    # The privacy store covers the whole client. Retain only the ancestor
    # edges needed to propagate future blocks to this project's facts or
    # known checkpoint and experience sources. Never replay the tasks.
    seeds = "SELECT json_extract(payload,'$.turn_ref') FROM main.events"
    for table in ('checkpoint_sources', 'experience_sources', 'replay_sources'):
        if db.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            seeds += ' UNION SELECT ref FROM main.' + table
    rows = tuple(map(tuple, db.execute(f'''WITH RECURSIVE needed(ref) AS (
        {seeds}
        UNION SELECT parent FROM privacy.lineage JOIN needed ON child=ref
    ) SELECT parent,child FROM privacy.lineage JOIN needed ON child=ref ORDER BY parent,child''')))
    if any(not isinstance(ref, str) or not re.fullmatch('[a-f0-9]{64}', ref) for edge in rows for ref in edge):
        raise ValueError('invalid source ancestry')
    return rows


def _check_copy(current, restored, expected, lineage):
    with restored.connect() as db:
        if Ledger._revision(current) != expected or Ledger._revision(db) != expected:
            raise ValueError('changed recovery head')
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('damaged staged database')
        archived = tuple(map(tuple, db.execute('SELECT parent,child FROM privacy.lineage ORDER BY parent,child')))
        if _lineage(current) != lineage or archived != lineage or _lineage(db) != lineage:
            raise ValueError('source ancestry changed during recovery')
        events = map(tuple, db.execute('SELECT * FROM events ORDER BY rev'))
        if any(a != b for a, b in zip_longest(Ledger._replay_events(current), events)):
            raise ValueError('event history changed during recovery')
        for query in _REPLAY:
            if any(a != b for a, b in zip_longest(current.execute(query), db.execute(query))):
                raise ValueError('authority changed during recovery')
        required = {row[0] for row in current.execute('SELECT DISTINCT page FROM bindings')}
        queued = {tuple(row) for row in db.execute('SELECT page,rev,state FROM jobs')}
        if (queued != {(page, expected, 'pending') for page in required}
                or db.execute('SELECT 1 FROM pages UNION ALL SELECT 1 FROM worker WHERE slot<>0 LIMIT 1').fetchone()):
            raise ValueError('invalid restored page state')


def recover_project(authority: Ledger, backup, destination, *, expected: int, erased_backup_sha256=None,
                    _before_publish=None) -> Ledger:
    """Publish a new project root only after checking both current authorities.

    destination must be a new sibling or other unused directory outside the
    authority's storage. No files are replaced. A changed head or uncertainty
    aborts publication, leaving both the authority and backup intact.

    Use erased_backup_sha256 only with the independent digest sealed at
    backup creation. It permits replay over authorized payload tombstones
    while retaining strict prefix checks on all other fields and events.
    """
    if type(expected) is not int or expected < 0:
        raise ValueError('expected an authoritative revision')
    _check_safety(authority.directory)
    backup = Path(backup).resolve(strict=True)
    requested = Path(destination)
    if not requested.name or requested.name in ('.', '..'):
        raise ValueError('invalid recovery destination')
    target = requested.parent.resolve(strict=True) / requested.name
    if os.path.lexists(target):
        raise FileExistsError('recovery destination must be new')
    if target.is_relative_to(authority.directory.parent.parent):
        raise ValueError('cannot publish inside the authority')
    if not backup.is_file() or backup.samefile(authority.path):
        raise ValueError('expected a separate project backup')
    scope = authority.scope
    privacy_file = authority.directory.parent / 'privacy.sqlite3'
    exclusions = _exclusions(privacy_file, scope.client)
    with authority.connect() as current:
        lineage = _lineage(current)
    blocked = set(exclusions['blocked'])
    if any(parent in blocked and child not in blocked for parent, child in lineage):
        raise ValueError('incomplete source exclusions')
    with tempfile.TemporaryDirectory(prefix='.recovery-', dir=target.parent) as private:
        stage = Path(private) / 'staged'
        client_dir = scope.directory(stage).parent
        client_dir.mkdir(parents=True)
        # No usable project identity exists here until after exclusions commit.
        staged_policy = client_dir / 'privacy.sqlite3'
        with PrivacyStore(staged_policy, scope.client, tombstones=exclusions) as filtered:
            filtered.configure(learning=False)
            with filtered._write():
                filtered._db.executemany('INSERT INTO lineage(parent,child) VALUES(?,?)', lineage)
            if filtered.tombstones() != exclusions:
                raise ValueError('incomplete exclusion replay')
        restored = authority.restore(backup, stage, expected=expected, erased_backup_sha256=erased_backup_sha256)
        if lineage:
            # The copy deliberately omits task stores and their receipts. Keep
            # the opaque project seeds so a second restore retains that ancestry.
            with restored.connect(write=True) as db:
                db.execute('CREATE TABLE replay_sources(ref TEXT PRIMARY KEY)')
                db.executemany('INSERT OR IGNORE INTO replay_sources VALUES(?)', ((child,) for _, child in lineage))
        # Seal the short comparison + rename interval against writers, including
        # in WAL mode. BEGIN IMMEDIATE reserves the writer slot without mutating
        # the privacy database. Close all staged handles before moving on Windows.
        with closing(sqlite3.connect(privacy_file.as_uri() + '?mode=rw', uri=True, timeout=2)) as guard:
            guard.execute('BEGIN IMMEDIATE')
            with authority.connect(write=True) as current:
                if (_exclusions(privacy_file, scope.client) != exclusions
                        or _exclusions(staged_policy, scope.client) != exclusions):
                    raise ValueError('privacy changed during recovery')
                _check_copy(current, restored, expected, lineage)
                if _before_publish is not None:
                    _before_publish()
                with _publication_lock(authority.directory):
                    if os.path.lexists(target):
                        raise FileExistsError('recovery destination appeared')
                    _check_safety(authority.directory)
                    stage.rename(target)
    return Ledger(target, scope, clock=authority.clock)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True, help='current authoritative memory root')
    parser.add_argument('--client', choices=('codex', 'dsh'), required=True)
    parser.add_argument('--project', required=True, help='stable project identifier')
    parser.add_argument('--backup', type=Path, required=True, help='existing single-project Ledger.backup file')
    parser.add_argument('--destination', type=Path, required=True, help='new root with an existing parent')
    parser.add_argument('--expected', type=int, required=True, help='current authoritative revision')
    args = parser.parse_args(argv)
    try:
        authority = Ledger(args.home, Scope(args.client, args.project))
        recovered = recover_project(authority, args.backup, args.destination, expected=args.expected)
        print(encode({'status': 'restored', 'revision': recovered.revision, 'learning': False,
                      'checkpoints_restored': False, 'grants_restored': False}))
        return 0
    except (ValueError, OSError, sqlite3.Error) as error:
        # Do not include file locations, document text or project identifiers.
        print(encode({'error': type(error).__name__}), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
