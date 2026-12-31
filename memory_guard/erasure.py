"""Local file adapters for PrivacyStore.erase, with one retained snapshot.

Use a fresh private directory, a live host-owned PrivacyStore and stable turn
IDs. Each derived artifact must name its parents. The host supplies current
authorization and schedules expire(). No arbitrary database path or SQL is
accepted. Only this directory's six layers and linked preferences are covered.
Other ledgers, Hindsight servers, transcripts, filesystem snapshots and media
sanitization are outside this adapter. The privacy authority stays independent
of the snapshot and must never be rolled back with it.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import partial
import json
import os
from pathlib import Path
import re
import tempfile
import time
from uuid import uuid4

from .ledger import Scope, encode, fingerprint, instant
from .privacy import PrivacyStore, _LAYERS
from .turns import turn_key


_RESTORE = 'Replay current PrivacyStore tombstones on all six layers before publication.'


def _write_new(path, data):
    with path.open('x', encoding='utf-8') as stream:
        stream.write(encode(data))
        stream.flush()
        os.fsync(stream.fileno())


def _read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('missing or invalid local copy')
    return json.loads(path.read_text(encoding='utf-8'))


class LocalCopies:
    """One immutable record per layer and turn. Use a new turn for revisions."""

    def __init__(self, directory, privacy: PrivacyStore, project: str, *, clock=time.time):
        self.root = Path(directory).resolve(strict=True)
        self.privacy, self.project, self.clock = privacy, project, clock
        self.policy = _read(self.root / 'policy.json')
        scope = Scope(privacy.client, project)
        days = self.policy['backup_days']
        if (self.policy['format'] != 'memory-guard-local-v1'
                or self.policy['scope'] != fingerprint([scope.client, scope.project])
                or type(days) is not int or days <= 0
                or privacy.allowed(self.policy['authority'])):
            raise ValueError('wrong local copy policy or privacy authority')
        self.online = self.root / 'online'
        self.required = self.root / 'required'

    @classmethod
    def create(cls, directory, privacy: PrivacyStore, project: str, *, backup_days: int, clock=time.time):
        scope = Scope(privacy.client, project)
        if type(backup_days) is not int or backup_days <= 0:
            raise ValueError('expected positive whole days')
        root = Path(directory)
        root.mkdir(mode=0o700)
        (root / 'online').mkdir()
        (root / 'required').mkdir()
        # An opaque control key outside the project turn_key namespace ties a
        # reopened directory to its authority, even for two same-client stores.
        authority = 'local-copies/' + uuid4().hex
        privacy.block(authority)
        _write_new(root / 'policy.json', dict(format='memory-guard-local-v1', authority=authority,
                   scope=fingerprint([scope.client, scope.project]), backup_days=backup_days))
        return cls(root, privacy, project, clock=clock)

    def _directory(self, path):
        if (not path.is_dir() or path.resolve() != path
                or _read(self.root / 'policy.json') != self.policy):
            raise ValueError('unavailable or changed local store')

    def _require_exclusion(self, ref):
        if not re.fullmatch('[0-9a-f]{64}', ref):
            raise ValueError('invalid exclusion reference')
        marker = self.required / ref
        try:
            marker.touch(exist_ok=False)
        except FileExistsError:
            if marker.is_symlink() or not marker.is_file():
                raise ValueError('invalid exclusion marker') from None

    @contextmanager
    def _current(self):
        # An old copy of the right privacy DB still carries the authority key,
        # but lacks later exclusions recorded independently of the backup.
        with self.privacy._write():
            self._directory(self.required)
            for marker in self.required.iterdir():
                if not re.fullmatch('[0-9a-f]{64}', marker.name) or self._visible(marker.name):
                    raise ValueError('privacy authority predates a required exclusion')
            yield

    def _path(self, layer, ref):
        if layer not in _LAYERS or not re.fullmatch('[0-9a-f]{64}', ref):
            raise ValueError('invalid layer or turn reference')
        return self.online / f'{layer}-{ref}.json'

    def put(self, layer, turn_id, text, *, sources=()):
        """Record provenance before publishing. Retry checks include late parents."""
        key = turn_key(self.project, turn_id)
        path = self._path(layer, self.privacy.turn_ref(key))
        if not isinstance(text, str) or isinstance(sources, str):
            raise ValueError('expected text and separate parent IDs')
        parents = tuple(turn_key(self.project, s) for s in sources)
        if layer != 'original' and not parents:
            raise ValueError('missing derivation sources')
        clean = self.privacy.guard(key, text, sources=parents)
        if clean is None:
            return False
        # Serialize publication against the exclusion commit across processes.
        with self._current():
            self._directory(self.online)
            if not self.privacy.allowed(key, sources=parents):
                return False
            _write_new(path, clean)
            return True

    def get(self, layer, turn_id):
        key = turn_key(self.project, turn_id)
        path = self._path(layer, self.privacy.turn_ref(key))
        with self._current():
            self._directory(self.online)
            if self.privacy.allowed(key) and path.exists():
                return _read(path)
        return None

    def _purge(self, layer, refs):
        with self.privacy._write():
            self._directory(self.online)
            paths = [self._path(layer, ref) for ref in refs]
            for path in paths:
                path.unlink(missing_ok=True)
            return all(not os.path.lexists(path) for path in paths)

    def erase(self, turn_id, *, authorized=False):
        """Reissue the same authorized request after interruption or partial failure."""
        key = turn_key(self.project, turn_id)
        if authorized is not True:
            raise PermissionError('Deletion requires explicit authorization')
        # Persist the expected root before erase commits. A crash in the gap
        # blocks publication until the same authorized operation is retried.
        with self.privacy._write():
            self._directory(self.required)
            self._require_exclusion(self.privacy.turn_ref(key))

        def purge(layer, refs):
            if layer == _LAYERS[0]:
                with self.privacy._write():
                    self._directory(self.required)
                    for ref in refs:
                        self._require_exclusion(ref)
            return self._purge(layer, refs)

        result = self.privacy.erase(key, authorized=authorized, backup_days=self.policy['backup_days'],
                                    purge={layer: partial(purge, layer) for layer in _LAYERS})
        result['scope'] = 'local copy layers and linked preferences only'
        result['restore'] = _RESTORE
        result['outside_control'].extend(['other_ledgers', 'external_hindsight', 'physical_media'])
        return result

    def _visible(self, ref):
        # Already opaque. Passing this to allowed() would hash it a second time.
        return self.privacy._deny_reason(ref, (), None, None, False) is None

    def backup(self):
        """Capture one offline backup. Never overwrite a retained backup."""
        with self._current():
            self._directory(self.online)
            records = {layer: {} for layer in _LAYERS}
            for path in self.online.iterdir():
                layer, _, ref = path.stem.partition('-')
                if path != self._path(layer, ref):
                    raise ValueError('unexpected layer file')
                if self._visible(ref):
                    records[layer][ref] = _read(path)
            created = instant(self.clock())
            manifest = dict(policy=fingerprint(self.policy), created=created,
                            expires=created + self.policy['backup_days'] * 86400,
                            layers=list(_LAYERS), restore=_RESTORE, digest=fingerprint(records))
            _write_new(self.root / 'backup.json', records)
            _write_new(self.root / 'manifest.json', manifest)
            return manifest

    def _snapshot(self):
        manifest = _read(self.root / 'manifest.json')
        records = _read(self.root / 'backup.json')
        if (manifest['policy'] != fingerprint(self.policy) or manifest['layers'] != list(_LAYERS)
                or manifest['restore'] != _RESTORE or set(records) != set(_LAYERS)
                or manifest['expires'] != instant(manifest['created']) + self.policy['backup_days'] * 86400
                or manifest['digest'] != fingerprint(records)):
            raise ValueError('backup and recovery manifest disagree')
        for layer, rows in records.items():
            for ref, value in rows.items():
                self._path(layer, ref)
                if not isinstance(value, str):
                    raise ValueError('invalid backup content')
        return manifest, records

    def restore_manifest(self):
        """Verify backup metadata and count records excluded by the current authority."""
        with self._current():
            manifest, records = self._snapshot()
            excluded = {layer: sum(not self._visible(ref) for ref in rows)
                        for layer, rows in records.items()}
            return dict(manifest, backup_days=self.policy['backup_days'], excluded=excluded,
                        expired=instant(self.clock()) >= manifest['expires'])

    def restore(self, destination):
        """Publish only a filtered copy, sharing the live exclusion authority."""
        requested = Path(destination)
        target = requested.parent.resolve(strict=True) / requested.name
        if os.path.lexists(target) or target.is_relative_to(self.root):
            raise ValueError('expected a new directory outside the live store')
        with self._current(), tempfile.TemporaryDirectory(dir=target.parent) as work:
            manifest, records = self._snapshot()
            if instant(self.clock()) >= manifest['expires']:
                raise ValueError('snapshot expired')
            stage = Path(work) / 'filtered'
            stage.mkdir()
            (stage / 'online').mkdir()
            (stage / 'required').mkdir()
            for marker in self.required.iterdir():
                (stage / 'required' / marker.name).touch()
            _write_new(stage / 'policy.json', self.policy)
            for layer, rows in records.items():
                for ref, text in rows.items():
                    name = self._path(layer, ref).name
                    if self._visible(ref):
                        _write_new(stage / 'online' / name, text)
            if instant(self.clock()) >= manifest['expires'] or os.path.lexists(target):
                raise ValueError('snapshot expired or destination appeared')
            stage.rename(target)
        return LocalCopies(target, self.privacy, self.project, clock=self.clock)

    def expire(self):
        """Remove this dedicated snapshot only when the host runs due retention work."""
        with self.privacy._write():
            self._directory(self.root)
            manifest, _ = self._snapshot()
            if instant(self.clock()) < manifest['expires']:
                return False
            (self.root / 'backup.json').unlink()
            (self.root / 'manifest.json').unlink()
            return True
