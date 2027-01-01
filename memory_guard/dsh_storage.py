"""Storage composition for one trusted, explicitly bound DSH host.

Only the host can attest the primary owner and independently read complete
durable SDK logs. No authorization is accepted from a payload or persisted.
An original storage receipt does not qualify a project fact.
"""
from __future__ import annotations

import asyncio
from dataclasses import fields
import json

from .guarded_retain import GuardedRetain
from .ledger import Ledger, identifier
from .original_outbox import OriginalOutbox, _permitted
from .prepared_originals import PreparedObservation, PreparedOriginals, _admission
from .privacy import PrivacyStore
from .turns import HostTurn, turn_key


_DESCRIPTOR = {'sequence', 'turn_id', 'source_version', 'admission', 'message_digest'}
_OBSERVATION = _DESCRIPTOR | {'state', 'text', 'durable', 'session_id', 'publicRead',
                             'observed_sequence', 'eventCount', 'inheritedEventCount'}
_SOURCE = {field.name for field in fields(HostTurn)}


class DshHostStorage:
    """Compose existing privacy, preparation and engine handoff components.

    ledger, sources, bank_id and scope_identity are independently verified host
    bindings. is_authorized(admission) must synchronously consult current owner
    permission. Each dispatch additionally requires a live synchronous recheck
    of the parent process binding, shutdown and cancellation state.
    """

    def __init__(self, ledger, sources, *, bank_id, scope_identity, is_authorized):
        if not isinstance(ledger, Ledger) or ledger.scope.client != 'dsh':
            raise ValueError('expected a DSH project ledger')
        if not callable(is_authorized):
            raise ValueError('expected a live admission authorization lookup')
        self.scope = ledger.scope
        self.bank = identifier(bank_id)
        self.scope_identity = identifier(scope_identity)
        self.ledger = ledger
        self.policy = ledger.directory.parent / 'privacy.sqlite3'
        self._authorize = is_authorized
        self._closed = False
        self._serial = asyncio.Lock()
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
        if op != 'observe':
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
        receipt = self.outbox.enqueue(turn, recheck=check)
        if receipt.get('status') not in ('pending', 'duplicate'):
            return dict(receipt, stored=False)
        receipt = await self.outbox.deliver(turn.turn_id, self.writer, recheck=check)
        stored = receipt.get('status') in ('retained', 'duplicate') and check()
        if not stored and receipt.get('status') in ('retained', 'duplicate'):
            return dict(status='review', reason='host_changed', stored=False)
        return dict(receipt, stored=stored)
