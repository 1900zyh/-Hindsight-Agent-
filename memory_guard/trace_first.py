"""Clear attributed legacy trace text before deleting a document offline.

For a stopped, dedicated PostgreSQL copy of Hindsight 1.4.1 only. The trusted
host selects the original, every trace ID and the provenance of null-bank rows.
It approves the complete plan and stores the document receipt before dispatch.
This is not atomic across stores. Withhold the copy until an independent scan
and the separate local erasure and recovery checks have all succeeded.
"""
from dataclasses import asdict, dataclass, replace

from .guarded_delete import (DeletePlan, _binding, _check, _document_last, _drain_traces, _inventory,
                             _last_complete, _progress, _reconcile, _trace_idle, apply_delete)
from .ledger import fingerprint
from .trace_cleanup import (TraceReview, _apply_rows, _cascade_rows, _identity, _ids,
                            _last_review, _unaccounted, review_traces)
from .turns import turn_key


@dataclass(frozen=True)
class TraceFirstPlan:
    document: DeletePlan
    traces: TraceReview
    cascade: tuple[tuple[str, str], ...]


async def _engine_identity(sources, spec):
    from hindsight_api.engine.db_utils import acquire_with_retry
    async with acquire_with_retry(await sources.engine._get_backend()) as connection:
        return await _identity(connection, spec)


async def _current(ledger, sources, privacy, spec, turn_id, document):
    _check(type(document) is DeletePlan and not document.previous and document.start == 0)
    # Reconciliation drains both recorder queues before reading the inventory.
    binding, cursor, tree, prefs, blocked = await _reconcile(ledger, sources, privacy, spec, turn_id, document)
    _check(binding == document.binding and cursor == 0 and prefs == document.preferences)
    _check(_last_complete(_progress(privacy._db, spec.source)) == document.completed)
    return tree, prefs, blocked


async def review_trace_first(ledger, sources, privacy, spec, turn_id, plan, reader, keys, *,
                             unassigned=(), offline=False):
    """Review the *non-cascading* trace IDs and bind them to a fresh DeletePlan."""
    if offline is not True:
        raise PermissionError('dedicated offline copy required')
    try:
        args = ledger, sources, privacy, spec, turn_id, plan
        initial = await _current(*args)
        review = await review_traces(reader, spec, privacy, turn_id, keys, ledger=ledger, unassigned=unassigned)
        _check(await _engine_identity(sources, spec) == review.database)
        reserved = _ids(key for key, _ in plan.cascade)
        selection = _ids(key for key, _, _ in review.rows)
        _check(not set(selection).intersection(reserved))
        _check(await _unaccounted(reader, spec, selection + reserved) is False)
        pending = await _cascade_rows(reader, spec.bank_id, reserved)
        _check(initial == await _current(*args))
        _check(not plan.document_last)
        ordered = replace(plan, signatures=_document_last(plan.signatures), document_last=True,
                          trace_receipt=fingerprint(asdict(review)), trace_database=review.database)
        return TraceFirstPlan(ordered, review, pending)
    except Exception:
        raise ValueError('unable to verify the combined offline review') from None


async def apply_trace_first(ledger, sources, privacy, spec, turn_id, plan, writer, *, approved=None, offline=False):
    """Require approval of both steps and never dispatch an incomplete erasure.

    After a lost response inspect the trace and document journals separately.
    A fresh process uses review_remaining for a dispatched document prefix.
    """
    if (offline is not True or type(plan) is not TraceFirstPlan or type(approved) is not str
            or fingerprint(asdict(plan)) != approved):
        raise PermissionError('explicit approval of this combined offline review required')
    document, traces = plan.document, plan.traces
    args = ledger, sources, privacy, spec, turn_id
    receipt = dict(status='review', requires_independent_scan=True, scope='selected_engine_records')
    try:
        _check(document.document_last is True and type(traces) is TraceReview
               and traces.source == spec.source and traces.bank == sources.bank
               and traces.scope == privacy.client and traces.turn == privacy.turn_ref(turn_key(spec.scope.project, turn_id)))
        _check(tuple(k for k, _ in document.cascade) == tuple(k for k, _ in plan.cascade))
        _check(document.trace_receipt == fingerprint(asdict(traces)) and document.trace_database == traces.database)
        _check(await _engine_identity(sources, spec) == traces.database)
        expected = await _current(*args, document)
        binding = _binding(*args, document.mode, document.page, document.linked)
        page = privacy.turn_ref(turn_key(spec.scope.project, document.page))

        def exclude():
            _trace_idle(sources.engine)
            _check(_binding(*args, document.mode, document.page, document.linked) == binding)
            tree, prefs, blocked = expected
            db = privacy._db
            with privacy._write():
                _check(_last_complete(_progress(db, spec.source)) == document.completed)
                _check(_last_review(db, spec.source) == traces.previous)
                _check(_inventory(db, traces.turn, page) == expected)
                if not blocked:
                    privacy._exclude(traces.turn)
                _check(_inventory(db, traces.turn, page) == (tree, fingerprint([[], []]), True))

        cleared = await _apply_rows(writer, spec, privacy, traces, cascade=plan.cascade, before_edit=exclude)
        _check(cleared['changed'] == len(traces.rows) and not cleared['already_redacted'])
        receipt['trace_edits'] = cleared['changed']
        # Only rows covered by the document approval can still contain the
        # original. The engine will remove those in the document transaction.
        result = await apply_delete(*args, document, approved=fingerprint(asdict(document)), offline=True)
        if result['status'] != 'verified':
            return receipt
        await _drain_traces(sources.engine)
        _check(await _identity(writer, spec) == traces.database and await _unaccounted(writer, spec, ()) is False)
        _trace_idle(sources.engine)
        return dict(result, trace_edits=cleared['changed'], cascade_count=len(plan.cascade))
    except Exception:
        # Keep potentially sensitive engine and connection details out of receipts.
        return receipt
