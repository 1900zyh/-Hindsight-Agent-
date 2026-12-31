"""A host-owned, sequential live source check for a single gateway channel.

The trusted host binds one reader per channel to a reviewed manifest. Never
construct the resolver, manifest, paths or request context from model input.
The host must authorize the caller before both operations. Only the gateway
may consume the provisional snapshot, after a matching revision check.
"""
from __future__ import annotations

from .calendar_read import read_calendar
from .delivery import deliver
from .hindsight import SourceSpec
from .reader import _state, read_verified, stream_verified


class VerifiedHostReader:
    def __init__(self, ledger, sources, specs, *, branch='', time_zone=None):
        self._ledger, self._sources = ledger, sources
        self._scope, self._bank = ledger.scope, sources.bank
        self._engine, self._request = sources.engine, sources.request
        self._branch, self._zone = branch, time_zone
        self._specs = tuple(specs)
        self._busy = False
        self._pending = None
        if (not isinstance(branch, str) or sources.scope != self._scope or
                any(type(s) is not SourceSpec or s.scope != self._scope or s.bank_id != self._bank
                    for s in self._specs) or len({s.source for s in self._specs}) != len(self._specs)):
            raise ValueError('invalid host binding')

    def _check(self, client, project, branch):
        if ((client, project, branch) != (self._scope.client, self._scope.project, self._branch)
                or self._ledger.scope != self._scope or self._sources.scope != self._scope
                or self._sources.bank != self._bank or self._sources.engine is not self._engine
                or self._sources.request is not self._request):
            raise PermissionError('host scope changed')

    async def request(self, client, project, operation, query='', branch=''):
        """Consume each snapshot once. Overlapping requests require distinct channels."""
        if self._busy:
            raise RuntimeError('overlapping channel operations')
        self._busy = True
        pending, self._pending = self._pending, None
        try:
            self._check(client, project, branch)
            if operation == 'revision':
                if pending is None or query:
                    raise PermissionError('missing matching context')
                marker = object()
                checked, = [part async for part in stream_verified(
                    self._ledger, pending, [marker], self._sources, self._specs)]
                self._check(client, project, branch)
                if checked is not marker:
                    raise RuntimeError('evidence changed before delivery')
                return dict(revision=pending['revision'], context='')
            if pending is not None or operation != 'context' or not isinstance(query, str) or len(query) > 4000:
                raise ValueError('invalid host read')
            # Never use current source data to fill a historical gap.
            snapshot = read_calendar(self._ledger, query, branch=branch, time_zone=self._zone, budget=1800)
            if snapshot is None:
                snapshot = await read_verified(self._ledger, self._sources, self._specs, query, branch=branch)
            response = dict(revision=snapshot['revision'], context=snapshot['context'])
            if snapshot.get('method', 'context') == 'context':
                answer = deliver(snapshot['context'], query)
                response.update(answer=answer.text, method=answer.method)
            else:
                response.update(answer=snapshot['answer'], method=snapshot['method'])
            self._check(client, project, branch)
            if _state(self._ledger) != snapshot['revision']:
                raise RuntimeError('stale host read')
            self._pending = dict(revision=snapshot['revision'], live_sources=tuple(snapshot.get('live_sources', ())))
            return response
        finally:
            self._busy = False
