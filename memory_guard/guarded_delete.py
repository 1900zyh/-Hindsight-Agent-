"""Review and erase an attributed original on a dedicated quiescent 1.4.1 copy.

Only the trusted host can attest to a stopped writer, exclusive bank visibility
and approval of fingerprint(asdict(plan)). An engine's individual API calls are
not atomic as a group. Reuse the same reviewed plan on the same host for retry.
After restart use review_remaining with the retained receipt and a fresh
approval. The host keeps the journal separate from rollback of engine data.
No command, tool registration, database address or caller-supplied SQL.

This adapter covers one exact original, its live extraction, the observations
invalidated by the engine, one dedicated leaf and at most one reprocess pair.
It neither deletes independent originals nor claims to certify other layers.
Always audit traces, indexes, the local ledger and backup separately.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import UUID, uuid4
from weakref import WeakKeyDictionary

from .guarded_retain import trace_mode
from .hindsight import HindsightSources, SourceSpec
from .ledger import Ledger, encode, fingerprint, identifier
from .privacy import PrivacyStore
from .trace_cleanup import _change, _identity, _last_review, _unaccounted
from .turns import turn_key


# Distinguish a reopened host even when its Python object address gets reused.
_sessions = WeakKeyDictionary()


@dataclass(frozen=True)
class DeletePlan:
    binding: str
    mode: str
    page: str
    model: str
    observations: tuple[str, ...]
    peers: tuple[tuple[str, str], ...]
    parent: str | None
    child: str | None
    signatures: tuple[str, ...]
    durable: str
    preferences: str
    linked: bool
    cascade: tuple[tuple[str, str], ...]
    previous: str = ''
    start: int = 0
    completed: str = ''
    document_last: bool = False
    trace_receipt: str = ''
    trace_database: str = ''

    @classmethod
    def from_receipt(cls, data):
        """Load a host-saved review. This carries no grant to act."""
        return cls(**dict(data, signatures=tuple(data['signatures']), observations=tuple(data['observations']),
                          peers=tuple(tuple(pair) for pair in data['peers']),
                          cascade=tuple(tuple(pair) for pair in data['cascade'])))


def _check(condition):
    if not condition:
        raise ValueError('unverified deletion scope')


def _uuid(key):
    _check(isinstance(key, str) and str(UUID(key)) == key)
    return key


def _inventory(db, turn, page, *, attached=False):
    # An extra parent of an existing child does not change the descendant
    # count. Pin every incoming edge, including those from outside the tree.
    prefix = 'privacy.' if attached else ''
    tree = f'''WITH RECURSIVE related(ref) AS (
        SELECT ? UNION SELECT child FROM {prefix}lineage JOIN related ON parent=ref) '''

    def rows(statement):
        return [tuple(r) for r in db.execute(tree + statement, (turn,))]

    edges = rows(f'SELECT child,parent FROM {prefix}lineage JOIN related ON child=ref ORDER BY child,parent')
    _check(turn != page and [parent for child, parent in edges if child == page] == [turn])
    refs = rows(f'''SELECT ref, b.turn IS NOT NULL FROM related
                    LEFT JOIN {prefix}blocked b ON b.turn=ref ORDER BY ref''')
    manual = rows(f'SELECT m.* FROM {prefix}manual m JOIN related ON m.turn=ref ORDER BY m.pref')
    learned = rows(f'SELECT e.* FROM {prefix}evidence e JOIN related ON e.turn=ref ORDER BY e.source')
    blocked = all(b for _, b in refs)
    _check(not blocked or not (manual or learned))
    return fingerprint([[r for r, _ in refs], edges]), fingerprint([manual, learned]), blocked


def _linked():
    # Match the actual document deletion switch, including with tracing disabled.
    from hindsight_api.config import get_config
    from hindsight_api.engine.llm_trace import _llm_requests_persistable
    flag = get_config().llm_trace_delete_with_document
    _check(type(flag) is bool)
    if flag:
        _check(_llm_requests_persistable() is True)
    return flag


def _trace_idle(engine):
    recorder = engine._llm_recorder
    with recorder._buffer_lock:
        _check(type(recorder._buffer) is list and not recorder._buffer
               and recorder._flush_scheduled is False and recorder._writes.in_flight() is False)


async def _drain_traces(engine):
    # Hindsight 1.4.1 flush() waits for ordinary writes only. The separate
    # memory_ids queue can still attach a row to the document's cascade.
    # Both queues must settle before inspecting the stopped host's inventory.
    recorder = engine._llm_recorder
    await recorder.flush()
    await recorder._writes.drain('memory_ids')
    _check(engine._llm_recorder is recorder)
    _trace_idle(engine)


async def _cascade(sources, spec, prior):
    """Pin every trace the engine will delete, including memory-only matches.

    Hindsight deletes the entire row. Reject unknown or mixed bodies even if
    the requested fragment is present. The dedicated writer must stay stopped.
    """
    engine, bank = sources.engine, sources.bank
    ctx = dict(request_context=sources.request)
    found = set()
    # The filters on list_llm_requests combine with AND. The deletion uses OR.
    # A single complete response per filter avoids unstable pagination on ties.
    for query in ({'document_id': spec.document_id}, {'memory_id': spec.fact_id}):
        listing = await engine.list_llm_requests(bank, group=False, limit=500, offset=0, **ctx, **query)
        _check(listing.bank_id == bank and listing.offset == 0 and type(listing.total) is int
               and listing.total == len(listing.items) <= 500)
        ids = {_uuid(r.id) for r in listing.items if r.bank_id == bank}
        _check(len(ids) == listing.total)
        found.update(ids)
    _check(len(found) <= 500)
    inventory = []
    for key in sorted(found):
        entry = await engine.get_llm_request(bank, key, **ctx)
        _check(entry.id == key and entry.bank_id == bank and entry.scope == 'embedding_document'
               and entry.output is None and not entry.error)
        meta = entry.metadata
        sources._metadata(meta, spec=spec)
        refs = set()
        for field in ('memory_ids', 'source_memory_ids'):
            values = meta.get(field, [])
            _check(isinstance(values, list) and all(v == spec.fact_id for v in values))
            refs.update(values)
        _check(meta.get('document_id', spec.document_id) == spec.document_id and
               (meta.get('document_id') == spec.document_id or spec.fact_id in refs))
        row = entry.model_dump(mode='json')
        if entry.input is not None:
            _check(len(entry.input['texts']) == 1)
            clean, _ = _change(dict(id=key, bank_id=bank, scope=entry.scope, body=encode(row)), spec, ())
            # _change also supports edits that retain sibling sentences. Such
            # rows cannot be safely removed wholesale by delete_document.
            _check(clean['texts'][0] == '[withdrawn]' or clean['texts'][0].startswith('[withdrawn] (happened in '))
        inventory.append((key, fingerprint(row)))
    for key, _ in prior:
        if key not in found:
            _check(await engine.get_llm_request(bank, key, **ctx) is None)
    return tuple(inventory)


def _binding(ledger, sources, privacy, spec, turn_id, mode, page_id, linked):
    _check(spec.scope == ledger.scope == sources.scope and spec.bank_id == sources.bank
           and privacy.client == spec.scope.client and trace_mode(sources.engine) == mode
           and mode in ('metadata', 'disabled') and _linked() is linked)
    path = ledger.directory.parent / 'privacy.sqlite3'
    main = next(row[2] for row in privacy._db.execute('PRAGMA database_list') if row[1] == 'main')
    _check(path.resolve(strict=True) == path == Path(main).resolve(strict=True))
    turn = privacy.turn_ref(turn_key(spec.scope.project, turn_id))
    page = privacy.turn_ref(turn_key(spec.scope.project, page_id))
    with ledger.connect() as db:
        refs = db.execute('''SELECT DISTINCT claim, json_extract(payload,'$.turn_ref') FROM events
            WHERE json_extract(payload,'$.source')=?''', (spec.source,))
        _check([tuple(r) for r in refs] == [(spec.claim.key, turn)])
        tree, prefs, blocked = _inventory(db, turn, page, attached=True)
        revision = ledger._revision(db)
    # Replacing the engine or either authority requires a new review. Bind
    # descendants as well, so a newly linked turn cannot extend an approval.
    identities = [(p.stat().st_dev, p.stat().st_ino) for p in (ledger.path, path)]
    _check(all(inode for _, inode in identities))
    session = _sessions.get(sources)
    if session is None or session[0] is not sources.engine or session[1] is not sources.request:
        session = _sessions[sources] = (sources.engine, sources.request, uuid4().hex)
    stable = fingerprint([identities, mode, linked, spec.source, spec.fact_id, turn, page, revision, tree])
    identity = fingerprint([stable, session[2]])
    return identity, stable, tree, prefs, blocked


async def _bank(sources):
    banks = await sources.engine.list_banks(limit=2, request_context=sources.request)
    _check(banks['total'] == len(banks['banks']) == 1 and banks['banks'][0]['bank_id'] == sources.bank)
    return identifier(banks['banks'][0]['created_at'])


async def _page(sources, spec, page_id, model_id):
    engine, bank = sources.engine, sources.bank
    ctx = dict(request_context=sources.request)
    nodes = await engine.list_page_nodes(bank, **ctx)
    _check(isinstance(nodes, list) and not any(n['parent_id'] == page_id for n in nodes))
    matches = [n for n in nodes if n['id'] == page_id]
    page = await engine.get_page(bank, page_id, **ctx)
    if model_id is None:
        model_id = identifier(page['mental_model_id'])
    model = await engine.get_mental_model(bank, model_id, detail='full', **ctx)
    history = await engine.get_mental_model_history(bank, model_id, **ctx)
    owners = [n['id'] for n in nodes if n['mental_model_id'] == model_id]
    if page is None:
        _check(not matches and not owners and model is None and history is None)
        return model_id, None
    _check(len(matches) == 1 and owners == [page_id] and matches[0]['kind'] == 'page'
           and page['id'] == page_id and page['bank_id'] == bank and page['kind'] == 'page'
           and page['mental_model_id'] == model_id and page['managed'] is False
           and model['id'] == model_id and model['is_page'] is True and model['bank_id'] == bank
           and not model.get('last_refresh_failed_at') and page['content'] == model['content']
           and page['content'].strip() == spec.line and isinstance(history, list))
    _check(sources._references(model) == {spec.fact_id: spec.fact_type})
    for old in history:
        _check((old['previous_content'] or '').strip() in (spec.line, 'Previous ' + spec.line))
        if old['previous_reflect_response']:
            _check(sources._references(dict(reflect_response=old['previous_reflect_response']))
                   == {spec.fact_id: spec.fact_type})
    return model_id, fingerprint([page, history, model, matches])


async def _document(sources, spec, observations, peers):
    engine, bank = sources.engine, sources.bank
    ctx = dict(request_context=sources.request)
    name = spec.document_id
    doc = await engine.get_document(name, bank, **ctx)
    chunks = await engine.list_document_chunks(bank, name, **ctx)
    _check(await engine.attachments_for_documents(bank, [name], **ctx) == {})
    fact = await sources._unit(spec.fact_id)
    related = {}
    # Reject incomplete inventories. Deleting a document also invalidates
    # observations, including mixed ones without a document ID of their own.
    listing = await engine.list_memory_units(bank, fact_type='observation', state='valid',
                                             limit=1000, **ctx)
    _check(listing['offset'] == 0 and listing['total'] == len(listing['items']) <= 1000)
    _check(len({_uuid(item['id']) for item in listing['items']}) == listing['total'])
    for item in listing['items']:
        _check(isinstance(item['source_memory_ids'], list) and item['source_memory_ids'])
        if spec.fact_id in item['source_memory_ids']:
            related[_uuid(item['id'])] = item
    if doc is None:
        _check(not related and chunks is None and fact is None and peers is not None)
        for ref in observations:
            _check(await engine.get_memory_unit(bank, ref, **ctx) is None)
        peer_ids = [key for key, _ in peers]
    else:
        _check(tuple(sorted(related)) == observations and doc['original_text'] == spec.line
               and doc['id'] == name and doc['bank_id'] == bank and type(doc['memory_unit_count']) is int
               and doc['memory_unit_count'] == 1
               and not doc.get('attachment_filenames') and fact is not None
               and chunks['total'] == len(chunks['items']) == 1 and chunks['offset'] == 0)
        chunk, = chunks['items']
        _check(chunk['document_id'] == name and chunk['bank_id'] == bank and chunk['chunk_text'] == spec.line)
        resolved = await sources.resolve(spec)
        _check(resolved['status'] == 'verified' and resolved['fact_id'] == spec.fact_id
               and resolved['source'] == spec.source and sources._matches(fact, spec))
        roots = set()
        for ref, item in related.items():
            obs = await sources._unit(ref)
            _check(obs['type'] == 'observation' and obs['source_memory_ids'] == item['source_memory_ids'])
            roots.update(_uuid(k) for k in obs['source_memory_ids'])
        peer_ids = sorted(roots - {spec.fact_id})
    siblings = []
    for ref in peer_ids:
        unit = await sources._unit(ref)
        _check(unit['type'] in ('world', 'experience') and unit['document_id'] != name)
        siblings.append((ref, fingerprint([unit[k] for k in ('type', 'text', 'document_id', 'metadata')])))
    _check(peers is None or tuple(siblings) == peers)
    return tuple(siblings), fingerprint([doc, chunks, fact, related]) if doc is not None else None


async def _jobs(sources, spec, parent, child):
    engine, bank = sources.engine, sources.bank
    ctx = dict(request_context=sources.request)
    listing = await engine.list_operations(bank, limit=1000, **ctx)
    rows = {item['operation_id']: item for item in listing['operations']}
    _check(len(rows) == listing['total'] == len(listing['operations']) <= 1000)
    _check(all(r['status'] in ('completed', 'failed', 'cancelled') for r in rows.values()))
    if parent is None:
        # A synchronous retain does not have a reprocess job. Only accept a
        # reviewed, empty document history. Deletion itself may enqueue a
        # terminal graph maintenance job. It is unrelated and must stay intact.
        history = await engine.get_document_history(bank, spec.document_id, **ctx)
        _check(child is None and history.document_id == spec.document_id and history.total == len(history.items) == 0)
        _check(all(row.get('operation_type') == 'graph_maintenance' and row.get('status') == 'completed'
                   and not row.get('document_id') and not row.get('mental_model_id') and row.get('items_count') == 0
                   for row in rows.values()))
        return None, None, None

    async def terminal(key, expected):
        # get_operation_status can auto-finalize a pending parent. Check the
        # list's stored status before asking for detailed records.
        if key in rows:
            r = rows[key]
            _check(r['operation_type'] == expected and r['status'] == 'completed'
                   and r['document_id'] == spec.document_id and r['items_count'] == 1)
        record = await engine.get_operation_status(bank, key, include_payload=True, **ctx)
        _check(record['operation_id'] == key)
        if key not in rows:
            _check(record['status'] == 'not_found')
            return None
        # In 1.4.1 an operation with a storage_key can cascade to an export
        # archive. No such attachment belongs to this source-only review.
        _check(record['status'] == 'completed' and record['operation_type'] == expected
               and 'storage_key' not in record['result_metadata']
               and record['result_metadata']['document_id'] == spec.document_id
               and record['result_metadata']['items_count'] == 1 and record['completed_at'])
        return record

    batch = await terminal(parent, 'batch_retain')
    if batch:
        _check(batch['result_metadata']['is_parent'] is True and batch['task_payload'] is None)
        only, = batch['child_operations']
        _check(only['status'] == 'completed' and only['items_count'] == 1)
        if child is None:
            child = _uuid(only['operation_id'])
        _check(child == only['operation_id'])
    _check(child and child != parent)
    _check(all(k in (parent, child) or r.get('document_id') != spec.document_id for k, r in rows.items()))
    task = await terminal(child, 'retain')
    history = await engine.get_document_history(bank, spec.document_id, **ctx)
    _check(history.document_id == spec.document_id and history.total == len(history.items) == int(task is not None))
    if task:
        meta, body = task['result_metadata'], task['task_payload']
        event, = history.items
        _check(event.operation_id == child and event.kind == 'reprocess'
               and meta['parent_operation_id'] == parent and meta['document_ids'] == [spec.document_id]
               and body['bank_id'] == bank and body['operation_id'] == child and body['type'] == 'batch_retain')
        origin, = body['contents']
        _check(origin['content'] == spec.line and origin['document_id'] == spec.document_id
               and origin['update_mode'] == 'replace' and origin['force_reextract'] is True)
        sources._metadata(origin['metadata'], spec=spec, required=True)
    return child, fingerprint(batch) if batch else None, fingerprint(task) if task else None


async def _inspect(sources, spec, page, parent, observations, plan=None):
    await _drain_traces(sources.engine)
    bank = await _bank(sources)
    model, page_sig = await _page(sources, spec, page, plan.model if plan else None)
    peers, doc_sig = await _document(sources, spec, observations, plan.peers if plan else None)
    child, batch_sig, task_sig = await _jobs(sources, spec, parent, plan.child if plan else None)
    signatures = (page_sig, doc_sig)
    if parent is not None:
        signatures += batch_sig, task_sig
    return bank, model, peers, child, signatures


async def review_delete(ledger: Ledger, sources: HindsightSources, privacy: PrivacyStore, spec: SourceSpec,
                        turn_id: str, *, page_id, operation_id, observation_ids, offline=False):
    """Pin a scope for approval. The page must be attributed in the privacy store.

    Record the page's provenance at creation with guard(turn_key(project,
    page_id), ..., sources=[turn_key(project, turn_id)]). Never infer it by
    matching text at deletion time. Use the same HindsightSources for retry.
    """
    if offline is not True:
        raise PermissionError('dedicated offline copy required')
    try:
        mode = trace_mode(sources.engine)
        page = identifier(page_id)
        parent = None if operation_id is None else _uuid(operation_id)
        linked = _linked()
        params = ledger, sources, privacy, spec, turn_id, mode, page, linked
        before = _binding(*params)
        completed = _last_complete(_progress(privacy._db, spec.source))
        identity, stable, _, preferences, _ = before
        observations = tuple(sorted(_uuid(item) for item in observation_ids))
        _check(len(set(observations)) == len(observations))
        bank, model, peers, child, signatures = await _inspect(sources, spec, page, parent, observations)
        cascade = await _cascade(sources, spec, ()) if linked else ()
        _trace_idle(sources.engine)
        _check(all(signatures) and before == _binding(*params))
        _check(completed == _last_complete(_progress(privacy._db, spec.source)))
        return DeletePlan(fingerprint([identity, bank]), mode, page, model, observations, peers,
                          parent, child, signatures, fingerprint([stable, bank]), preferences, linked, cascade,
                          completed=completed)
    except Exception:
        # Never include raw engine errors, identifiers or document content.
        raise ValueError('unable to verify deletion scope') from None


def _progress(db, source):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='deletion_progress'").fetchone():
        return None
    record = db.execute('SELECT plan,confirmed,pending,total FROM deletion_progress WHERE source=?', (source,)).fetchone()
    if record:
        _, confirmed, pending, total = record
        _check(total in (2, 4) and 0 <= confirmed <= total and pending == int(confirmed < total))
    return tuple(record) if record else None


def _last_complete(progress):
    if progress is None:
        return ''
    _check(progress[1] == progress[3] and not progress[2])
    return fingerprint(progress)


def _prefix(progress, receipt, cursor):
    # Only one previously dispatched call may lack a confirmed response.
    return bool(progress and progress[0] == receipt and progress[1] <= cursor <= progress[1] + progress[2]
                and progress[2] in (0, 1))


async def _reconcile(ledger, sources, privacy, spec, turn_id, plan):
    params = ledger, sources, privacy, spec, turn_id, plan.mode, plan.page, plan.linked
    before = _binding(*params)
    stamp, model, peers, child, signatures = await _inspect(
        sources, spec, plan.page, plan.parent, plan.observations, plan)
    cascade = await _cascade(sources, spec, plan.cascade) if plan.linked else ()
    _trace_idle(sources.engine)
    _check(cascade == (plan.cascade if signatures[1] is not None else ()))
    _check(type(plan.document_last) is bool)
    if plan.document_last:
        signatures = _document_last(signatures)
    _check(before == _binding(*params))
    identity, stable, tree, prefs, blocked = before
    _check(fingerprint([stable, stamp]) == plan.durable and (plan.model, plan.peers, plan.child) == (model, peers, child))
    cursor = signatures.count(None)
    _check(signatures == (None,) * cursor + plan.signatures[cursor:] and (blocked or not cursor))
    _check(len(signatures) == len(plan.signatures) and all(plan.signatures) and cursor >= plan.start)
    _check(blocked or prefs == plan.preferences)
    return fingerprint([identity, stamp]), cursor, tree, prefs, blocked


def _document_last(steps):
    # Remove terminal operation payloads before the original in a trace-first
    # review. The signed order is also the order used by the restart journal.
    return steps[:1] + steps[2:] + steps[1:2]


async def _check_clearance(sources, privacy, spec, plan, cursor):
    if not plan.document_last:
        _check(not plan.trace_receipt and not plan.trace_database)
        return
    # The approval journal is committed before the trace transaction. Check
    # the actual engine store too, including after a rollback or a restart.
    _check(plan.trace_receipt and _last_review(privacy._db, spec.source) == plan.trace_receipt)
    reserved = tuple(k for k, _ in plan.cascade) if cursor < len(plan.signatures) else ()
    from hindsight_api.engine.db_utils import acquire_with_retry
    async with acquire_with_retry(await sources.engine._get_backend()) as conn:
        _check(await _identity(conn, spec) == plan.trace_database)
        _check(await _unaccounted(conn, spec, reserved) is False)


async def review_remaining(ledger, sources, privacy, spec, turn_id, prior: DeletePlan, *, offline=False):
    """Reconcile a stopped host's partial deletion and return a new plan for approval.

    The host retains the previous plan before dispatch. Its digest alone is
    journalled with the exclusion. Never reuse an earlier authorization.
    """
    if offline is not True:
        raise PermissionError('dedicated offline copy required')
    try:
        receipt = fingerprint(asdict(prior))
        progress = _progress(privacy._db, spec.source)
        _check(progress and progress[0] == receipt and progress[2] == 1 and progress[3] == len(prior.signatures))
        binding, cursor, _, prefs, blocked = await _reconcile(ledger, sources, privacy, spec, turn_id, prior)
        await _check_clearance(sources, privacy, spec, prior, cursor)
        _trace_idle(sources.engine)
        _check(blocked and binding != prior.binding and _prefix(progress, receipt, cursor)
               and progress == _progress(privacy._db, spec.source))
        return replace(prior, binding=binding, start=cursor, preferences=prefs, previous=receipt)
    except Exception:
        raise ValueError('unable to reconcile deletion scope') from None


def _reserve(privacy, spec, turn_id, plan, approval, cursor, tree, prefs, blocked):
    turn = privacy.turn_ref(turn_key(spec.scope.project, turn_id))
    page = privacy.turn_ref(turn_key(spec.scope.project, plan.page))
    db = privacy._db
    with privacy._write():
        # The final comparison and the preference exclusion share the write
        # transaction. No incoming link or manual edit can slip between them.
        _check(_inventory(db, turn, page) == (tree, prefs, blocked))
        db.execute('''CREATE TABLE IF NOT EXISTS deletion_progress(
            source TEXT PRIMARY KEY, plan TEXT NOT NULL, confirmed INTEGER NOT NULL,
            pending INTEGER NOT NULL, total INTEGER NOT NULL)''')
        current = _progress(db, spec.source)
        if current and current[0] == approval:
            _check(blocked and current[3] == len(plan.signatures) and _prefix(current, approval, cursor))
        elif plan.previous:
            _check(blocked and cursor == plan.start and _prefix(current, plan.previous, cursor)
                   and current[2] == 1 and current[3] == len(plan.signatures))
        else:
            # A fully restored archive needs a complete, freshly approved plan.
            _check(cursor == plan.start == 0 and plan.completed == _last_complete(current))
        if not blocked:
            _check(plan.preferences == prefs)
            privacy._exclude(turn)
            _check(_inventory(db, turn, page) == (tree, fingerprint([[], []]), True))
        db.execute('INSERT OR REPLACE INTO deletion_progress VALUES(?,?,?,?,?)',
                   (spec.source, approval, cursor, int(cursor < len(plan.signatures)), len(plan.signatures)))


async def apply_delete(ledger: Ledger, sources: HindsightSources, privacy: PrivacyStore, spec: SourceSpec,
                       turn_id: str, plan: DeletePlan, *, approved=None, offline=False):
    """Block the source lineage, then delete and verify each remote object.

    A missing response or an unexpected state stops the call at 'review'. A
    retry first reconciles a deleted prefix, including an operation that may
    have succeeded without a receipt. Never retry blindly or restore a grant.
    """
    if (offline is not True or not isinstance(plan, DeletePlan) or type(approved) is not str
            or approved != fingerprint(asdict(plan))):
        raise PermissionError('explicit approval of this offline plan required')
    engine, bank = sources.engine, sources.bank
    ctx = dict(request_context=sources.request)
    changed = 0
    receipt = dict(requires_independent_scan=True, scope='selected_engine_records')

    try:
        expected = None
        while True:
            binding, cursor, tree, prefs, blocked = await _reconcile(ledger, sources, privacy, spec, turn_id, plan)
            _check(binding == plan.binding and (expected is None or cursor == expected))
            await _check_clearance(sources, privacy, spec, plan, cursor)
            _trace_idle(engine)
            _reserve(privacy, spec, turn_id, plan, approved, cursor, tree, prefs, blocked)
            if expected is not None:
                changed += 1
            if cursor == len(plan.signatures):
                break
            step = _document_last(tuple(range(len(plan.signatures))))[cursor] if plan.document_last else cursor
            if step == 0:
                _check(await engine.delete_page_node(bank, plan.page, **ctx) is True)
            elif step == 1:
                _check(_linked() is plan.linked)
                result = await engine.delete_document(spec.document_id, bank, **ctx)
                counts = result['document_deleted'], result['memory_units_deleted']
                _check(all(type(n) is int and n == 1 for n in counts))
            else:
                key = plan.parent if step == 2 else plan.child
                result = await engine.delete_operation(bank, key, **ctx)
                _check(result['success'] is True and result['operation_id'] == key)
            expected = cursor + 1
    except Exception:
        return dict(receipt, status='review', confirmed_changes=changed)
    return dict(receipt, status='verified', confirmed_changes=changed, already_absent=len(plan.signatures) - changed,
                observations=len(plan.observations), preserved_sources=len(plan.peers), trace_mode=plan.mode)
