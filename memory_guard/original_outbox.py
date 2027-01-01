"""Encrypted original handoff for one explicitly authorized host and bank.

No listener, model client, timer or saved grant is installed. A pending row
only acknowledges the local handoff. Uncertain remote writes require readback
and a fresh host decision before an absent document can be submitted again.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from inspect import iscoroutine
import json
import os
from os.path import samestat
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from .guarded_retain import GuardedRetain
from .ledger import Ledger, encode, fingerprint, identifier
from .privacy import PrivacyStore, _clean, _digest
from .turns import HostTurn, turn_key


def _seal(payload: bytes, entropy: bytes) -> bytes:
    import win32crypt
    return win32crypt.CryptProtectData(payload, 'Hindsight original handoff', entropy, None, None, 1)


def _unseal(payload: bytes, entropy: bytes) -> bytes:
    import win32crypt
    return win32crypt.CryptUnprotectData(payload, entropy, None, None, 1)[1]


def _permitted(recheck):
    if not callable(recheck):
        return False
    try:
        value = recheck()
        if iscoroutine(value):
            value.close()
        return value is True
    except Exception:
        return False


def _identity(path):
    stat = path.stat()
    if path.resolve(strict=True) != path or not path.is_file() or not stat.st_ino or stat.st_nlink != 1:
        raise ValueError('invalid original authority')
    return stat


class OriginalOutbox:
    """One project-local encrypted index, with process-held delivery exclusion.

    The trusted host must provide a new synchronous recheck for every access.
    The privacy database remains independent and must never be rolled back
    together with this outbox. No remote deletion or erasure is performed.
    """
    def __init__(self, ledger: Ledger, *, bank_id: str):
        if not isinstance(ledger, Ledger):
            raise ValueError('expected project ledger')
        self.scope, self.bank = ledger.scope, identifier(bank_id)
        self.path = ledger.directory / 'originals.sqlite3'
        self.policy = ledger.directory.parent / 'privacy.sqlite3'
        self.lock_path = ledger.directory / 'originals-request.sqlite3'
        try:
            scope = [self.scope.client, self.scope.project, self.bank]
            if encode(_clean(scope, ())) != encode(scope):
                raise ValueError('invalid original scope')
            self._policy_identity = _identity(self.policy)
            with PrivacyStore(self.policy, self.scope.client, readonly=True):
                pass
            self.binding = encode(dict(format=1, client=self.scope.client, project=self.scope.project,
                bank=self.bank, policy=[self._policy_identity.st_dev, self._policy_identity.st_ino]))
            # Serialize first publication with every other constructor.
            with ledger.connect(write=True):
                if not os.path.lexists(self.path):
                    # Only a fully committed empty schema reaches final path.
                    with TemporaryDirectory(dir=self.path.parent, prefix='.original-init-') as folder:
                        temporary = Path(folder) / 'initial.sqlite3'
                        with closing(sqlite3.connect(temporary)) as db, db:
                            db.execute('PRAGMA synchronous=FULL')
                            db.execute('CREATE TABLE original_identity(binding TEXT PRIMARY KEY)')
                            db.execute('INSERT INTO original_identity VALUES(?)', (self.binding,))
                            db.execute('''CREATE TABLE originals(
                                sequence INTEGER PRIMARY KEY AUTOINCREMENT, ref TEXT NOT NULL UNIQUE,
                                digest TEXT NOT NULL, payload BLOB, state TEXT NOT NULL
                                CHECK(state IN ('pending','review','stored','excluded')))''')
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
            raise ValueError('invalid original outbox') from None

    def _validate(self, db):
        if (not samestat(self._file_identity, _identity(self.path)) or
                not samestat(self._policy_identity, _identity(self.policy)) or
                list(db.execute('SELECT binding FROM original_identity')) != [(self.binding,)]):
            raise ValueError('original authority changed')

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
        return encode([self.binding, ref]).encode('utf-8')

    def _row(self, turn_id):
        with self._db() as db:
            return db.execute('SELECT sequence,ref,digest,payload,state FROM originals WHERE ref=?',
                              (self._ref(turn_id),)).fetchone()

    def _exclude(self, turn_id):
        with self._db(write=True) as db:
            db.execute("UPDATE originals SET payload=NULL,state='excluded' WHERE ref=?", (self._ref(turn_id),))

    def _allowed(self, turn, recheck):
        if not _permitted(recheck):
            return False
        if not samestat(self._policy_identity, _identity(self.policy)):
            return False
        with PrivacyStore(self.policy, self.scope.client, readonly=True) as policy:
            return policy.allowed(turn_key(turn.project, turn.turn_id),
                sources=tuple(turn_key(turn.project, value) for value in turn.sources),
                subagent=turn.subagent, source_client=turn.source_client, session_client=turn.session_client)

    def _purge_if_forbidden(self, turn):
        if not samestat(self._policy_identity, _identity(self.policy)):
            return False
        with PrivacyStore(self.policy, self.scope.client, readonly=True) as policy:
            if not policy.allowed(turn_key(turn.project, turn.turn_id),
                    sources=tuple(turn_key(turn.project, value) for value in turn.sources), subagent=turn.subagent):
                self._exclude(turn.turn_id)
                return True
        return False

    def _known_excluded(self, ref):
        if not samestat(self._policy_identity, _identity(self.policy)):
            raise ValueError('original authority changed')
        with PrivacyStore(self.policy, self.scope.client, readonly=True) as policy:
            excluded = policy._db.execute('SELECT 1 FROM blocked WHERE turn=?', (ref,)).fetchone() is not None
        if excluded:
            with self._db(write=True) as db:
                db.execute("UPDATE originals SET payload=NULL,state='excluded' WHERE ref=?", (ref,))
        return excluded

    def _prepare(self, turn, recheck):
        if not _permitted(recheck):
            return None, 'host_changed'
        if (not isinstance(turn, HostTurn) or turn.source_client != self.scope.client or
                turn.session_client != self.scope.client or turn.project != self.scope.project):
            return None, 'source_mismatch'
        turn_key(turn.project, turn.turn_id)
        if not samestat(self._policy_identity, _identity(self.policy)):
            return None, 'policy_changed'
        with PrivacyStore(self.policy, self.scope.client) as policy:
            if not samestat(self._policy_identity, _identity(self.policy)):
                return None, 'policy_changed'
            clean = policy.guard(turn_key(turn.project, turn.turn_id), turn.text,
                record=turn.record and not turn.withdrawn, subagent=turn.subagent,
                sources=tuple(turn_key(turn.project, value) for value in turn.sources),
                sensitive=turn.sensitive, source_client=turn.source_client, session_client=turn.session_client)
        if clean is None:
            self._exclude(turn.turn_id)
            return None, 'excluded'
        if (turn.role != 'user' or turn.origin != 'user_turn' or turn.quoted or turn.chunked or
                not isinstance(clean, str) or not clean.strip()):
            return None, 'unverified_original'
        body = asdict(turn)
        body.pop('text')
        body.pop('sensitive')
        for name in ('source_client', 'session_client', 'project', 'turn_id', 'role', 'version', 'origin'):
            identifier(body[name])
        for name in ('key', 'context'):
            if not isinstance(body[name], str):
                return None, 'unsafe_metadata'
            if body[name]:
                identifier(body[name])
        if encode(_clean(body, turn.sensitive)) != encode(body):
            return None, 'unsafe_metadata'
        return replace(turn, text=clean, sensitive=()), None

    def _decode(self, row, turn_id):
        if row[4] == 'excluded' or row[3] is None:
            return None
        value = json.loads(_unseal(row[3], self._entropy(row[1])).decode('utf-8'))
        if fingerprint(value) != row[2]:
            raise ValueError('invalid protected original')
        for key in ('sources', 'sensitive'):
            value[key] = tuple(value[key])
        turn = HostTurn(**value)
        if ((turn_id is not None and turn.turn_id != turn_id) or self._ref(turn.turn_id) != row[1] or turn.project != self.scope.project or
                turn.source_client != self.scope.client or turn.session_client != self.scope.client or turn.sensitive):
            raise ValueError('invalid protected scope')
        return turn

    def enqueue(self, turn: HostTurn, *, recheck):
        """Persist a sanitized original locally. This does not confirm engine storage."""
        try:
            clean, reason = self._prepare(turn, recheck)
            if clean is None:
                return dict(status='excluded' if reason == 'excluded' else 'blocked', reason=reason)
            value = asdict(clean)
            digest, ref = fingerprint(value), self._ref(clean.turn_id)
            try:
                payload = _seal(encode(value).encode('utf-8'), self._entropy(ref))
            except Exception:
                return dict(status='blocked', reason='protection')
            if not isinstance(payload, bytes) or not payload:
                return dict(status='blocked', reason='protection')
            if not self._allowed(clean, recheck):
                excluded = self._purge_if_forbidden(clean)
                return dict(status='excluded' if excluded else 'blocked', reason='host_changed')
            # A short privacy write reservation prevents a cooperative block
            # from committing between this last policy check and queue commit.
            # The host callback and these two files share no atomic transaction.
            with PrivacyStore(self.policy, self.scope.client) as policy, policy._write():
                if not self._allowed(clean, recheck):
                    excluded = self._purge_if_forbidden(clean)
                    return dict(status='excluded' if excluded else 'blocked', reason='host_changed')
                with self._db(write=True) as db:
                    row = db.execute('SELECT sequence,digest,state FROM originals WHERE ref=?', (ref,)).fetchone()
                    if row:
                        state = 'excluded' if row[2] == 'excluded' else 'duplicate' if row[1] == digest else 'conflict'
                        sequence = row[0]
                    else:
                        cursor = db.execute("INSERT INTO originals(ref,digest,payload,state) VALUES(?,?,?,'pending')",
                                            (ref, digest, payload))
                        state, sequence = 'pending', cursor.lastrowid
            return dict(status=state, sequence=sequence, turn_id=clean.turn_id, source_version=clean.version)
        except Exception:
            return dict(status='blocked', reason='storage_unavailable')

    def lookup(self, client, project, turn_id, *, recheck):
        try:
            if (client, project) != (self.scope.client, self.scope.project) or not _permitted(recheck):
                return None
            row = self._row(turn_id)
            if row is None or self._known_excluded(row[1]):
                return None
            turn = self._decode(row, turn_id)
            if turn is None:
                return None
            clean, reason = self._prepare(turn, recheck)
            return clean if reason is None and clean == turn and self._allowed(clean, recheck) else None
        except Exception:
            return None

    def pending(self, *, recheck):
        """Discover restart work under fresh permission, without returning bodies."""
        authorized = True

        def check():
            nonlocal authorized
            authorized = authorized and _permitted(recheck)
            return authorized

        try:
            if not check():
                return []
            with self._db() as db:
                rows = db.execute("SELECT sequence,ref,digest,payload,state FROM originals "
                                  "WHERE state IN ('pending','review') ORDER BY sequence").fetchall()
            result = []
            for row in rows:
                if not check():
                    return []
                if self._known_excluded(row[1]):
                    continue
                turn = self._decode(row, None)
                clean, reason = self._prepare(turn, check)
                if not authorized:
                    return []
                if reason is None and clean == turn and self._allowed(turn, check):
                    result.append(dict(sequence=row[0], turn_id=turn.turn_id, source_version=turn.version, state=row[4]))
            # Recheck every selected source after decrypting the whole batch.
            return result if check() and all(self.lookup(self.scope.client, self.scope.project,
                item['turn_id'], recheck=check) is not None for item in result) and authorized else []
        except Exception:
            return []

    def status(self):
        """Return counts only. This method never decrypts original content."""
        try:
            with self._db() as db:
                counts = dict.fromkeys(('pending', 'review', 'stored', 'excluded'), 0)
                counts.update(db.execute('SELECT state,count(*) FROM originals GROUP BY state'))
                return counts
        except Exception:
            raise ValueError('original status unavailable') from None

    def _state(self, turn_id, state):
        with self._db(write=True) as db:
            db.execute("UPDATE originals SET state=? WHERE ref=? AND state<>'excluded'",
                       (state, self._ref(turn_id)))

    async def deliver(self, turn_id, writer: GuardedRetain, *, recheck, retry_absent=False):
        """Deliver once, preserving uncertainty across cancellation and process death.

        retry_absent=True is the current host's statement that the old remote
        request has ended. A fresh absent readback is still required.
        """
        if type(retry_absent) is not bool:
            return dict(status='blocked', reason='invalid_retry')
        if not _permitted(recheck):
            return dict(status='blocked', reason='host_changed')
        try:
            bound = (isinstance(writer, GuardedRetain) and writer.scope == self.scope and writer.bank == self.bank
                     and writer.path == self.policy)
        except Exception:
            bound = False
        if not bound:
            return dict(status='blocked', reason='writer_mismatch')
        try:
            if os.path.lexists(self.lock_path) and (_identity(self.lock_path).st_size != 0):
                return dict(status='blocked', reason='invalid_lock')
            with closing(sqlite3.connect(self.lock_path, timeout=0)) as lock:
                try:
                    lock.execute('BEGIN IMMEDIATE')
                except sqlite3.OperationalError as error:
                    if getattr(error, 'sqlite_errorcode', None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        return dict(status='busy')
                    raise
                lock_identity = _identity(self.lock_path)
                row = self._row(turn_id)
                if row is None:
                    return dict(status='blocked', reason='missing_original')
                if row[4] == 'excluded':
                    return dict(status='excluded')
                turn = self.lookup(self.scope.client, self.scope.project, turn_id, recheck=recheck)
                if turn is None:
                    latest = self._row(turn_id)
                    return dict(status='excluded' if latest and latest[4] == 'excluded' else 'blocked',
                                reason='original_unavailable')
                self._state(turn_id, 'review')
                authorized = True

                def check():
                    nonlocal authorized
                    try:
                        with self._db():
                            pass
                        authorized = (authorized and samestat(lock_identity, _identity(self.lock_path))
                            and writer.scope == self.scope and writer.bank == self.bank and writer.path == self.policy
                            and self._allowed(turn, recheck))
                        if not authorized:
                            self._purge_if_forbidden(turn)
                        return authorized
                    except Exception:
                        authorized = False
                        return False

                if not check():
                    return dict(status='review', reason='host_changed')
                if row[4] in ('review', 'stored'):
                    result = await writer.reconcile(turn, recheck=check)
                    if isinstance(result, dict) and result.get('status') == 'absent':
                        if not retry_absent or not check():
                            return dict(status='review', reason='absent')
                        result = await writer.retain(turn, recheck=check)
                else:
                    result = await writer.retain(turn, recheck=check)
                if not check():
                    self._purge_if_forbidden(turn)
                    return dict(status='review', reason='host_changed')
                with PrivacyStore(self.policy, self.scope.client, readonly=True) as policy:
                    expected = 'turn-' + policy.turn_ref(turn_key(turn.project, turn.turn_id))
                if (isinstance(result, dict) and result.get('status') in ('retained', 'duplicate') and
                        result.get('document_id') == expected and result.get('trace_mode') in ('disabled', 'metadata')):
                    with PrivacyStore(self.policy, self.scope.client) as policy, policy._write():
                        if not check():
                            return dict(status='review', reason='host_changed')
                        self._state(turn_id, 'stored')
                    return dict(status=result['status'], document_id=expected, trace_mode=result['trace_mode'],
                                sequence=row[0], turn_id=turn.turn_id, source_version=turn.version)
                if isinstance(result, dict) and result.get('status') == 'excluded':
                    self._exclude(turn_id)
                    return dict(status='excluded')
                state = result.get('status') if isinstance(result, dict) else None
                return dict(status=state if state in ('conflict', 'blocked', 'review') else 'review',
                            reason='unverified_delivery')
        except Exception:
            return dict(status='review', reason='storage_unavailable')
