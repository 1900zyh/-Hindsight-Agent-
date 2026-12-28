"""Local project identity for counting independent preference observations."""

import ctypes
import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from unicodedata import normalize


def _present(path):
    # Never traverse a link or junction to a possible network target.
    try:
        if path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError
        return True
    except FileNotFoundError:
        return False


def _local(raw, *, codex_home=False):
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError
    path = Path(raw.removeprefix("\\\\?\\"))
    if (not path.is_absolute() or len(path.drive) != 2
            or any(part.endswith((".", " ")) for part in path.parts)
            or re.search(r'[<>:"|?*\x00-\x1f]', str(path)[2:])
            or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6)):
        raise ValueError
    for part in (*reversed(path.parents), path):
        if codex_home and part == path:
            # A relocated Codex home can be one local directory junction. Read
            # its target without following it, then validate every component
            # again with junctions disabled, before opening the registry.
            try:
                info = part.lstat()
            except FileNotFoundError:
                break
            if info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT:
                target = _local(os.readlink(part))
                if not target.is_dir():
                    raise ValueError
                return target
        if not _present(part):
            break
    return path


def _norm(path):
    return normalize("NFC", os.path.normpath(str(path).removeprefix("\\\\?\\"))).lower()


def _match(cwd, pairs):
    ancestors = {_norm(p) for p in (cwd, *cwd.parents)}
    matches = {}
    for raw, value in pairs:
        if not isinstance(raw, str):
            continue
        if raw == "~" or raw.startswith("~/"):
            raw = Path.home() / raw[2:]
        root = _norm(raw)
        if root in ancestors:
            if not isinstance(value, str) or not value.strip():
                raise ValueError
            if root in matches and matches[root] != value:
                raise ValueError
            matches[root] = value
    return matches[max(matches, key=len)] if matches else None


def _pointer(file, prefix=""):
    with file.open(encoding="utf-8") as stream:
        raw = stream.read(8193)
    target = raw.removeprefix(prefix).strip()
    if not raw.startswith(prefix) or not target or len(raw) > 8192 or len(target.splitlines()) != 1:
        raise ValueError
    directory = _local(os.path.normpath(file.parent / target))
    if not directory.is_dir():
        raise ValueError
    return directory


def _git(cwd):
    for root in (cwd, *cwd.parents):
        marker = root / ".git"
        if _present(marker):
            git = _pointer(marker, "gitdir:") if marker.is_file() else marker
            link = git / "commondir"
            common = _pointer(link) if _present(link) else git
            if common.name.lower() != ".git" or not common.is_dir():
                raise ValueError
            return common.parent
        if all(_present(root / name) for name in ("HEAD", "objects", "refs")):
            raise ValueError  # No checkout to identify in a bare repository.
    return None


def _state() -> Path | None:
    """Locate the latest local Codex registry without opening or creating it."""
    home = _local(os.environ.get("CODEX_HOME") or str(Path.home() / ".codex"), codex_home=True)
    if not _present(home):
        return None
    states = (p for p in home.iterdir() if re.fullmatch(r"state_[0-9]+\.sqlite", p.name))
    state = max(states, key=lambda p: int(p.stem[6:]), default=None)
    if state is not None and (not _present(state) or not state.is_file()):
        raise ValueError
    return state


_CODEX_CLIENTS = frozenset({
    ('vscode', 'Codex Desktop'), ('vscode', 'codex_vscode'),
    ('cli', 'codex_cli_rs'), ('exec', 'codex_exec'),
})


def is_user_thread(session, transcript_path):
    """Check only the submitting thread's metadata. Never open a transcript."""
    if not isinstance(transcript_path, str) or not Path(transcript_path).is_absolute():
        return False
    try:
        state = _state()
        if state is None:
            return False
        with closing(sqlite3.connect(state.as_uri() + '?mode=ro', uri=True, timeout=0.25)) as db:
            db.execute('PRAGMA query_only=ON')
            row = db.execute('''
                SELECT source, originator, thread_source, rollout_path
                  FROM threads AS t
                 WHERE t.id=? AND archived=0 AND attached_thread_parent_id IS NULL
                   AND agent_role IS NULL AND agent_nickname IS NULL AND agent_path IS NULL
                   AND NOT EXISTS (SELECT 1 FROM thread_spawn_edges WHERE child_thread_id=t.id)
            ''', (session,)).fetchone()
        # App-server clients can share "vscode". The client and session must
        # both match. A user-facing handoff may be an agent-created root.
        return bool(row and row[:2] in _CODEX_CLIENTS
                    and row[2] in (None, 'user', 'agent_created_thread')
                    and isinstance(row[3], str) and _norm(row[3]) == _norm(transcript_path))
    except (OSError, ValueError, TypeError, sqlite3.Error, RuntimeError):
        # Ephemeral threads, a missing registry or an unknown schema must
        # never fall back to the common preferences store.
        return False


def _registered(cwd):
    state = _state()
    if state is None:
        return None
    uri = state.as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=0.2)) as db:
        db.execute("PRAGMA query_only=ON")
        # A Codex project may own several folders. Its ID survives renames and
        # is independent of display names, bank aliases and other harnesses.
        if any(col[1] == "project_id" for col in db.execute("PRAGMA table_info(project_roots)")):
            rows = db.execute("SELECT path, project_id FROM project_roots")
            owner = _match(cwd, ((path, str(key) if isinstance(key, int) else key) for path, key in rows))
            return "codex-project\0" + owner if owner else None
        rows = db.execute("SELECT path FROM project_roots")
        root = _match(cwd, ((path, _norm(path)) for (path,) in rows))
        return "path\0" + root if root else None


def key(cwd: str) -> str:
    """Return a SHA-256 digest only. Ambiguity must not manufacture another vote."""
    try:
        directory = _local(cwd)
        if not directory.is_dir():
            raise ValueError
        config = _local(os.environ.get("HINDSIGHT_CONFIG") or str(Path.home() / ".hindsight/coding-agent.json"))
        cfg = json.loads(config.read_text("utf-8-sig")) if config.is_file() else {}
        mapping = cfg.get("harnesses", {}).get("codex", {}).get("mapPathToBank", {})
        bank = _match(directory, mapping.items())
        main = None if bank else _git(directory)
        if main:
            bank = _match(main, mapping.items())
        if bank:
            identity = "bank\0" + bank
        elif main:
            identity = "path\0" + _norm(main)
        else:
            identity = _registered(directory) or "path\0" + _norm(directory)
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()
    except (OSError, ValueError, TypeError, AttributeError, sqlite3.Error, RuntimeError):
        raise ValueError("Cannot identify local project") from None
