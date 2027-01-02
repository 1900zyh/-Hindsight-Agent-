"""Storage composition for one trusted, explicitly bound DSH host.

Only the host can attest the primary owner and independently read complete
durable SDK logs. No authorization is accepted from a payload or persisted.
An original storage receipt does not qualify a project fact.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, fields
from inspect import isawaitable, iscoroutine
import json

from .guarded_retain import GuardedRetain
from .ledger import Claim, Ledger, encode, fingerprint, identifier, instant
from .original_outbox import OriginalOutbox, _permitted
from .prepared_originals import PreparedObservation, PreparedOriginals, _admission
from .privacy import PrivacyStore
from .turns import HostTurn, turn_key


_DESCRIPTOR = {'sequence', 'turn_id', 'source_version', 'admission', 'message_digest'}
_OBSERVATION = _DESCRIPTOR | {'state', 'text', 'durable', 'session_id', 'publicRead',
                             'observed_sequence', 'eventCount', 'inheritedEventCount'}
_SOURCE = {field.name for field in fields(HostTurn)}
_UNREVIEWED = object()


@dataclass(frozen=True)
class UserRevision:
    """The trusted host's reviewed meaning of one consumed user turn.

    The host confirms object, scope and fact/change/correction intent. This
    object grants no permission and cannot select event or source identities.
    """
    claim: Claim
    value: str
    action: str
    expected: int
    effective: float | str | None = None
    reason: str | None = None

    def __post_init__(self):
        if (type(self.claim) is not Claim or self.action not in ('fact', 'change', 'correct') or
                type(self.expected) is not int or self.expected < 0 or
                not isinstance(self.value, str) or not self.value.strip() or len(self.value) > 4096 or
                self.reason is not None and not isinstance(self.reason, str)):
            raise ValueError('invalid reviewed user revision')
        if self.effective is not None:
            instant(self.effective)


class DshHostStorage:
    """Compose existing privacy, preparation and engine handoff components.

    ledger, sources, bank_id and scope_identity are independently verified host
    bindings. is_authorized(admission) must synchronously consult current owner
    permission. Each dispatch additionally requires a live synchronous recheck
    of the parent process binding, shutdown and cancellation state.

    Optional review_correction(turn, admission) is a trusted synchronous review
    of the confirmed sanitized original. Return one UserRevision, or None only
    when the review establishes that no local revision is needed. Unresolved
    meaning or scope must raise so the lifecycle cannot confirm qualification.

    Alternatively review_correction_async(turn, admission, recheck=...) may
    asynchronously review that same confirmed original. Only this optional
    path is serialized separately. Prepare, privacy and ordinary observation
    keep their existing behavior. A callable check_current on the async owner
    is pinned and rechecked before the final synchronous local commit.
    """

    def __init__(self, ledger, sources, *, bank_id, scope_identity, is_authorized,
                 review_correction=None, review_correction_async=None):
        if not isinstance(ledger, Ledger) or ledger.scope.client != 'dsh':
            raise ValueError('expected a DSH project ledger')
        if not callable(is_authorized):
            raise ValueError('expected a live admission authorization lookup')
        if review_correction is not None and not callable(review_correction):
            raise ValueError('expected trusted synchronous correction review')
        if (review_correction_async is not None and not callable(review_correction_async) or
                review_correction_async is not None and review_correction is not None):
            raise ValueError('expected one explicit correction reviewer')
        self._review_correction = review_correction
        self._review_correction_async = review_correction_async
        self._review_sources = sources
        self.scope = ledger.scope
        self.bank = identifier(bank_id)
        self.scope_identity = identifier(scope_identity)
        self.ledger = ledger
        self.policy = ledger.directory.parent / 'privacy.sqlite3'
        self._authorize = is_authorized
        self._closed = False
        self._serial = asyncio.Lock()
        self._review_serial = asyncio.Lock()
        # GuardedRetain checks the independently supplied engine scope/bank.
        self.writer = GuardedRetain(ledger, sources, bank_id=self.bank)
        with PrivacyStore(self.policy, 'dsh'):
            pass
        self.prepared = PreparedOriginals(ledger, bank_id=self.bank)
        self.outbox = OriginalOutbox(ledger, bank_id=self.bank)

    def _admission(self, value):
        admission = _admission(value)
        if admission['scope_identity'] != self.scope_identity:
            raise ValueError('admission scope mismatch')
        return admission

    def _turn(self, value, admission, *, excluded=False):
        if not isinstance(value, dict) or not set(value) <= _SOURCE:
            raise ValueError('invalid host source')
        value = dict(value)
        for name in ('sources', 'sensitive'):
            if name in value:
                if not isinstance(value[name], (list, tuple)):
                    raise ValueError('invalid host source')
                value[name] = tuple(value[name])
        turn = HostTurn(**value)
        if (turn.source_client != 'dsh' or turn.session_client != 'dsh' or
                turn.project != self.scope.project or turn.role != 'user' or
                turn.origin != 'user_turn' or (not excluded and (turn.quoted or turn.chunked)) or
                not isinstance(turn.text, str) or not turn.text.strip() or
                turn.turn_id != json.dumps([admission['session_id'], admission['message_id']],
                                          ensure_ascii=False, separators=(',', ':'))):
            raise ValueError('unverified host source')
        return turn

    def _check(self, recheck, admission=None):
        allowed = True

        def check():
            nonlocal allowed
            allowed = allowed and not self._closed and _permitted(recheck)
            if allowed and admission is not None:
                allowed = _permitted(lambda: self._authorize(dict(admission)))
            return allowed

        return check

    def check_delivery(self, op, payload, *, recheck):
        """Recheck current permission at the parent transport output boundary."""
        admission = self._admission(payload['admission']) if op in ('prepare', 'observe', 'qualify') else None
        return self._check(recheck, admission)()

    async def dispatch(self, op, payload, *, recheck):
        """Handle a trusted host RPC with a fresh, latched permission lookup.

        observe accepts the exact saved descriptor and the host's independent
        public-log fold. Only durable own-session consumed messages can release
        originals. An unknown prior engine result is reconciled without retry.
        """
        check = self._check(recheck)
        if not check():
            return dict(status='blocked', reason='host_changed', stored=False)
        if not isinstance(payload, dict):
            return dict(status='blocked', reason='invalid_payload', stored=False)
        if op == 'shutdown':
            if payload:
                return dict(status='blocked', reason='invalid_payload', stored=False)
            self._closed = True
            return dict(status='shutdown')
        try:
            # Snapshot caller-owned objects before the first await.
            payload = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
            if op != 'observe':
                # Preparation, exclusion, discovery and qualification contain
                # only synchronous local work. New inputs and privacy controls
                # must not wait behind a remote retain. Ledger qualification
                # still uses expected revision and stable event IDs.
                return await self._dispatch(op, payload, check)
            async with self._serial:
                if not check():
                    return dict(status='blocked', reason='host_changed', stored=False)
                return await self._dispatch(op, payload, check)
        except asyncio.CancelledError:
            raise
        except Exception:
            return dict(status='blocked', reason='storage_unavailable', stored=False)

    async def _dispatch(self, op, payload, outer_check):
        if op in ('pending', 'status'):
            if payload:
                return dict(status='blocked', reason='invalid_payload', stored=False)
            if op == 'pending':
                items = self.prepared.pending(recheck=outer_check)
                return dict(status='ok', items=items) if outer_check() else dict(
                    status='blocked', reason='host_changed', items=[])
            counts = self.outbox.status()
            return dict(status='ok', counts=counts) if outer_check() else dict(
                status='blocked', reason='host_changed')
        if op in ('prepare', 'excluded'):
            required = {'source', 'admission'} | ({'message_digest'} if op == 'prepare' else set())
            if set(payload) != required:
                return dict(status='blocked', reason='invalid_payload', stored=False)
            admission = self._admission(payload['admission'])
            turn = self._turn(payload['source'], admission, excluded=op == 'excluded')
            # Exclusion only tightens policy. A withdrawn recording grant must
            # not prevent the still-bound primary owner from persisting it.
            check = self._check(outer_check, admission if op == 'prepare' else None)
            if not check():
                return dict(status='blocked', reason='host_changed', stored=False)
            if op == 'prepare':
                return self.prepared.prepare(turn, admission, message_digest=payload['message_digest'],
                                             recheck=check)
            # Explicit no-record control is persisted before returning to SDK.
            with PrivacyStore(self.policy, 'dsh') as policy:
                policy.guard(turn_key(turn.project, turn.turn_id), turn.text, record=False,
                    sources=tuple(turn_key(turn.project, parent) for parent in turn.sources),
                    sensitive=turn.sensitive, subagent=turn.subagent,
                    source_client='dsh', session_client='dsh')
            self.prepared.pending(recheck=check)
            self.outbox.pending(recheck=check)
            return dict(status='excluded', excluded=True, stored=False) if check() else dict(
                status='blocked', reason='host_changed', stored=False)
        if op not in ('observe', 'qualify'):
            return dict(status='blocked', reason='consumption_unverified' if op == 'store' else
                        'unknown_operation', stored=False)
        if set(payload) != _OBSERVATION:
            return dict(status='blocked', reason='invalid_observation', stored=False)
        admission = self._admission(payload['admission'])
        check = self._check(outer_check, admission)
        if not check():
            return dict(status='blocked', reason='host_changed', stored=False)
        descriptor = {name: payload[name] for name in _DESCRIPTOR}
        if (type(descriptor['sequence']) is not int or descriptor['sequence'] <= 0 or
                not any(item == descriptor for item in self.prepared.pending(recheck=check))):
            return dict(status='blocked', reason='preparation_mismatch', stored=False)
        sequence, count, inherited = (payload[name] for name in
                                      ('observed_sequence', 'eventCount', 'inheritedEventCount'))
        if (payload['state'] != 'consumed' or payload['durable'] is not True or
                payload['publicRead'] is not True or payload['session_id'] != admission['session_id'] or
                any(type(value) is not int for value in (sequence, count, inherited)) or
                not 0 <= inherited <= sequence < count or not isinstance(payload['text'], str)):
            return dict(status='blocked', reason='consumption_unverified', stored=False)
        observation = PreparedObservation('dsh', self.scope.project, self.bank, admission,
            payload['source_version'], payload['message_digest'], 'consumed', payload['text'], True)
        turn = self.prepared.confirm(payload['turn_id'], observation, recheck=check)
        if turn is None or not check():
            return dict(status='blocked', reason='original_unverified', stored=False)
        if op == 'qualify':
            if self._review_correction_async is not None:
                async with self._review_serial:
                    return await self._qualify_async(turn, admission, check, lambda: self.prepared.confirm(
                        payload['turn_id'], observation, recheck=check) == turn)
            return self._qualify(turn, admission, check, lambda: self.prepared.confirm(
                payload['turn_id'], observation, recheck=check) == turn)
        receipt = self.outbox.enqueue(turn, recheck=check)
        if receipt.get('status') not in ('pending', 'duplicate'):
            return dict(receipt, stored=False)
        receipt = await self.outbox.deliver(turn.turn_id, self.writer, recheck=check)
        stored = receipt.get('status') in ('retained', 'duplicate') and check()
        if not stored and receipt.get('status') in ('retained', 'duplicate'):
            return dict(status='review', reason='host_changed', stored=False)
        return dict(receipt, stored=stored)

    async def _qualify_async(self, turn, admission, check, revalidate):
        reviewer = self._review_correction_async
        pinned = fingerprint(asdict(turn))
        def authority():
            sources=self._review_sources
            return (id(self.ledger),id(sources),id(self.prepared),id(self.outbox),id(self.writer),id(self._authorize),id(self._review_serial),
                fingerprint(asdict(self.scope)),self.bank,self.scope_identity,self.policy,
                fingerprint(asdict(self.ledger.scope)),self.ledger.path.resolve(),
                fingerprint(asdict(sources.scope)),sources.bank,id(sources.engine),id(sources.request),
                getattr(reviewer,'check_current',None),
                self.prepared.confirm,self.outbox._allowed)
        binding=authority()
        allowed = True
        def current():
            nonlocal allowed
            allowed = (allowed and authority()==binding and self._review_correction_async is reviewer and check() and
                fingerprint(asdict(turn)) == pinned and turn.record and not turn.withdrawn and
                self.outbox._allowed(turn, check) and revalidate())
            live_review=getattr(reviewer,'check_current',None)
            if allowed and live_review is not None:
                allowed=_permitted(live_review)
            allowed = (allowed and authority()==binding and self._review_correction_async is reviewer and
                fingerprint(asdict(turn))==pinned)
            return allowed
        if not current():
            raise PermissionError('current original review unavailable')
        result = reviewer(turn, dict(admission), recheck=current)
        if not isawaitable(result):
            raise TypeError('expected asynchronous correction review')
        reviewed = await result
        if not current():
            raise PermissionError('original changed during asynchronous review')
        return self._qualify(turn, admission, current, revalidate, reviewed=reviewed)

    def _qualify(self, turn, admission, check, revalidate, *, reviewed=_UNREVIEWED):
        """Commit reviewed local meaning without calling the engine.

        The lifecycle awaits this local stage before allowing the next read.
        Ordinary original storage does not invoke correction review implicitly.
        Repeating the exact turn and review preserves the same ledger event.
        """
        base = dict(turn_id=turn.turn_id, source_version=turn.version, stored=False)
        if reviewed is _UNREVIEWED and self._review_correction is None:
            return dict(base, status='not_configured', qualified=True, changed=False)
        if not check():
            return dict(base, status='blocked', qualified=False, reason='host_changed')
        if reviewed is _UNREVIEWED:
            reviewed = self._review_correction(turn, dict(admission))
        if isawaitable(reviewed):
            if iscoroutine(reviewed):
                reviewed.close()
            raise TypeError('expected synchronous correction review')
        if not check():
            return dict(base, status='blocked', qualified=False, reason='host_changed')
        if not revalidate():
            return dict(base, status='blocked', qualified=False, reason='original_unverified')
        if reviewed is None:
            return dict(base, status='no_change', qualified=True, changed=False)
        if type(reviewed) is not UserRevision:
            raise TypeError('expected a reviewed user revision')
        data = asdict(reviewed)
        key = turn_key(turn.project, turn.turn_id)
        parents = tuple(turn_key(turn.project, parent) for parent in turn.sources)
        with PrivacyStore(self.policy, 'dsh') as policy:
            guarded = policy.guard(key, data, record=turn.record and not turn.withdrawn,
                sources=parents, sensitive=turn.sensitive, subagent=turn.subagent,
                source_client=turn.source_client, session_client=turn.session_client)
            if guarded is None or encode(guarded) != encode(data) or not check():
                return dict(base, status='blocked', qualified=False, reason='review_unavailable')
            turn_ref = policy.turn_ref(key)
        # The final permission lookup and local commit have no await between
        # them. Ledger independently checks privacy and REQUIRED evidence types.
        if not check():
            return dict(base, status='blocked', qualified=False, reason='host_changed')
        event = 'dsh-user-' + fingerprint([self.scope.client, self.scope.project, turn_ref, turn.version])
        revision = self.ledger.record(reviewed.claim, event_id=event, source='user-turn-' + turn_ref,
            kind='user', value=reviewed.value, action=reviewed.action, expected=reviewed.expected,
            effective=reviewed.effective, reason=reviewed.reason, source_scope=self.scope,
            turn_ref=turn_ref, fragment=fingerprint(turn.text))
        if not check():
            # A committed local transaction is not a rollback. Preserve its
            # event identity for later fresh-authorized reconciliation.
            return dict(base, status='review', qualified=False, reason='host_changed')
        return dict(base, status='qualified', qualified=True, changed=True,
                    revision=revision, event_id=event)
