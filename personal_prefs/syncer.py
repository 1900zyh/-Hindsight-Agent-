"""Mirror confirmed outbox revisions without blocking local preference edits."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl

if __package__:
    from . import bank
else:
    import bank


_BUDGET_SECONDS = 3.0
_REQUEST_SECONDS = 1.5


def _try_lock(handle):
    # Closing the handle releases the lock even on process exit. Keep the empty
    # sidecar in place so that every caller always locks the same file.
    if os.name == "nt":
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _pending(db):
    return db.execute("SELECT count(*) FROM outbox").fetchone()[0]


def _drain(db, deadline):
    # Finish each SELECT before contacting the bank. Fetch the current revision
    # just before its turn, since the manager can edit other queued preferences.
    keys = db.execute("SELECT id FROM outbox").fetchall()
    for (item_id,) in keys:
        row = db.execute("SELECT revision, action, scope, text FROM outbox WHERE id = ?",
                         (item_id,)).fetchone()
        if row is None:
            continue
        revision, action, scope, text = row
        # A bank operation can involve several HTTP requests. Finish its readback
        # under the same lock, but don't start another operation past the budget.
        timeout = min(_REQUEST_SECONDS, deadline - time.monotonic())
        if timeout <= 0:
            break
        try:
            if action == "upsert":
                item = {"id": item_id, "scope": scope, "text": text, "status": "active"}
                confirmed = bank.upsert(item, timeout=timeout, retries=0)
            elif action == "remove" and scope == text == "":
                confirmed = bank.remove(item_id, timeout=timeout, retries=0)
            else:
                continue
        except Exception:
            # Leave ambiguous results pending. Never print transport errors or content.
            continue
        if confirmed is True:
            db.execute("DELETE FROM outbox WHERE id = ? AND revision = ?", (item_id, revision))


def sync(db_path: Path) -> int:
    """Attempt one bounded pass and return the current number of pending changes."""
    path = Path(db_path).resolve()
    deadline = time.monotonic() + _BUDGET_SECONDS
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                 timeout=0.1, isolation_level=None)) as db:
        if not _pending(db):
            return 0
        try:
            with path.with_name(path.name + ".sync.lock").open("a+b") as handle:
                _try_lock(handle)
                _drain(db, deadline)
        except (OSError, sqlite3.OperationalError):
            # Lock contention or a busy local writer can wait for the next pass.
            pass
        return _pending(db)
