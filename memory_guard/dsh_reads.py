"""One fixed DSH read scope with an independently authorized snapshot pair.

The trusted startup factory supplies each real reader. Client messages cannot
select its ledger, engine, manifests, branch, time zone or authorization.
"""
from __future__ import annotations

import inspect
from pathlib import Path
from os.path import samestat

from .host_reader import VerifiedHostReader
from .ledger import Ledger
from .original_outbox import _permitted
from .reader import _state


class DshHostReads:
    """Keep context and revision on the same real VerifiedHostReader.

    home is the explicitly reviewed gateway configuration home. It need not be
    the ledger directory. reader_factory is synchronous and receives no client
    payload. A new context calls it afresh, allowing a trusted startup registry
    to supply its current reviewed SourceSpec inventory between pairs.
    """

    def __init__(self, ledger, sources, *, reader_factory, home, branch='', zone='',
                 is_authorized, prepare_context=None, prepare_query_context=None):
        if (not isinstance(ledger, Ledger) or ledger.scope.client != 'dsh' or
                sources.scope != ledger.scope or not callable(reader_factory) or
                not callable(is_authorized) or (prepare_context is not None and not callable(prepare_context)) or
                (prepare_query_context is not None and not callable(prepare_query_context)) or
                (prepare_context is not None and prepare_query_context is not None) or not isinstance(branch, str) or
                not isinstance(zone, str)):
            raise ValueError('expected a trusted DSH reader binding')
        path = Path(home)
        if not path.is_absolute() or not path.resolve(strict=True).is_dir():
            raise ValueError('expected an absolute gateway home')
        self.ledger, self.sources = ledger, sources
        self.scope, self.bank = ledger.scope, sources.bank
        self.engine, self.request_context = sources.engine, sources.request
        self.home = path.resolve(strict=True)
        self._home_identity = self.home.stat()
        self._ledger_directory = ledger.directory.resolve(strict=True)
        self._ledger_path = ledger.path.resolve(strict=True)
        self._ledger_directory_identity = self._ledger_directory.stat()
        self._ledger_file_identity = self._ledger_path.stat()
        self.branch, self.zone = branch, zone
        self._factory, self._authorize = reader_factory, is_authorized
        self._prepare_context = prepare_context
        self._prepare_query_context = prepare_query_context
        self._reader = None
        self._last_result = None
        self._busy = self._closed = False

    def _binding(self, scope):
        if (not isinstance(scope, dict) or set(scope) !=
                {'client', 'project', 'home', 'branch', 'zone'} or
                scope.get('client') != 'dsh' or scope.get('project') != self.scope.project or
                scope.get('branch') != self.branch or scope.get('zone') != self.zone or
                not isinstance(scope.get('home'), str) or not Path(scope['home']).is_absolute() or
                Path(scope['home']).resolve(strict=True) != self.home or
                not samestat(self.home.stat(), self._home_identity) or
                self.ledger.directory.resolve(strict=True) != self._ledger_directory or
                self.ledger.path.resolve(strict=True) != self._ledger_path or
                not samestat(self._ledger_directory.stat(), self._ledger_directory_identity) or
                not samestat(self._ledger_path.stat(), self._ledger_file_identity) or
                self.ledger.scope != self.scope or self.sources.scope != self.scope or
                self.sources.bank != self.bank or self.sources.engine is not self.engine or
                self.sources.request is not self.request_context):
            raise PermissionError('DSH read scope unavailable')

    def _reader_binding(self, reader):
        # Read existing immutable construction bindings without changing the
        # reader's internal pending snapshot. No client supplies this object.
        if (type(reader) is not VerifiedHostReader or
                reader._ledger is not self.ledger or reader._sources is not self.sources or
                reader._scope != self.scope or reader._bank != self.bank or
                reader._engine is not self.engine or reader._request is not self.request_context or
                reader._branch != self.branch or (reader._zone or '') != self.zone):
            raise PermissionError('DSH reader factory binding unavailable')

    async def request(self, scope, operation, query='', *, recheck):
        """No queuing, fallback, reader replacement or saved permission.

        A concurrent caller cannot cancel the active caller. Cancellation,
        failure or lost authorization discards this component's reference to
        the affected pair. The reader's private pending state is never edited.
        """
        if self._busy:
            raise RuntimeError('overlapping DSH read operations')
        if operation == 'context' and self._reader is not None:
            raise RuntimeError('unfinished DSH read pair')
        self._busy = True
        allowed = True

        def current():
            nonlocal allowed
            allowed = allowed and not self._closed and _permitted(recheck)
            if allowed:
                allowed = _permitted(self._authorize)
            if not allowed:
                raise PermissionError('DSH read authorization unavailable')
            self._binding(scope)

        try:
            current()
            if operation == 'context':
                if not isinstance(query, str) or len(query) > 4000:
                    raise ValueError('invalid DSH memory question')
                if self._prepare_context is not None or self._prepare_query_context is not None:
                    def recheck_preparation():
                        current()
                        return True
                    preparation = (self._prepare_query_context(query,recheck=recheck_preparation)
                                   if self._prepare_query_context is not None else
                                   self._prepare_context(recheck=recheck_preparation))
                    if not inspect.isawaitable(preparation):
                        raise TypeError('expected an asynchronous context preparation')
                    if await preparation is not None:
                        raise ValueError('context preparation must complete without a result')
                    current()
                reader = self._factory()
                if inspect.isawaitable(reader):
                    if inspect.iscoroutine(reader):
                        reader.close()
                    raise TypeError('expected a synchronous reader factory')
                self._reader_binding(reader)
            elif operation == 'revision' and query == '':
                reader, self._reader = self._reader, None
                if reader is None:
                    raise PermissionError('matching DSH context unavailable')
                self._reader_binding(reader)
            else:
                raise ValueError('invalid DSH read operation')
            result = await reader.request('dsh', self.scope.project, operation, query, self.branch)
            current()
            self._reader_binding(reader)
            if operation == 'context':
                self._reader = reader
            self._last_result = result
            return result
        except BaseException:
            self._reader = None
            self._last_result = None
            raise
        finally:
            self._busy = False

    def check_delivery(self, scope, result, *, recheck):
        """Synchronous final check after the transport acquires its send lock."""
        if result is not self._last_result:
            raise PermissionError('DSH read response superseded')
        try:
            if self._closed or not _permitted(recheck) or not _permitted(self._authorize):
                raise PermissionError('DSH read authorization unavailable')
            self._binding(scope)
            if self._reader is not None:
                self._reader_binding(self._reader)
            if (not isinstance(result, dict) or type(result.get('revision')) is not int or
                    result['revision'] != _state(self.ledger)):
                raise PermissionError('DSH read changed before delivery')
            return True
        except BaseException:
            # Only this response owns this pair. A late older response cannot
            # discard a newer caller's in-progress context or revision.
            self._reader = None
            self._last_result = None
            raise

    def discard_delivery(self, result):
        """Discard only the pair owned by a cancelled or unsent response."""
        if result is not None and result is self._last_result:
            self._reader = None
            self._last_result = None

    def close(self):
        """Revoke this channel without claiming an operation was rolled back."""
        self._closed = True
        self._reader = None
        self._last_result = None
