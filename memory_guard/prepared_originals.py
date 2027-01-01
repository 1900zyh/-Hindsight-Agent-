"""Protected host preparation identities, independent of SDK acceptance.

The host supplies actual message digests and independently verified durable SDK
observations. Saved preparation records never restore a grant. Only a matching
consumed observation under fresh permission can release a sanitized HostTurn.
No controller, watcher, network client or engine writer is installed here.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
import json
import os
from os.path import samestat
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from .ledger import Ledger, encode, fingerprint, identifier
from .original_outbox import _identity, _permitted, _seal, _unseal
from .privacy import PrivacyStore, _clean, _digest
from .turns import HostTurn, turn_key


_ADMISSION = {'session_id', 'message_id', 'request_id', 'owner', 'primary_session', 'scope_identity'}
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')


def _admission(value):
    if not isinstance(value, dict) or set(value) != _ADMISSION:
        raise ValueError('invalid preparation admission')
    result = dict(value)
    if result['owner'] is not True or result['primary_session'] is not True:
        raise ValueError('expected a primary owner preparation')
    for name in _ADMISSION - {'owner', 'primary_session'}:
        identifier(result[name])
    return result


def _message_digest(value):
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise ValueError('invalid message digest')
    return value


@dataclass(frozen=True)
class PreparedObservation:
    """A trusted host's independent durable SDK lookup, never model evidence.

    The host checks the persisted store, own-session cut and complete message
    before creating this object. The index cannot verify an arbitrary caller's
    statement of durability or discover the SDK log itself.
    """
    client: str
    project: str
    bank_id: str
    admission: dict = field(repr=False)
    source_version: str
    message_digest: str
    state: str
    text: str | None = field(repr=False)
    durable: bool


class PreparedOriginals:
    """One encrypted preparation index for one host-bound client/project/bank.

    pending lists preparations, including ones already confirmed for handoff.
    The outbox separately tracks engine delivery and reconciles duplicate work.
    The independent privacy database must survive index backup or restoration.
    """
    def __init__(self, ledger: Ledger, *, bank_id: str):
        if not isinstance(ledger, Ledger):
            raise ValueError('expected project ledger')
        self.scope, self.bank = ledger.scope, identifier(bank_id)
        self.path = ledger.directory / 'prepared-originals.sqlite3'
        self.policy = ledger.directory.parent / 'privacy.sqlite3'
        try:
            scope = [self.scope.client, self.scope.project, self.bank]
            if encode(_clean(scope, ())) != encode(scope):
                raise ValueError('unsafe preparation scope')
            self._policy_identity = _identity(self.policy)
            with PrivacyStore(self.policy, self.scope.client, readonly=True):
                pass
            self.binding = encode(dict(format=1, client=self.scope.client, project=self.scope.project,
                bank=self.bank, policy=[self._policy_identity.st_dev, self._policy_identity.st_ino]))
            with ledger.connect(write=True):
                if not os.path.lexists(self.path):
                    with TemporaryDirectory(dir=self.path.parent, prefix='.prepared-init-') as folder:
                        temporary = Path(folder) / 'initial.sqlite3'
                        with closing(sqlite3.connect(temporary)) as db, db:
                            db.execute('PRAGMA synchronous=FULL')
                            db.execute('CREATE TABLE preparation_identity(binding TEXT PRIMARY KEY)')
                            db.execute('INSERT INTO preparation_identity VALUES(?)', (self.binding,))
                            db.execute('''CREATE TABLE preparations(
                                sequence INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT NOT NULL UNIQUE,
                                digest TEXT NOT NULL, payload BLOB)''')
                        try:
                            if os.name == 'nt':
                                os.rename(temporary, self.path)
                            else:
                                os.link(temporary, self.path)
                        except FileExistsError:
                            pass
                self._file_identity = _identity(self.path)
            with self._db():
                pass
        except Exception:
            raise ValueError('invalid preparation index') from None

    def _validate(self, db):
        if (not samestat(self._file_identity, _identity(self.path)) or
                not samestat(self._policy_identity, _identity(self.policy)) or
                list(db.execute('SELECT binding FROM preparation_identity')) != [(self.binding,)]):
            raise ValueError('preparation authority changed')

    @contextmanager
    def _db(self, *, write=False):
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=2)) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('PRAGMA secure_delete=ON')
            with db:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                self._validate(db)
                yield db

    def _ref(self, turn_id):
        return _digest(self.scope.client, turn_key(self.scope.project, turn_id))

    def _entropy(self, ref):
        return encode(['prepared-original', self.binding, ref]).encode('utf-8')

    def _excluded(self, ref):
        if not samestat(self._policy_identity, _identity(self.policy)):
            raise ValueError('preparation authority changed')
        with PrivacyStore(self.policy, self.scope.client, readonly=True) as policy:
            denied = policy._db.execute('SELECT 1 FROM blocked WHERE turn=?', (ref,)).fetchone() is not None
        if denied:
            with self._db(write=True) as db:
                db.execute('UPDATE preparations SET payload=NULL WHERE ref=?', (ref,))
        return denied

    def _allowed(self, turn, recheck):
        if not _permitted(recheck) or self._excluded(self._ref(turn.turn_id)):
            return False
        with PrivacyStore(self.policy, self.scope.client, readonly=True) as policy:
            return policy.allowed(turn_key(turn.project, turn.turn_id),
                sources=tuple(turn_key(turn.project, value) for value in turn.sources),
                subagent=turn.subagent, source_client=turn.source_client, session_client=turn.session_client)

    def _sanitize(self, turn):
        if (not isinstance(turn, HostTurn) or turn.source_client != self.scope.client or
                turn.session_client != self.scope.client or turn.project != self.scope.project):
            return None, 'source_mismatch'
        if not samestat(self._policy_identity, _identity(self.policy)):
            return None, 'policy_changed'
        with PrivacyStore(self.policy, self.scope.client) as policy:
            clean = policy.guard(turn_key(turn.project, turn.turn_id), turn.text,
                record=turn.record and not turn.withdrawn, subagent=turn.subagent,
                sources=tuple(turn_key(turn.project, value) for value in turn.sources),
                sensitive=turn.sensitive, source_client=turn.source_client, session_client=turn.session_client)
        if clean is None:
            self._excluded(self._ref(turn.turn_id))
            return None, 'excluded'
        if (turn.role != 'user' or turn.origin != 'user_turn' or turn.quoted or turn.chunked or
                not isinstance(clean, str) or not clean.strip()):
            return None, 'unverified_original'
        metadata = asdict(turn)
        metadata.pop('text')
        metadata.pop('sensitive')
        for name in ('source_client', 'session_client', 'project', 'turn_id', 'role', 'version', 'origin'):
            identifier(metadata[name])
        for name in ('key', 'context'):
            if not isinstance(metadata[name], str):
                return None, 'unsafe_metadata'
            if metadata[name]:
                identifier(metadata[name])
        if encode(_clean(metadata, turn.sensitive)) != encode(metadata):
            return None, 'unsafe_metadata'
        return replace(turn, text=clean, sensitive=()), None

    def prepare(self, turn: HostTurn, admission: dict, *, message_digest: str, recheck):
        """Commit only a preparation. No SDK acceptance or engine write is implied."""
        try:
            if not _permitted(recheck):
                return dict(status='blocked', reason='host_changed')
            admission, message_digest = _admission(admission), _message_digest(message_digest)
            if (not isinstance(turn, HostTurn) or turn.turn_id != json.dumps(
                    [admission['session_id'], admission['message_id']], ensure_ascii=False, separators=(',', ':'))):
                return dict(status='blocked', reason='admission_mismatch')
            if encode(_clean(admission, turn.sensitive)) != encode(admission):
                return dict(status='blocked', reason='unsafe_metadata')
            clean, reason = self._sanitize(turn)
            if clean is None:
                return dict(status='excluded' if reason == 'excluded' else 'blocked', reason=reason)
            value = dict(source=asdict(clean), admission=admission, original_digest=fingerprint(turn.text),
                         message_digest=message_digest)
            digest, ref = fingerprint(value), self._ref(clean.turn_id)
            try:
                payload = _seal(encode(value).encode('utf-8'), self._entropy(ref))
            except Exception:
                return dict(status='blocked', reason='protection')
            if not isinstance(payload, bytes) or not payload:
                return dict(status='blocked', reason='protection')
            with PrivacyStore(self.policy, self.scope.client) as policy, policy._write():
                if not self._allowed(clean, recheck):
                    return dict(status='blocked', reason='host_changed')
                with self._db(write=True) as db:
                    row = db.execute('SELECT sequence,digest,payload FROM preparations WHERE ref=?', (ref,)).fetchone()
                    if row:
                        state = 'excluded' if row[2] is None else 'duplicate' if row[1] == digest else 'conflict'
                        sequence = row[0]
                    else:
                        cursor = db.execute('INSERT INTO preparations(ref,digest,payload) VALUES(?,?,?)',
                                            (ref, digest, payload))
                        sequence, state = cursor.lastrowid, 'prepared'
            return dict(status=state, sequence=sequence, turn_id=clean.turn_id, source_version=clean.version)
        except Exception:
            return dict(status='blocked', reason='storage_unavailable')

    def _decode(self, row):
        if row[3] is None or self._excluded(row[1]):
            return None
        value = json.loads(_unseal(row[3], self._entropy(row[1])).decode('utf-8'))
        if fingerprint(value) != row[2]:
            raise ValueError('invalid protected preparation')
        fields = value['source']
        for name in ('sources', 'sensitive'):
            fields[name] = tuple(fields[name])
        turn = HostTurn(**fields)
        admission = _admission(value['admission'])
        _message_digest(value['message_digest'])
        _message_digest(value['original_digest'])
        if (self._ref(turn.turn_id) != row[1] or turn.project != self.scope.project or
                turn.source_client != self.scope.client or turn.session_client != self.scope.client or
                turn.sensitive or turn.turn_id != json.dumps([admission['session_id'], admission['message_id']],
                    ensure_ascii=False, separators=(',', ':'))):
            raise ValueError('invalid protected preparation scope')
        return turn, admission, value['message_digest'], value['original_digest']

    def pending(self, *, recheck):
        """Discover preparation identities under current permission, never return text."""
        authorized = True

        def check():
            nonlocal authorized
            authorized = authorized and _permitted(recheck)
            return authorized

        try:
            if not check():
                return []
            with self._db() as db:
                rows = db.execute('SELECT sequence,ref,digest,payload FROM preparations ORDER BY sequence').fetchall()
            result, selected = [], []
            for row in rows:
                if not check():
                    return []
                decoded = self._decode(row)
                if decoded is None:
                    continue
                turn, admission, message_digest, _ = decoded
                clean, reason = self._sanitize(turn)
                if reason is None and clean == turn and self._allowed(turn, check):
                    result.append(dict(sequence=row[0], turn_id=turn.turn_id, source_version=turn.version,
                                       admission=admission, message_digest=message_digest))
                    selected.append(turn)
            return result if check() and all(self._allowed(turn, check) for turn in selected) and authorized else []
        except Exception:
            return []

    def confirm(self, turn_id: str, observation: PreparedObservation, *, recheck):
        """Return a sanitized original only after a matching durable consumption.

        This is a handoff check, not acknowledgement of an outbox or engine
        write. Confirmed records remain discoverable to recover a lost handoff.
        """
        try:
            if not _permitted(recheck) or not isinstance(observation, PreparedObservation):
                return None
            observed = asdict(observation)
            if (observed['durable'] is not True or observed['state'] != 'consumed' or
                    (observed['client'], observed['project'], observed['bank_id']) !=
                    (self.scope.client, self.scope.project, self.bank) or not isinstance(observed['text'], str)):
                return None
            admission = _admission(observed['admission'])
            message_digest = _message_digest(observed['message_digest'])
            with self._db() as db:
                row = db.execute('SELECT sequence,ref,digest,payload FROM preparations WHERE ref=?',
                                 (self._ref(turn_id),)).fetchone()
            decoded = self._decode(row) if row else None
            if decoded is None:
                return None
            turn, expected, expected_message, original_digest = decoded
            if (turn.turn_id != turn_id or admission != expected or observed['source_version'] != turn.version or
                    message_digest != expected_message or fingerprint(observed['text']) != original_digest):
                return None
            clean, reason = self._sanitize(turn)
            return clean if reason is None and clean == turn and self._allowed(turn, recheck) else None
        except Exception:
            return None
