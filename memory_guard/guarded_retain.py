"""Prevent new plaintext LLM traces for one host-bound original-turn writer.

The host attests to the project/bank mapping and original provenance, owns the
privacy DB and serializes writers for the same turn. Use a dedicated 1.4.1
process with a fixed configuration and no additional span sinks. This gate
cannot retract in-flight calls, clean old traces, audit other workers, or make
external inference private. A 'review' receipt requires reconciliation before
retry. No CLI, model tool or installation switches are provided.
"""
from __future__ import annotations

from os.path import samestat
from inspect import iscoroutine

from .hindsight import HindsightSources
from .ledger import Ledger, identifier
from .privacy import PrivacyStore
from .turns import HostTurn, turn_key


def _mode(config, recorder, registered):
    # In 1.4.1 get_span_recorder() broadcasts to every engine in the process.
    # Checking only the current configuration would miss an older full recorder.
    if not isinstance(registered, list) or len(registered) != 1 or registered[0] is not recorder:
        return None
    enabled = getattr(config, 'llm_trace_enabled', None)
    if type(enabled) is not bool or getattr(recorder, '_enabled', None) is not enabled:
        return None
    detail = getattr(config, 'llm_trace_detail', None)
    if detail not in ('full', 'metadata') or getattr(recorder, '_metadata_only', None) is not (detail == 'metadata'):
        return None
    if not enabled:
        return 'disabled'
    return 'metadata' if detail == 'metadata' else None


def trace_mode(engine):
    """Return the active safe mode, or None for unsafe/unknown state. No changes."""
    try:
        from hindsight_api import __version__
        from hindsight_api.config import get_config
        from hindsight_api.engine.llm_trace import LLMTraceRecorder, current_trace_context, traced_call_metadata
        from hindsight_api.extensions.llm_request import installed_llm_request_extension
        from hindsight_api.tracing import get_span_recorder
        if (__version__ != '1.4.1' or engine._initialized is not True or
                type(engine._llm_recorder) is not LLMTraceRecorder or
                installed_llm_request_extension() is not None or engine._model_call_recorder is not None):
            return None
        mode = _mode(get_config(), engine._llm_recorder, get_span_recorder()._recorders)
        # Metadata-only tracing still persists arbitrary operation and call
        # metadata in 1.4.1. Require a fresh top-level invocation, including
        # after each await. Never silently clear the caller's attribution.
        if mode == 'metadata' and (current_trace_context() is not None or traced_call_metadata(None)):
            return None
        return mode
    except Exception:
        return None


class GuardedRetain:
    """Submit one original user turn through an existing authorized engine.

    The caller supplies a separately verified bank ID, never a tool argument.
    Pre-existing document IDs are checked for a matching retry, never replaced.
    A successful receipt proves only a matching original document on readback.
    Use HindsightSources.resolve separately to qualify a fact for the ledger.
    """
    def __init__(self, ledger: Ledger, sources: HindsightSources, *, bank_id: str):
        if sources.scope != ledger.scope or sources.bank != identifier(bank_id):
            raise ValueError('project or bank mismatch')
        self.scope, self.bank = ledger.scope, bank_id
        self.path = ledger.directory.parent / 'privacy.sqlite3'
        self.engine, self.request = sources.engine, sources.request

    async def retain(self, turn: HostTurn, *, recheck=None):
        """Optionally recheck a live host grant/cancellation state at each await.

        The trusted host supplies a synchronous no-argument callable. Only
        literal True permits progress. None preserves caller-attested use.
        A host change after a submission was attempted requires review because
        the engine may already have committed. This cannot roll back a write.
        """
        return await self._run(turn, recheck=recheck, submit=True)

    async def reconcile(self, turn: HostTurn, *, recheck=None):
        """Read back a possible prior submission without submitting anything.

        An absent document is only a current observation. It does not prove a
        previous remote request has finished or cannot commit later. The host
        must settle that request before explicitly permitting a retry.
        """
        return await self._run(turn, recheck=recheck, submit=False)

    async def _run(self, turn: HostTurn, *, recheck, submit):
        if recheck is not None and not callable(recheck):
            raise TypeError('Expected a trusted synchronous host recheck')
        host_changed = False

        def host_allowed():
            nonlocal host_changed
            if host_changed:
                return False
            if recheck is None:
                return True
            try:
                verdict = recheck()
                if iscoroutine(verdict):
                    verdict.close()
                permitted = verdict is True
            except Exception:
                permitted = False
            host_changed = not permitted
            return permitted

        if (not isinstance(turn, HostTurn) or turn.project != self.scope.project or
                turn.source_client != self.scope.client or turn.session_client != self.scope.client):
            return dict(status='blocked', reason='source_mismatch')
        if not host_allowed():
            return dict(status='blocked', reason='host_changed')
        key = turn_key(turn.project, turn.turn_id)
        parents = tuple(turn_key(turn.project, s) for s in turn.sources)
        if not self.path.is_file() or self.path.resolve() != self.path:
            return dict(status='blocked', reason='missing_policy')
        identity = self.path.stat()
        # Check the existing authority before opening a writer. An empty
        # replacement must not silently become a fresh, permissive store.
        with PrivacyStore(self.path, self.scope.client, readonly=True) as policy:
            if not policy.allowed(key):
                return dict(status='excluded')
        # Persist a no-record turn and its lineage even if tracing is unsafe.
        with PrivacyStore(self.path, self.scope.client) as policy:
            clean = policy.guard(key, turn.text, sources=parents, sensitive=turn.sensitive,
                                 record=turn.record and not turn.withdrawn, subagent=turn.subagent,
                                 source_client=turn.source_client, session_client=turn.session_client)
            if clean is None:
                return dict(status='excluded')
            if (turn.role != 'user' or turn.origin != 'user_turn' or turn.quoted or turn.chunked
                    or not clean.strip()):
                return dict(status='blocked', reason='unverified_original')
            document_id = 'turn-' + policy.turn_ref(key)
            metadata = dict(client=self.scope.client, project=turn.project, revision=identifier(turn.version))
            if policy.guard(key, metadata, sources=parents, sensitive=turn.sensitive) != metadata:
                return dict(status='blocked', reason='unsafe_metadata')
        mode = trace_mode(self.engine)
        if not mode:
            return dict(status='blocked', reason='trace_policy')

        def allowed():
            # Reopen after awaiting the host to see live parent exclusions.
            if not host_allowed():
                return False
            if (not self.path.is_file() or self.path.resolve() != self.path or
                    not identity.st_ino or not samestat(identity, self.path.stat()) or trace_mode(self.engine) != mode):
                return False
            with PrivacyStore(self.path, self.scope.client, readonly=True) as policy:
                return policy.allowed(key, sources=parents)

        def matches(doc):
            return (isinstance(doc, dict) and doc.get('bank_id') == self.bank and doc.get('id') == document_id
                    and doc.get('original_text') == clean and doc.get('document_metadata') == metadata)

        args = dict(request_context=self.request)
        receipt = dict(document_id=document_id, trace_mode=mode)
        attempted = False
        try:
            if not allowed():
                return dict(status='blocked', reason='host_changed' if host_changed else 'policy_changed')
            previous = await self.engine.get_document(document_id, self.bank, **args)
            if not allowed():
                return dict(status='blocked', reason='host_changed' if host_changed else 'policy_changed')
            if previous is not None:
                return dict(status='duplicate' if matches(previous) else 'conflict', **receipt)
            if not submit:
                return dict(status='absent', **receipt)
            attempted = True
            doc = dict(content=clean, document_id=document_id, metadata=metadata)
            await self.engine.retain_batch_async(self.bank, [doc], **args)
            if allowed():
                stored = await self.engine.get_document(document_id, self.bank, **args)
                if allowed() and matches(stored):
                    return dict(status='retained', **receipt)
        except Exception:
            # Never include an engine message or a received document in a diagnostic.
            host_allowed()
            if not attempted:
                return dict(status='blocked', reason='host_changed' if host_changed else 'lookup_unavailable')
        return dict(status='review', **receipt, **({'reason': 'host_changed'} if host_changed else {}))
