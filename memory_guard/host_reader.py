"""A host-owned, sequential live source check for a single gateway channel.

The trusted host binds one reader per channel to a reviewed manifest. Never
construct the resolver, manifest, paths or request context from model input.
The host must authorize the caller before both operations. Only the gateway
may consume the provisional snapshot, after a matching revision check.
"""
from __future__ import annotations

from .calendar_read import read_calendar
from .delivery import deliver
from .experience import read_experience
from .hindsight import SourceSpec
from .reader import _state, read_verified, stream_verified
from .retrieval import RecallGate
from .task_resume import read_task


class VerifiedHostReader:
    def __init__(self, ledger, sources, specs, *, branch='', time_zone=None, allow_mixed_recall=None,
                 experience_lookup=None, reviewed_diagnostics=None, task_lookup=None):
        """Optionally rank reviewed sources for queries the host clears for search.

        The predicate runs before sending any query to the engine, which may
        use an external embedding provider. Only a literal True opts in.
        Calendar and pinned reads keep their existing verification path.
        """
        self._ledger, self._sources = ledger, sources
        self._scope, self._bank = ledger.scope, sources.bank
        self._engine, self._request = sources.engine, sources.request
        self._branch, self._zone = branch, time_zone
        self._specs = tuple(specs)
        self._allow_mixed_recall = allow_mixed_recall
        self._experience_lookup = experience_lookup
        self._task_lookup = task_lookup
        self._busy = False
        self._pending = None
        if (not isinstance(branch, str) or sources.scope != self._scope or
                (allow_mixed_recall is not None and not callable(allow_mixed_recall)) or
                (experience_lookup is not None and not callable(experience_lookup)) or
                (task_lookup is not None and not callable(task_lookup)) or
                any(type(s) is not SourceSpec or s.scope != self._scope or s.bank_id != self._bank
                    for s in self._specs) or len({s.source for s in self._specs}) != len(self._specs)):
            raise ValueError('invalid host binding')
        self._recall = (RecallGate(ledger, sources, self._specs, branch=branch,
                                   reviewed_diagnostics=reviewed_diagnostics, include_tasks=task_lookup is None)
                        if allow_mixed_recall is not None or reviewed_diagnostics is not None else None)

    def _calendar_or_task(self, query):
        snapshot = read_calendar(self._ledger, query, branch=self._branch, time_zone=self._zone,
                                 budget=1800, task_lookup=self._task_lookup)
        if snapshot is None:
            snapshot = read_task(self._ledger, self._branch, self._task_lookup, query)
        return snapshot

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
                if 'task' in pending:
                    question, stamp = pending['task']
                    current = self._calendar_or_task(question)
                    if current is None or current.get('task_binding') != stamp:
                        raise RuntimeError('task environment changed before delivery')
                if 'diagnosis' in pending:
                    question, stamp = pending['diagnosis']
                    current = read_experience(self._ledger, branch, self._experience_lookup, question)
                    if current is None or current['binding'] != stamp:
                        raise RuntimeError('diagnostic environment changed before delivery')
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
            snapshot = self._calendar_or_task(query)
            if snapshot is None:
                snapshot = read_experience(self._ledger, branch, self._experience_lookup, query)
            if (snapshot is None and query.strip() and self._allow_mixed_recall is not None
                    and self._allow_mixed_recall(query) is True):
                # Leave time for the gateway to receive an explicit timeout
                # instead of letting the pending request exceed its deadline.
                snapshot = await self._recall.recall(query, mixed=True, timeout=2.5)
            if snapshot is None:
                snapshot = await read_verified(
                    self._ledger, self._sources, self._specs, query, branch=branch,
                    _reviewed_diagnostics=self._recall._diagnostics if self._recall is not None else None,
                    _include_tasks=self._task_lookup is None)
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
            if 'binding' in snapshot:
                self._pending['diagnosis'] = query, snapshot['binding']
            if 'task_binding' in snapshot:
                self._pending['task'] = query, snapshot['task_binding']
            return response
        finally:
            self._busy = False
