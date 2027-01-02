"""Scoped Hindsight recall and the local revision check at the point of delivery.

The caller owns the authorized engine, request context and reviewed source
manifest. Results from recall are pointers only, never trusted answer text.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from itertools import islice
from time import perf_counter

from .hindsight import HindsightSources, SourceSpec, _Unverified, _unit_id
from .ledger import Ledger
from .reader import _eligible, _score, _state, read, read_verified

# One engine request. Bound direct project() iterables as well as the engine's
# token-limited result, without an additional short pre-deduplication cutoff.
MAX_TOKENS = 2000


@dataclass(frozen=True)
class Hit:
    id: str
    fact_type: str


class _RankedSources:
    """Admit five independently verified documents in first-hit order.

    read_verified resolves each yielded spec before asking for the next one.
    Checking a missing fragment therefore costs no slot and does not require
    a second retrieval or a second round of source checks.
    """

    def __init__(self, sources, ledger, initial):
        self.sources = sources
        self.ledger, self.initial = ledger, initial
        self.scope, self.bank = sources.scope, sources.bank
        self.documents = {}
        self.verified = set()
        self.amendments = []
        self.overlay = False

    def select(self, candidates, amendments):
        examined = set()
        for spec in candidates:
            # Different claims in one selected document can each have a
            # matching fragment. Count the document once per claim and rank.
            if ((spec.document_id, spec.claim) in self.verified
                    or (len(self.documents) >= 5 and spec.document_id not in self.documents)):
                continue
            examined.add(spec.source)
            yield spec
        # The amendment overlay remains independent of raw retrieval ranks.
        self.overlay = True
        for spec in amendments:
            if spec.source not in examined and (spec.document_id, spec.claim) not in self.verified:
                yield spec

    async def resolve(self, spec):
        if _state(self.ledger) != self.initial:
            raise RuntimeError('revision changed during recall')
        result = await self.sources.resolve(spec)
        if result['status'] == 'verified':
            self.verified.add((spec.document_id, spec.claim))
            if self.overlay:
                self.amendments.append(spec.source)
            else:
                self.documents.setdefault(spec.document_id, spec)
        return result


class RecallGate:
    """One authorized bank. No write, automatic retry or fallback to another client."""

    def __init__(self, ledger: Ledger, sources: HindsightSources, manifest, *, branch='', reviewed_diagnostics=None,
                 include_tasks=True,lexical_index=None):
        """Bind optional host-reviewed observational excerpts to immutable source IDs.

        These must come from the trusted host's independent review, never a
        tool argument, model, retrieval result, or automatically extracted text.
        """
        if ledger.scope != sources.scope:
            raise ValueError('resolver scope mismatch')
        if lexical_index is not None:
            from .lexical_candidates import LocalLexicalIndex
            if type(lexical_index)is not LocalLexicalIndex or not lexical_index.bound_to(ledger.scope,sources.bank):
                raise ValueError('lexical index scope mismatch')
        self._lexical_index=self._registered_lexical_index=lexical_index
        self._lexical_binding=((ledger,sources,sources.engine,sources.request,ledger.scope,sources.bank,branch)
                               if lexical_index is not None else None)
        self.ledger, self.sources, self.branch = ledger, sources, branch
        self._include_tasks = include_tasks
        self.specs = {}
        self.known_units = set()
        self.documents = {}
        for spec in manifest:
            if not isinstance(spec, SourceSpec) or spec.scope != ledger.scope or spec.bank_id != sources.bank:
                raise ValueError('manifest scope mismatch')
            if spec.fact_id in self.known_units:
                raise ValueError('ambiguous manifest')
            self.known_units.add(spec.fact_id)
            if spec.claim.branch and spec.claim.branch != branch:
                continue
            self.specs[spec.fact_id] = spec
            self.documents.setdefault(spec.document_id, []).append(spec)
        originals = {s.source: s.value for s in self.specs.values() if s.kind == s.fact_type == 'experience'}
        self._diagnostics = dict(reviewed_diagnostics or {})
        if any(ref not in originals or not isinstance(text, str) or not text.strip() or not text.isprintable()
               or len(text) > 320 or text not in originals[ref] for ref, text in self._diagnostics.items()):
            raise ValueError('diagnostic excerpt does not match reviewed experience')

    def _permitted(self, query, overlay):
        # Do not revisit a blocked or superseded original, even for ranking.
        with self.ledger.connect() as db:
            now = self.ledger.clock()
            live, priority = set(), set()
            for key in {spec.claim for spec in self.specs.values()}:
                if not _eligible(query, key):
                    continue
                record = self.ledger._resolve(db, key, now, now)
                if record['status'] == 'verified':
                    live.update(record['evidence'])
                    if overlay and record['action'] in ('change', 'correct') and (
                            _score(query, key, record) or query.strip(' ？?') in ('现在是多少', '现在呢', '现在')):
                        priority.update(record['evidence'])
        return live.intersection(spec.source for spec in self.specs.values()), priority

    async def _candidate(self, unit_id, allowed, initial):
        direct = self.specs.get(unit_id)
        if unit_id in self.known_units:
            return direct if direct is not None and direct.source in allowed else None
        # An extraction may have been assigned a new unit number. The original
        # must still be independently verified by resolve() before use.
        if _state(self.ledger) != initial:
            raise RuntimeError('revision changed during recall')
        unit = await self.sources._unit(unit_id)
        if not unit:
            return None
        matches = [spec for spec in self.documents.get(unit.get('document_id'), ())
                   if spec.source in allowed and self.sources._matches(unit, spec)]
        return matches[0] if len(matches) == 1 else None

    async def project(self, hits, query, *, budget=1800, overlay=True):
        initial = _state(self.ledger)
        allowed, priority = self._permitted(query, overlay)
        candidates, lineage, rejected = {}, {}, []
        raw_top5, grouped = [], {}
        seen = set()
        related = []
        experience_hit = False
        # Preserve the raw five for diagnostics. Use a bounded suffix from
        # this same result set to replace duplicates and unsupported hits.
        for rank, hit in enumerate(islice(hits, MAX_TOKENS)):
            try:
                ref = _unit_id(hit.id)
                if rank < 5:
                    raw_top5.append(ref)
                if ref in seen:
                    continue
                seen.add(ref)
                direct = self.specs.get(ref)
                if (direct and hit.fact_type == direct.fact_type and _eligible(query, direct.claim)
                        and 'experience' in (direct.kind, direct.fact_type)):
                    experience_hit = True
                if not allowed:
                    continue
                if hit.fact_type == 'observation':
                    if ref in self.known_units:
                        raise _Unverified('wrong_object')
                    if _state(self.ledger) != initial:
                        raise RuntimeError('revision changed during recall')
                    unit = await self.sources._unit(ref)
                    if not unit or unit.get('type') != 'observation':
                        raise _Unverified('wrong_object')
                    parents = unit.get('source_memory_ids')
                    if not isinstance(parents, list) or not 0 < len(parents) <= 100:
                        raise _Unverified('missing_lineage')
                elif hit.fact_type in ('world', 'experience'):
                    parents = [ref]
                else:
                    raise _Unverified('wrong_object')
                for parent in parents:
                    spec = await self._candidate(_unit_id(parent), allowed, initial)
                    if spec is None or (hit.fact_type != 'observation' and spec.fact_type != hit.fact_type):
                        continue
                    # Never take exclusive details from the observation. Only
                    # the separately verified, still-live parents are eligible.
                    candidates[spec.source] = spec
                    if 'experience' in (spec.kind, spec.fact_type):
                        experience_hit = True
                    if hit.fact_type == 'experience':
                        related.append(spec.source)
                    lineage.setdefault(spec.source, []).append(ref)
                    grouped.setdefault((spec.document_id, spec.claim), []).append(ref)
            except _Unverified as exc:
                rejected.append(exc.reason)
        ranked = _RankedSources(self.sources, self.ledger, initial)
        amendments = (spec for spec in self.specs.values() if spec.source in priority)
        if initial != _state(self.ledger):
            raise RuntimeError('revision changed during recall')
        output = await read_verified(self.ledger, ranked, ranked.select(candidates.values(), amendments), query,
                                     branch=self.branch, budget=budget, _related=related,
                                     _reviewed_diagnostics=self._diagnostics, _experience_hit=experience_hit,
                                     _include_tasks=self._include_tasks)
        if initial != output['checked_from']:
            raise RuntimeError('revision changed during recall')
        output['raw_top5_ids'] = raw_top5
        output['dedup_source_ids'] = [spec.source for spec in ranked.documents.values()]
        # Only opaque identifiers enter the trace. Grouping shows which hits
        # competed for the same document and claim, never additional proof.
        output['source_lineage'] = {spec.source: list(dict.fromkeys(grouped[spec.document_id, spec.claim]))
                                    for spec in ranked.documents.values()}
        output['amendments'] = ranked.amendments
        output['lineage'] = {s: list(dict.fromkeys(lineage[s])) for s in output['injected'] if s in lineage}
        output['rejected'] = rejected
        return output

    def _check_lexical_binding(self):
        if self._registered_lexical_index is None:
            if self._lexical_index is not None:raise ValueError('lexical index was not registered')
            return
        ledger,sources,engine,request,scope,bank,branch=self._lexical_binding
        if (self.ledger is not ledger or self.sources is not sources or sources.engine is not engine or
            sources.request is not request or self.ledger.scope!=scope or sources.scope!=scope or sources.bank!=bank or
            self.branch!=branch or self._lexical_index is not self._registered_lexical_index or
            not self._lexical_index.bound_to(scope,bank)):
            raise ValueError('lexical startup binding changed')

    async def recall(self, query, *, mixed=False, timeout=10, budget=1800, overlay=True):
        """One explicitly requested search. The caller filters the turn before use.

        The 2,000-token retrieval budget is independent of the delivered byte limit.
        A timeout still permits unrelated records from the current local ledger.
        """
        if type(mixed) is not bool or type(overlay) is not bool or not isinstance(query, str) or not query.strip():
            raise ValueError('invalid recall')
        kinds = ['world', 'experience', 'observation'] if mixed else ['observation']
        started = perf_counter()
        try:
            async with asyncio.timeout(timeout):
                self._check_lexical_binding()
                result = await self.sources.engine.recall_async(
                    self.sources.bank, query, fact_type=kinds, max_tokens=MAX_TOKENS,
                    request_context=self.sources.request)
                self._check_lexical_binding()
                hits = [Hit(hit.id, hit.fact_type) for hit in result.results[:MAX_TOKENS]]
                if any(hit.fact_type not in kinds for hit in hits):
                    raise ValueError('invalid recall type')
                raw_top5=[hit.id for hit in hits[:5]];lexical_ids=[];fused_ids=[]
                index=self._lexical_index
                if index is not self._registered_lexical_index:raise ValueError('lexical index replaced')
                if index is not None:
                    from .lexical_candidates import reciprocal_rank_fusion
                    initial=_state(self.ledger)
                    if not index.bound_to(self.ledger.scope,self.sources.bank):raise ValueError('lexical scope changed')
                    local=await asyncio.to_thread(index.rank,query,kinds=tuple(kinds),limit=5)
                    self._check_lexical_binding()
                    merged=reciprocal_rank_fusion(tuple((hit.id,hit.fact_type)for hit in hits),local)
                    if initial!=_state(self.ledger)or self._lexical_index is not index:
                        raise RuntimeError('source changed during lexical ranking')
                    lexical_ids=[uid for uid,kind in local];fused_ids=[uid for uid,kind in merged[:5]]
                    hits=[Hit(uid,kind)for uid,kind in merged]
                output = await self.project(hits, query, budget=budget, overlay=overlay)
                self._check_lexical_binding()
                output['raw_top5_ids']=raw_top5
                output['lexical_candidate_ids']=lexical_ids
                output['fused_top5_ids']=fused_ids
                output['ranking_mode']='rrf60-local-lexical'if index is not None else 'engine'
                status = 'ok' if hits else 'empty'
                if output['source_failures']:
                    status = 'timeout' if 'timeout' in output['source_failures'].values() else 'partial'
        except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
            status = 'timeout' if isinstance(exc, TimeoutError) else 'unavailable'
            warning = '检索超时，当前状态待核验。' if status == 'timeout' else '检索未完成，当前状态待核验。'
            remaining = budget - len(warning.encode()) - 1
            fallback_ledger=self._lexical_binding[0] if self._registered_lexical_index is not None else self.ledger
            fallback_branch=self._lexical_binding[6] if self._registered_lexical_index is not None else self.branch
            output = read(fallback_ledger, query, branch=fallback_branch, budget=max(0, remaining),
                          _include_tasks=self._include_tasks)
            output['context'] = (warning + '\n' + output['context']).strip() if remaining >= 0 else ''
            output.update(lineage={}, rejected=[], source_failures={}, amendments=[], raw_top5_ids=[],
                          dedup_source_ids=[], source_lineage={},lexical_candidate_ids=[],fused_top5_ids=[],ranking_mode='unavailable')
        output.update(status=status, elapsed_ms=round((perf_counter() - started) * 1000, 3))
        return output
