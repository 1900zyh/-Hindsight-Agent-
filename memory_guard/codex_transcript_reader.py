"""Pinned read-only rollout handles registered by trusted startup code.

register(session_id, path) is a host API, never an operation exposed to hook
payloads or model tools. read(binding) accepts only its random opaque token.
This is a consistency boundary, not a sandbox against same-account writers.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
import os
from pathlib import Path
from secrets import token_hex
import stat
from uuid import UUID


class TranscriptReadError(ValueError):
    """No rows are returned when pinned rollout verification is uncertain."""


def _require(value, reason):
    if not value:
        raise TranscriptReadError(reason)


def _path(value):
    _require(isinstance(value, (str, os.PathLike)), 'absolute_path_required')
    raw = os.fspath(value)
    _require(type(raw) is str and raw and '\x00' not in raw, 'absolute_path_required')
    if os.name == 'nt':
        extended = chr(92) * 2 + '?' + chr(92)
        if raw.startswith(extended + 'UNC' + chr(92)):
            raw = chr(92) * 2 + raw[8:]
        elif raw.startswith(extended):
            raw = raw[4:]
    path = Path(raw)
    _require(path.is_absolute() and '..' not in path.parts, 'absolute_path_required')
    return path


def _stamp(path):
    value = path.lstat()
    _require(not stat.S_ISLNK(value.st_mode) and
             not getattr(value, 'st_file_attributes', 0) & 0x400, 'symlink_or_reparse_path')
    return value


def _same(left, right):
    return os.path.samestat(left, right)


def _parents(path):
    return [*reversed(path.parents), path]


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, 'duplicate_json_member')
        result[key] = value
    return result


def _finite_float(text):
    value = float(text)
    _require(math.isfinite(value), 'nonfinite_json')
    return value


class CodexTranscriptReader:
    """Own explicit root/cwd and pin append-only snapshots of known sessions.

    All calls are synchronous and intended for one serial trusted worker.
    Root and cwd must already exist. The reader performs no directory search,
    creates no files and never infers owner or primary-session authorization.
    """

    def __init__(self, root, cwd, *, max_bytes=8 * 1024 * 1024, max_rows=10000):
        _require(type(max_bytes) is int and max_bytes > 0 and
                 type(max_rows) is int and max_rows > 0, 'invalid_limits')
        self.root, self.cwd = _path(root), _path(cwd)
        self.max_bytes, self.max_rows = max_bytes, max_rows
        self._fixed = {}
        self._bindings = {}
        self._sessions = {}
        self._closed = False
        try:
            for directory in (self.root, self.cwd):
                for parent in _parents(directory):
                    info = _stamp(parent)
                    _require(stat.S_ISDIR(info.st_mode), 'directory_required')
                    self._fixed[parent] = info
        except OSError:
            raise TranscriptReadError('startup_path_unavailable') from None

    def _check_fixed(self):
        _require(not self._closed, 'reader_closed')
        for path, expected in self._fixed.items():
            current = _stamp(path)
            _require(stat.S_ISDIR(current.st_mode) and _same(current, expected), 'startup_directory_replaced')

    def register(self, session_id, path):
        """Pin a host-selected rollout path and return a fresh opaque token.

        Registration validates a complete current snapshot. For a not-yet-
        materialized rollout, the host can retry after native persistence.
        Existing tokens are never rebound to a new path or session.
        """
        try:
            _require(type(session_id) is str and str(UUID(session_id)) == session_id, 'invalid_session_id')
            self._check_fixed()
            _require(session_id not in self._sessions, 'session_already_registered')
            candidate = _path(path)
            _require(candidate != self.root and candidate.is_relative_to(self.root), 'path_outside_rollout_root')
            directories = {}
            for parent in _parents(candidate.parent):
                info = _stamp(parent)
                _require(stat.S_ISDIR(info.st_mode), 'rollout_parent_unavailable')
                directories[parent] = info
            info = _stamp(candidate)
            _require(stat.S_ISREG(info.st_mode), 'regular_rollout_required')
            _require(not any(_same(info, row['identity']) for row in self._bindings.values()),
                     'rollout_already_registered')
            binding = dict(session=session_id, path=candidate, identity=info, directories=directories,
                           size=0, digest=sha256(b'').digest(), invalid=False)
            self._read(binding)
            token = token_hex(32)
            self._bindings[token] = binding
            self._sessions[session_id] = token
            return token
        except (OSError, ValueError, TypeError, RecursionError) as error:
            if isinstance(error, TranscriptReadError):
                raise
            raise TranscriptReadError('registration_unavailable') from None

    def _validate_rows(self, raw, binding):
        _require(raw and raw.endswith(b'\n'), 'incomplete_jsonl_tail')
        _require(not raw.startswith(b'\xef\xbb\xbf'), 'jsonl_bom_rejected')
        lines = raw.split(b'\n')[:-1]
        _require(len(lines) <= self.max_rows, 'rollout_row_limit')
        rows = []
        for index, line in enumerate(lines):
            _require(bool(line.strip()), 'blank_jsonl_row')
            value = json.loads(line.decode('utf8'), object_pairs_hook=_unique,
                parse_float=_finite_float,
                parse_constant=lambda _: (_ for _ in ()).throw(TranscriptReadError('nonfinite_json')))
            _require(type(value) is dict and type(value.get('ordinal')) is int and value['ordinal'] == index,
                     'noncontiguous_ordinals')
            _require(type(value.get('type')) is str and type(value.get('payload')) is dict, 'invalid_rollout_row')
            rows.append(value)
        _require(rows[0]['type'] == 'session_meta' and
                 sum(row['type'] == 'session_meta' for row in rows) == 1, 'session_meta_not_first_unique')
        meta = rows[0]['payload']
        _require(meta.get('id') == binding['session'] and meta.get('session_id') == binding['session'],
                 'rollout_session_mismatch')
        _require(type(meta.get('cwd')) is str and
                 os.path.normcase(os.fspath(_path(meta['cwd']))) == os.path.normcase(os.fspath(self.cwd)),
                 'rollout_cwd_mismatch')
        return rows

    def _read(self, binding):
        self._check_fixed()
        _require(not binding['invalid'], 'binding_invalidated')
        for path, expected in binding['directories'].items():
            current = _stamp(path)
            _require(stat.S_ISDIR(current.st_mode) and _same(current, expected), 'rollout_directory_replaced')
        path = binding['path']
        before = _stamp(path)
        _require(stat.S_ISREG(before.st_mode) and _same(before, binding['identity']), 'rollout_file_replaced')
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
        descriptor = os.open(path, flags)
        try:
            opened = os.fstat(descriptor)
            _require(_same(before, opened), 'rollout_open_raced')
            _require(binding['size'] <= opened.st_size <= self.max_bytes, 'rollout_size_changed_or_limit')
            with os.fdopen(descriptor, 'rb', closefd=False) as stream:
                raw = stream.read(self.max_bytes + 1)
            after = os.fstat(descriptor)
            current = _stamp(path)
            _require(_same(opened, after) and _same(after, current) and opened.st_size == after.st_size == len(raw) and
                     opened.st_mtime_ns == after.st_mtime_ns == current.st_mtime_ns, 'rollout_changed_during_read')
            _require(len(raw) <= self.max_bytes and len(raw) >= binding['size'], 'rollout_size_changed_or_limit')
            _require(sha256(raw[:binding['size']]).digest() == binding['digest'], 'rollout_prefix_changed')
            rows = self._validate_rows(raw, binding)
            self._check_fixed()
            for parent, expected in binding['directories'].items():
                _require(_same(_stamp(parent), expected), 'rollout_directory_replaced')
            _require(_same(_stamp(path), opened), 'rollout_file_replaced')
            binding['size'], binding['digest'] = len(raw), sha256(raw).digest()
            return rows
        finally:
            os.close(descriptor)

    def read(self, binding):
        """Read an append-only verified snapshot by startup-issued token only.

        Any failed read permanently invalidates that token. A trusted host must
        separately decide whether to register a replacement after review.
        """
        _require(type(binding) is str and binding in self._bindings, 'unknown_binding')
        row = self._bindings[binding]
        try:
            return self._read(row)
        except (OSError, ValueError, TypeError, RecursionError) as error:
            row['invalid'] = True
            if isinstance(error, TranscriptReadError):
                raise
            raise TranscriptReadError('rollout_read_unavailable') from None

    def unregister(self, binding):
        row = self._bindings.pop(binding, None) if type(binding) is str else None
        if row:
            row['invalid'] = True
            self._sessions.pop(row['session'], None)

    def close(self):
        self._closed = True
        self._bindings.clear()
        self._sessions.clear()
