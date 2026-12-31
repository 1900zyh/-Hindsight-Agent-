"""Single-point decisions backed by actual retrieval and a fresh original lookup.

A trusted host selects the claim, branch and time. Raw ranks are opaque
identifiers for diagnostics, separate from the bounded answer context.
"""
from __future__ import annotations

import asyncio
from datetime import timezone
from time import perf_counter

from .delivery import deliver
from .hindsight import _Unverified, _unit_id
from .history import describe_time, query_instant
from .ledger import encode
from .reader import _eligible, _state
from .retrieval import Hit, MAX_TOKENS, RecallGate


class _DecisionRanks:
    """Share a single bounded retrieval only within one multi-point request."""
    def __init__(self, sources, query, kinds):
        self.sources, self.query, self.kinds = sources, query, kinds
        self.hits = None
        self.failure = None

    async def read(self, sources, query, kinds):
        if self.sources is not sources or self.query != query or self.kinds != kinds:
            raise ValueError('decision query changed')
        if self.failure:
            raise self.failure()
        if self.hits is None:
            try:
                result = await sources.engine.recall_async(sources.bank, query, fact_type=list(kinds),
                                                           max_tokens=MAX_TOKENS, request_context=sources.request)
                self.hits = tuple(Hit(hit.id, hit.fact_type) for hit in result.results[:MAX_TOKENS])
            except (TimeoutError, asyncio.CancelledError):
                self.failure = TimeoutError
                raise
            except Exception as exc:
                self.failure = OSError
                raise OSError('decision retrieval unavailable') from exc
        return self.hits


async def _parents(gate, hit, ref):
    if hit.fact_type == 'world':
        return [ref]
    if hit.fact_type != 'observation' or ref in gate.known_units:
        raise _Unverified('wrong_object')
    unit = await gate.sources._unit(ref)
    if not unit or unit.get('type') != 'observation':
        raise _Unverified('wrong_object')
    parents = unit.get('source_memory_ids')
    if not isinstance(parents, list) or not 0 < len(parents) <= 100:
        raise _Unverified('missing_lineage')
    return [_unit_id(parent) for parent in parents]


async def recall_decision(ledger, sources, manifest, query, claim, *, when=None, cutoff=None,
                          branch='', zone=timezone.utc, observations_only=False, budget=1800, timeout=10,
                          _ranks=None):
    """Keep raw top-five ranks apart from bounded, direct original readback.

    A current correction or a unique historical fact or change may use its
    reviewed fact ID later in this result set. Never follow a tail observation,
    a renumbered unit, or a second search to locate a historical source.

    A caller deferring delivery should check revision and live_sources again
    using stream_verified. The manifest and the requested point come from the host.
    """
    if (claim.attribute != 'decision' or claim.branch and claim.branch != branch
            or not isinstance(query, str) or not query.strip() or not _eligible(query, claim)
            or type(observations_only) is not bool or type(budget) is not int or budget < 1):
        raise ValueError('invalid decision scope or query')
    gate = RecallGate(ledger, sources, manifest, branch=branch)
    stamp = _state(ledger)
    now = query_instant(None, now=ledger.clock(), zone=zone)
    at = query_instant(when, now=now, zone=zone)
    known = at if cutoff == '当时' else query_instant(cutoff, now=now, zone=zone)
    if known > now or at > now:
        raise ValueError('future knowledge or decision')
    with ledger.connect() as db:
        # Select eligible pointers only. Never expose this unchecked record.
        selected = ledger._for_delivery(db, claim, at, known, now)
        correction = None
        if (when is None and cutoff is None and not observations_only and selected.get('action') == 'correct'):
            event = db.execute("""SELECT json_extract(payload,'$.source') FROM events
                                  WHERE id=? AND claim=? AND action='correct'""",
                               (selected['authority'], claim.key)).fetchone()
            if event:
                correction = event[0]
    allowed = {s.source for s in gate.specs.values() if s.claim == claim and s.fact_type == 'world'
               and s.source in selected['evidence'] and selected['status'] == 'verified'}
    historical = None
    if (when is not None and at < now and not observations_only and len(selected['evidence']) == 1
            and selected.get('action') in ('fact', 'change')):
        candidates = [s for s in gate.specs.values() if s.claim == claim and s.fact_type == 'world'
                      and s.source in allowed]
        if len(candidates) == 1:
            historical, = candidates

    def fresh():
        if _state(ledger) != stamp:
            raise RuntimeError('revision changed during historical lookup')

    ranks, retrieved, lineage, failures, checked = [], [], {}, [], {}
    originals, correction_ranks, historical_ranks = {}, {}, {}
    kinds = ['observation'] if observations_only else ['world', 'observation']
    started = perf_counter()
    recall_ms = None
    try:
        async with asyncio.timeout(timeout):
            fresh()
            hits = await (_ranks or _DecisionRanks(sources, query, kinds)).read(sources, query, kinds)
            recall_ms = round((perf_counter() - started) * 1000, 3)
            fresh()
            for index, hit in enumerate(hits):
                if index >= 5:
                    if originals or retrieved or (correction not in allowed and historical is None):
                        break
                    # No remote candidate lookups or lineage traversal here.
                    # Select only the reviewed fact ID bound to this point.
                    if hit.fact_type != 'world' or not isinstance(hit.id, str):
                        continue
                    pinned = gate.specs.get(hit.id)
                    if (not pinned or pinned.claim != claim or
                            (pinned != historical if historical else pinned.source != correction)):
                        continue
                try:
                    ref = _unit_id(hit.id)
                    if index < 5:
                        ranks.append(ref)
                    if hit.fact_type not in kinds:
                        raise _Unverified('wrong_object')
                    if not allowed:
                        continue
                    for parent in await _parents(gate, hit, ref):
                        fresh()
                        spec = await gate._candidate(parent, allowed, stamp)
                        if spec is None or spec.claim != claim or ledger.excluded_source(spec.source):
                            continue
                        if index >= 5:
                            (historical_ranks if historical else correction_ranks)[spec.source] = index + 1
                        elif spec.source not in retrieved:
                            retrieved.append(spec.source)
                        fresh()
                        original = await sources.resolve(spec, reference=ref)
                        fresh()
                        if original['status'] != 'verified':
                            failures.append(original['status'])
                            continue
                        if spec.source in historical_ranks and original['fact_id'] != ref:
                            failures.append('source_changed')
                            continue
                        originals[spec.source] = spec
                        lineage.setdefault(spec.source, []).append(ref)
                except _Unverified as exc:
                    failures.append(exc.reason)
                if correction_ranks or historical_ranks:
                    break
            # A later hit can race deletion of an earlier parent. A stale
            # observation and its parent must not count as independent checks.
            for source, spec in originals.items():
                fresh()
                original = await sources.resolve(spec)
                fresh()
                if original['status'] == 'verified':
                    if source in historical_ranks and original['fact_id'] != spec.fact_id:
                        failures.append('source_changed')
                    else:
                        checked[source] = (claim.key, spec.value, spec.kind)
                else:
                    failures.append(original['status'])
    except (TimeoutError, OSError) as exc:
        failures.append('timeout' if isinstance(exc, TimeoutError) else 'unavailable')
        checked.clear()
    fresh()
    with ledger.connect() as db:
        row = ledger._for_delivery(db, claim, at, known, now, checked=checked)
    if (selected['status'] != 'verified' or row['status'] != 'verified'
            or not row['evidence'] or not set(row['evidence']) <= checked.keys()):
        # Partial retrieval cannot turn a conflict into a winner or fall back to
        # an unranked local value when the remote evidence is absent.
        row = dict(status=selected['status'] if selected['status'] in ('withdrawn', 'conflict') else 'unverified')
    else:
        # The next event is outside this point. Its document was not verified.
        row = dict(row, until=None)
    point = describe_time(claim, row, at, known, now, zone)
    injected = point.get('依据', [])
    context = encode(point)
    if selected['status'] in ('withdrawn', 'conflict'):
        stage = selected['status']
    elif not injected and 'timeout' in failures:
        context = '查询超时，相关状态待核验。'
        stage = 'timeout'
    elif not injected and 'unavailable' in failures:
        context = '本端项目记忆查询失败，相关状态待核验。'
        stage = 'unavailable'
    elif injected:
        stage = 'answered'
    elif selected['status'] != 'verified':
        stage = selected['status']
    else:
        stage = 'not_injected' if retrieved or correction_ranks or historical_ranks else 'not_retrieved'
    if len(context.encode()) > budget:
        raise ValueError('decision context exceeds budget')
    answer = deliver(context, query)
    fresh()
    return dict(context=context, answer=answer.text or context, method=answer.method, stage=stage,
                revision=stamp, raw_top5_ids=ranks, retrieved=retrieved, correction_ranks=correction_ranks, injected=injected,
                historical_ranks=historical_ranks,
                live_sources=injected, lineage={s: lineage[s] for s in injected}, failures=failures,
                recall_ms=recall_ms, elapsed_ms=round((perf_counter() - started) * 1000, 3))
