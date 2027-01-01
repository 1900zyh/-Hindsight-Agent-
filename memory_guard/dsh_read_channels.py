"""Local read-pair ownership for a trusted project's private DSH worker.

The pipe reader must invalidate its thread-safe permission mirror first. These
locked local records bind already registered channel/pair identities to
distinct real DshHostReads objects. No input chooses a factory or project.
"""
from __future__ import annotations

import inspect
from functools import wraps
from threading import RLock
from weakref import WeakSet

from .dsh_reads import DshHostReads
from .original_outbox import _permitted


def _channel(value):
    if type(value) is not int or not 0 < value <= 9007199254740991:
        raise ValueError('invalid DSH read channel')
    return value


def _pair(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or not value.isprintable():
        raise ValueError('invalid DSH read pair')
    return value


def _locked(method):
    @wraps(method)
    def synchronized(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return synchronized


class DshReadChannels:
    """One active pair per channel, separate readers even for one project.

    create_reads(channel) is selected by the trusted worker's startup factory.
    It must synchronously create a fresh DshHostReads for that registered
    channel. Register and discard are event-loop operations, never actions on
    model tool arguments. Pair tokens and channel numbers are never reused in
    this worker lifetime. Closing one channel leaves sibling channels intact.
    Synchronous registry and delivery checks share an RLock. Async requests
    hold it only for their short local state transitions, never across await.
    """
    def __init__(self, create_reads):
        if not callable(create_reads):
            raise TypeError('expected a trusted read factory')
        self._lock = RLock()
        self._factory = create_reads
        self._channels = {}
        self._closed_channels = set()
        self._retired = set()
        self._seen_readers = WeakSet()
        self._closed = False

    @_locked
    def open_channel(self, channel):
        channel = _channel(channel)
        if self._closed or channel in self._closed_channels:
            raise PermissionError('DSH read channel closed')
        if channel in self._channels:
            return False
        self._channels[channel] = dict(pair=None)
        return True

    @_locked
    def register_pair(self, channel, pair):
        channel, pair = _channel(channel), _pair(pair)
        key = channel, pair
        if self._closed or channel not in self._channels or key in self._retired:
            raise PermissionError('DSH read pair unavailable')
        slot = self._channels[channel]
        previous = slot['pair']
        if previous is not None:
            if previous['token'] == pair and previous['active']:
                return False
            raise RuntimeError('DSH read channel already has an active pair')
        reads = self._factory(channel)
        if inspect.isawaitable(reads):
            if inspect.iscoroutine(reads):
                reads.close()
            raise TypeError('expected a synchronous DSH read factory')
        if type(reads) is not DshHostReads or reads._closed or reads in self._seen_readers:
            raise ValueError('expected a fresh real DSH reader for this pair')
        # A trusted factory can itself close/discard a channel synchronously.
        # Recheck after it returns before publishing a reader registration.
        if (self._closed or self._channels.get(channel) is not slot or slot['pair'] is not None
                or key in self._retired):
            reads.close()
            raise PermissionError('DSH read pair registration changed')
        self._seen_readers.add(reads)
        slot['pair'] = dict(token=pair, reads=reads, active=True, busy=False, phase='new')
        return True

    @_locked
    def allowed(self, channel, pair):
        channel, pair = _channel(channel), _pair(pair)
        slot = self._channels.get(channel)
        row = slot['pair'] if slot else None
        return bool(not self._closed and (channel, pair) not in self._retired and row
                    and row['active'] and row['token'] == pair)

    @_locked
    def _row(self, channel, pair):
        if not self.allowed(channel, pair):
            raise PermissionError('DSH read pair unavailable')
        return self._channels[channel]['pair']

    @_locked
    def discard_pair(self, channel, pair):
        """Retire even a not-yet-registered pair without affecting newer work."""
        channel, pair = _channel(channel), _pair(pair)
        self._retired.add((channel, pair))
        slot = self._channels.get(channel)
        row = slot['pair'] if slot else None
        if row is None or row['token'] != pair:
            return False
        row['active'] = False
        row['reads'].close()
        slot['pair'] = None
        return True

    async def request(self, channel, pair, scope, operation, query='', *, recheck):
        with self._lock:
            row = self._row(channel, pair)
            if row['busy']:
                raise RuntimeError('overlapping DSH read pair operations')
            if (operation == 'context' and row['phase'] != 'new' or
                    operation == 'revision' and row['phase'] != 'context' or
                    operation not in ('context', 'revision')):
                raise PermissionError('DSH read pair operation out of order')
            row['busy'] = True
        allowed = True

        def current():
            nonlocal allowed
            with self._lock:
                allowed = allowed and self.allowed(channel, pair) and _permitted(recheck)
                # Recheck the exact row after a synchronous host callback.
                allowed = allowed and self.allowed(channel, pair) and self._channels[channel]['pair'] is row
                return allowed

        try:
            if not current():
                raise PermissionError('DSH read pair authorization unavailable')
            result = await row['reads'].request(scope, operation, query, recheck=current)
            with self._lock:
                if not current():
                    raise PermissionError('DSH read pair authorization unavailable')
                row['phase'] = 'context' if operation == 'context' else 'revision'
            return result
        except BaseException:
            self.discard_pair(channel, pair)
            raise
        finally:
            with self._lock:
                row['busy'] = False

    @_locked
    def check_delivery(self, channel, pair, scope, result, *, recheck):
        row = self._row(channel, pair)
        allowed = True

        def current():
            nonlocal allowed
            allowed = allowed and self.allowed(channel, pair) and _permitted(recheck)
            allowed = allowed and self.allowed(channel, pair) and self._channels[channel]['pair'] is row
            return allowed

        try:
            if not current():
                raise PermissionError('DSH read pair authorization unavailable')
            checked = row['reads'].check_delivery(scope, result, recheck=current)
            if checked is not True or not current():
                raise PermissionError('DSH read pair changed during delivery review')
            return True
        except BaseException:
            # An old response cannot retire a newer result within this pair.
            if result is row['reads']._last_result or row['reads']._last_result is None:
                self.discard_pair(channel, pair)
            raise

    @_locked
    def discard_delivery(self, channel, pair, result):
        if not self.allowed(channel, pair):
            return False
        row = self._channels[channel]['pair']
        if result is None or result is not row['reads']._last_result:
            return False
        self.discard_pair(channel, pair)
        return True

    @_locked
    def close_channel(self, channel):
        channel = _channel(channel)
        self._closed_channels.add(channel)
        slot = self._channels.get(channel)
        if slot is None:
            return False
        if slot['pair'] is not None:
            self.discard_pair(channel, slot['pair']['token'])
        del self._channels[channel]
        return True

    @_locked
    def close(self):
        self._closed = True
        for channel in tuple(self._channels):
            self.close_channel(channel)
