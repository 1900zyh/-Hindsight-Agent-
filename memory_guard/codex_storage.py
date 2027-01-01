"""Native Codex submission storage composed by a trusted supervisor.

Preparation is keyed by the native session and turn, before a user message ID
exists. The encrypted outbox stores local preparation text only. Delivery is
released after the host independently folds the complete native rollout.
No hook, watcher, credential lookup or model is installed by this module.
"""
from __future__ import annotations

import asyncio
from contextlib import closing, contextmanager
from dataclasses import asdict
from hashlib import sha256
from inspect import isawaitable, iscoroutine
import json
import os
from os.path import samestat
import sqlite3
from tempfile import TemporaryDirectory
from uuid import UUID

from .dsh_storage import UserRevision
from .guarded_retain import GuardedRetain
from .ledger import Ledger, encode, fingerprint, identifier
from .original_outbox import OriginalOutbox, _identity, _permitted, _seal, _unseal
from .privacy import PrivacyStore, _clean
from .turns import HostTurn, turn_key


_ADMISSION = {'client', 'project', 'bank', 'scope_identity', 'submission_id', 'session_id',
              'native_turn_id', 'prompt_digest'}
_OBSERVATION = {'state', 'session_id', 'turn_id', 'cwd', 'message_id', 'retained_message_id',
                'source_version', 'text', 'prompt_digest', 'ordinal', 'start_ordinal',
                'context_ordinal', 'retained_ordinal', 'complete_ordinal', 'event_count'}
_ABORT_OBSERVATION = _OBSERVATION | {'terminal_kind', 'terminal_reason', 'abort_notice_ordinal'}


def _uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def _digest(value):
    return sha256(value.encode('utf8')).hexdigest()


def _turn_id(admission):
    return json.dumps([admission['session_id'], admission['native_turn_id']], separators=(',', ':'))


class CodexHostStorage:
    """One fixed project, native submission registry and encrypted original outbox.

    is_authorized(admission) must consult the supervisor's current independent
    owner/session registry. Persisted submissions never restore permissions.
    The supervisor supplies a consumed observation from the strict native fold.
    That trusted boundary is checked for consistency here and grants no rights.
    """
    def __init__(self, ledger, sources, *, bank_id, scope_identity, cwd, is_authorized,
                 review_correction=None):
        if not isinstance(ledger, Ledger) or ledger.scope.client != 'codex':
            raise ValueError('expected a Codex project ledger')
        if not callable(is_authorized) or review_correction is not None and not callable(review_correction):
            raise TypeError('expected synchronous supervisor policy')
        from pathlib import Path
        directory = Path(cwd)
        if not directory.is_absolute() or not directory.resolve(strict=True).is_dir():
            raise ValueError('expected fixed project directory')
        self.cwd = str(directory.resolve(strict=True))
        self._cwd_identity = directory.stat()
        self.ledger, self.scope = ledger, ledger.scope
        self.bank, self.scope_identity = identifier(bank_id), identifier(scope_identity)
        self.policy = ledger.directory.parent / 'privacy.sqlite3'
        self._authorize, self._review = is_authorized, review_correction
        self._closed = False
        self._serial = asyncio.Lock()
        with PrivacyStore(self.policy, 'codex'):
            pass
        self.outbox = OriginalOutbox(ledger, bank_id=self.bank)
        self.writer = GuardedRetain(ledger, sources, bank_id=self.bank)
        self.path = ledger.directory / 'codex-preparations.sqlite3'
        self._policy_identity = _identity(self.policy)
        self._binding = encode(dict(client='codex', project=self.scope.project, bank=self.bank,
            scope_identity=self.scope_identity, cwd=self.cwd,
            cwd_identity=[self._cwd_identity.st_dev, self._cwd_identity.st_ino],
            policy=[self._policy_identity.st_dev, self._policy_identity.st_ino]))
        with ledger.connect(write=True):
            if not os.path.lexists(self.path):
                with TemporaryDirectory(dir=self.path.parent, prefix='.codex-prepare-') as folder:
                    temporary = directory.__class__(folder) / 'new.sqlite3'
                    with closing(sqlite3.connect(temporary)) as db, db:
                        db.execute('PRAGMA synchronous=FULL')
                        db.execute('CREATE TABLE identity(binding TEXT PRIMARY KEY)')
                        db.execute('INSERT INTO identity VALUES(?)', (self._binding,))
                        db.execute('''CREATE TABLE preparations(ref TEXT PRIMARY KEY,
                            digest TEXT NOT NULL,payload BLOB NOT NULL,native_binding TEXT)''')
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

    @contextmanager
    def _db(self, *, write=False):
        from pathlib import Path
        if (self._closed or not samestat(_identity(self.policy), self._policy_identity) or
                not samestat(_identity(self.path), self._file_identity) or
                str(Path(self.cwd).resolve(strict=True)) != self.cwd or
                not samestat(Path(self.cwd).stat(), self._cwd_identity)):
            raise PermissionError('Codex storage binding changed')
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=2)) as db:
            with db:
                db.execute('PRAGMA synchronous=FULL')
                db.execute('PRAGMA secure_delete=ON')
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                if list(db.execute('SELECT binding FROM identity')) != [(self._binding,)]:
                    raise PermissionError('Codex preparation identity changed')
                yield db

    def _admission(self, payload):
        admission = {key: payload[key] for key in _ADMISSION}
        if ((admission['client'], admission['project'], admission['bank'], admission['scope_identity']) !=
                ('codex', self.scope.project, self.bank, self.scope_identity) or
                not all(_uuid(admission[key]) for key in ('submission_id', 'session_id', 'native_turn_id')) or
                not isinstance(admission['prompt_digest'], str) or len(admission['prompt_digest']) != 64 or
                any(c not in '0123456789abcdef' for c in admission['prompt_digest'])):
            raise ValueError('invalid native Codex admission')
        return admission

    def _check(self, recheck, admission=None):
        allowed = True
        def current():
            nonlocal allowed
            allowed = allowed and not self._closed and _permitted(recheck) and not self._closed
            if allowed and admission is not None:
                allowed = (_permitted(lambda: self._authorize(dict(admission))) and not self._closed and
                           _permitted(recheck) and not self._closed)
            return allowed
        return current

    def _row(self, admission):
        ref = fingerprint([admission['session_id'], admission['native_turn_id']])
        with self._db() as db:
            row = db.execute('SELECT digest,payload,native_binding FROM preparations WHERE ref=?', (ref,)).fetchone()
        if not row:
            raise PermissionError('native preparation unavailable')
        value = json.loads(_unseal(row[1], encode([self._binding, ref]).encode('utf8')).decode('utf8'))
        if value['admission'] != admission or fingerprint(value) != row[0]:
            raise PermissionError('native preparation mismatch')
        return ref, value, self._native(row[2], ref)

    def _native(self, sealed, ref):
        if sealed is None:
            return None
        # Retain the actual message binding under the same OS protection as
        # the prepared original, with a separate purpose-bound payload.
        value = json.loads(_unseal(sealed, encode([self._binding, ref, 'native-consumption']).encode('utf8')))
        if not isinstance(value, dict) or set(value) != {'binding', 'digest'} or fingerprint(value['binding']) != value['digest']:
            raise PermissionError('native binding changed')
        return value['binding']

    def _source(self, admission, text, approval):
        if not isinstance(text, str) or not text.strip() or _digest(text) != admission['prompt_digest']:
            raise ValueError('native prompt mismatch')
        if not isinstance(approval, dict) or set(approval) != {'policy', 'provenance', 'topic'}:
            raise ValueError('expected original review')
        policy, provenance = approval['policy'], approval['provenance']
        flags = {'record', 'withdrawn', 'subagent', 'temporary', 'project_only', 'quoted', 'chunked'}
        if (not isinstance(policy, dict) or set(policy) != flags | {'sensitive'} or
                any(type(policy[key]) is not bool for key in flags) or
                not isinstance(policy['sensitive'], list) or
                not isinstance(provenance, dict) or set(provenance) != {'version', 'context', 'sources'} or
                not isinstance(provenance['sources'], list) or
                not isinstance(provenance['context'], str)):
            raise ValueError('invalid original review')
        topic = approval['topic']
        if topic is not None and (not isinstance(topic, dict) or set(topic) != {'key', 'value'}):
            raise ValueError('invalid reviewed topic')
        return HostTurn('codex', 'codex', self.scope.project, _turn_id(admission), 'user', text,
            version=identifier(provenance['version']), context=provenance['context'],
            sources=tuple(provenance['sources']), sensitive=tuple(policy['sensitive']),
            key=identifier(topic['key']) if topic else '', **{key: policy[key] for key in flags})

    def _prepare(self, payload, admission, check):
        turn = self._source(admission, payload['text'], payload['approval'])
        # A later restrictive review must persist even when a conflicting
        # earlier preparation exists. No conflicting metadata can bypass it.
        clean, reason = self.outbox._prepare(turn, check)
        if clean is None:
            return dict(status='excluded' if reason == 'excluded' else 'blocked', reason=reason,
                submission_id=admission['submission_id'], native_turn_id=admission['native_turn_id'],
                prompt_digest=admission['prompt_digest'])
        # Keep the canonical sanitized source and exact original digest. The
        # sensitive literal list is consumed during sanitization and is never
        # needed again to confirm a later matching native observation.
        value = dict(admission=admission, source=asdict(clean))
        if encode(_clean(value, turn.sensitive)) != encode(value):
            raise ValueError('unsafe preparation metadata')
        ref = fingerprint([admission['session_id'], admission['native_turn_id']])
        sealed = _seal(encode(value).encode('utf8'), encode([self._binding, ref]).encode('utf8'))
        if not isinstance(sealed, bytes) or not sealed:
            raise ValueError('preparation protection unavailable')
        if not check():
            raise PermissionError('Codex current permission unavailable')
        with self._db(write=True) as db:
            previous = db.execute('SELECT digest FROM preparations WHERE ref=?', (ref,)).fetchone()
            if previous and previous[0] != fingerprint(value):
                return dict(status='conflict')
            if not previous:
                db.execute('INSERT INTO preparations(ref,digest,payload) VALUES(?,?,?)',
                           (ref, fingerprint(value), sealed))
        queued = self.outbox.enqueue(turn, recheck=check)
        if queued.get('status') not in ('pending', 'duplicate'):
            return queued
        return dict(status='duplicate' if previous else 'prepared', submission_id=admission['submission_id'],
            native_turn_id=admission['native_turn_id'], prompt_digest=admission['prompt_digest'])

    def _confirmed(self, payload, admission, check):
        observation = payload['observation']
        ref, prepared, previous = self._row(admission)
        if (not isinstance(observation, dict) or set(observation) not in (_OBSERVATION, _ABORT_OBSERVATION) or
                observation['state'] != 'consumed' or observation['session_id'] != admission['session_id'] or
                observation['turn_id'] != admission['native_turn_id'] or observation['cwd'] != self.cwd or
                observation['prompt_digest'] != admission['prompt_digest'] or not _uuid(observation['message_id']) or
                not isinstance(observation['text'], str) or _digest(observation['text']) != admission['prompt_digest'] or
                not observation['retained_message_id'].startswith('msg_') or
                not _uuid(observation['retained_message_id'][4:]) or
                not observation['source_version'].startswith('retained_') or
                not _uuid(observation['source_version'][9:])):
            raise PermissionError('native consumption unavailable')
        order = [observation[key] for key in ('start_ordinal', 'context_ordinal', 'retained_ordinal',
            'ordinal', 'complete_ordinal', 'event_count')]
        if any(type(value) is not int or value < 0 for value in order) or any(a >= b for a, b in zip(order, order[1:])):
            raise PermissionError('native event order unavailable')
        if set(observation) == _ABORT_OBSERVATION:
            notice = observation['abort_notice_ordinal']
            if (observation['terminal_kind'] != 'turn_aborted' or observation['terminal_reason'] != 'interrupted' or
                    type(notice) is not int or not observation['ordinal'] < notice < observation['complete_ordinal']):
                raise PermissionError('native interruption binding unavailable')
        turn = self.outbox.lookup('codex', self.scope.project, _turn_id(admission), recheck=check)
        fields = dict(prepared['source'])
        for name in ('sources', 'sensitive'):
            fields[name] = tuple(fields[name])
        expected = HostTurn(**fields)
        if (expected.source_client != 'codex' or expected.session_client != 'codex' or
                expected.project != self.scope.project or expected.turn_id != _turn_id(admission) or
                expected.role != 'user' or expected.origin != 'user_turn' or expected.sensitive):
            raise PermissionError('native original binding changed')
        # Compare to the outbox's canonical privacy-sanitized version.
        clean, reason = self.outbox._prepare(expected, check)
        if reason is not None or turn != clean or turn is None:
            raise PermissionError('native original unavailable')
        native = encode({key: observation[key] for key in ('message_id', 'retained_message_id', 'source_version')})
        if not check():
            raise PermissionError('Codex current permission unavailable')
        with self._db(write=True) as db:
            if previous is not None and previous != native:
                raise PermissionError('native message binding changed')
            current = self._native(db.execute('SELECT native_binding FROM preparations WHERE ref=?', (ref,)).fetchone()[0], ref)
            if current not in (None, native):
                raise PermissionError('native message binding changed')
            if current is None:
                sealed = _seal(encode(dict(binding=native, digest=fingerprint(native))).encode('utf8'),
                    encode([self._binding, ref, 'native-consumption']).encode('utf8'))
                if not isinstance(sealed, bytes) or not sealed:
                    raise PermissionError('native binding protection unavailable')
                db.execute('UPDATE preparations SET native_binding=? WHERE ref=?', (sealed, ref))
        return turn

    def _qualify(self, turn, admission, check, revalidate):
        base = dict(submission_id=admission['submission_id'], qualified=True, changed=False)
        if self._review is None:
            return dict(base, status='not_configured')
        revision = self._review(turn, dict(admission))
        if isawaitable(revision):
            if iscoroutine(revision):
                revision.close()
            raise TypeError('expected synchronous correction review')
        if not check():
            raise PermissionError('Codex permission changed during review')
        if not revalidate():
            raise PermissionError('Codex original changed during review')
        if revision is None:
            return dict(base, status='no_change')
        if type(revision) is not UserRevision:
            raise TypeError('expected reviewed user revision')
        data = asdict(revision)
        with PrivacyStore(self.policy, 'codex') as policy:
            key = turn_key(turn.project, turn.turn_id)
            guarded = policy.guard(key, data, sources=tuple(turn_key(turn.project, p) for p in turn.sources),
                record=turn.record and not turn.withdrawn, subagent=turn.subagent, sensitive=turn.sensitive,
                source_client='codex', session_client='codex')
            if guarded is None or encode(guarded) != encode(data) or not check():
                raise PermissionError('Codex review unavailable')
            turn_ref = policy.turn_ref(key)
        event = 'codex-user-' + fingerprint([self.scope.client, self.scope.project, turn_ref, turn.version])
        if not check():
            raise PermissionError('Codex current permission unavailable')
        current = self.ledger.record(revision.claim, event_id=event, source='user-turn-' + turn_ref, kind='user',
            value=revision.value, action=revision.action, expected=revision.expected, effective=revision.effective,
            reason=revision.reason, source_scope=self.scope, turn_ref=turn_ref, fragment=fingerprint(turn.text))
        if not check():
            return dict(submission_id=admission['submission_id'], status='review', qualified=False)
        return dict(submission_id=admission['submission_id'], status='qualified', qualified=True,
                    changed=True, revision=current, event_id=event)

    async def dispatch(self, operation, payload, *, recheck):
        if not isinstance(payload, dict):
            return dict(status='blocked', reason='invalid_payload')
        try:
            payload = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
            if operation in ('pending', 'status'):
                outer = self._check(recheck)
                if payload or not outer():
                    raise PermissionError('discovery unavailable')
                if operation == 'status':
                    return dict(status='ok', counts=self.outbox.status())
                with self._db() as db:
                    rows = db.execute('SELECT ref,digest,payload FROM preparations ORDER BY rowid').fetchall()
                items = []
                for ref, digest, sealed in rows:
                    value = json.loads(_unseal(sealed, encode([self._binding, ref]).encode('utf8')).decode('utf8'))
                    admission = self._admission(value['admission'])
                    if fingerprint(value) != digest:
                        raise ValueError('preparation changed')
                    fields = value['source']
                    with PrivacyStore(self.policy, 'codex', readonly=True) as policy:
                        allowed = policy.allowed(turn_key(self.scope.project, _turn_id(admission)),
                            sources=tuple(turn_key(self.scope.project, parent) for parent in fields['sources']),
                            subagent=fields['subagent'], source_client=fields['source_client'],
                            session_client=fields['session_client'])
                    if not allowed:
                        continue
                    permission = self._check(outer, admission)
                    # An inaccessible prepared turn may contain an unreviewed
                    # correction. Omission must never clear the startup barrier.
                    if not permission() or self.outbox.lookup('codex', self.scope.project,
                            _turn_id(admission), recheck=permission) is None:
                        return dict(status='blocked', reason='unresolved_preparation', items=[])
                    items.append(admission)
                return dict(status='ok', items=items) if outer() and all(
                    self._check(outer, admission)() for admission in items) else dict(status='blocked', items=[])
            admission = self._admission(payload)
            # The independently bound supervisor may tighten privacy after
            # recording permission was withdrawn. Its live outer recheck still
            # attests the actual primary session and this fixed project.
            check = self._check(recheck, None if operation == 'excluded' else admission)
            if not check():
                raise PermissionError('Codex permission unavailable')
            if operation == 'excluded' and set(payload) == _ADMISSION | {'text', 'approval'}:
                turn = self._source(admission, payload['text'], payload['approval'])
                if turn.record and not any((turn.withdrawn, turn.subagent, turn.temporary, turn.quoted, turn.chunked)):
                    raise ValueError('expected a restrictive original review')
                with PrivacyStore(self.policy, 'codex') as policy:
                    policy.guard(turn_key(turn.project, turn.turn_id), turn.text, record=False,
                        sources=tuple(turn_key(turn.project, p) for p in turn.sources), sensitive=turn.sensitive,
                        subagent=turn.subagent, source_client='codex', session_client='codex')
                self.outbox.pending(recheck=check)
                return dict(status='excluded', excluded=True, submission_id=admission['submission_id'],
                    native_turn_id=admission['native_turn_id'], prompt_digest=admission['prompt_digest']) if check() else dict(status='blocked')
            if operation == 'prepare' and set(payload) == _ADMISSION | {'text', 'approval'}:
                return self._prepare(payload, admission, check)
            if operation not in ('qualify', 'observe') or set(payload) != _ADMISSION | {'observation'}:
                raise ValueError('unknown native operation')
            turn = self._confirmed(payload, admission, check)
            if operation == 'qualify':
                return self._qualify(turn, admission, check, lambda: self._confirmed(payload, admission, check) == turn)
            async with self._serial:
                if not check():
                    raise PermissionError('Codex permission unavailable')
                result = await self.outbox.deliver(turn.turn_id, self.writer, recheck=check)
            stored = result.get('status') in ('retained', 'duplicate') and check()
            return dict(result, submission_id=admission['submission_id'], stored=stored)
        except asyncio.CancelledError:
            raise
        except Exception:
            return dict(status='blocked', reason='native_storage_unavailable', stored=False, qualified=False)

    def close(self):
        self._closed = True

    def check_delivery(self, operation, payload, result, *, recheck):
        """Supervisor calls after taking its send lock, before sending a receipt."""
        try:
            admission = self._admission(payload) if operation in ('prepare', 'qualify', 'observe', 'excluded') else None
            check = self._check(recheck, None if operation == 'excluded' else admission)
            if not check():
                return False
            with self._db():
                pass
            if admission is not None and result.get('status') not in ('blocked', 'conflict', 'excluded'):
                self._row(admission)
                if self.outbox.lookup('codex', self.scope.project, _turn_id(admission), recheck=check) is None:
                    return False
                if operation in ('qualify', 'observe'):
                    self._confirmed(payload, admission, check)
            if operation == 'pending':
                for item in result.get('items', []):
                    native = self._admission(item)
                    permission = self._check(recheck, native)
                    if not permission() or self.outbox.lookup('codex', self.scope.project,
                            _turn_id(native), recheck=permission) is None:
                        return False
            return check()
        except Exception:
            return False
