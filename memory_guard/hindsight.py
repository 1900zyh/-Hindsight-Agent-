"""Read-only source checks for an already-authorized Hindsight 1.4.1 MemoryEngine.

The host supplies a reviewed SourceSpec for each originally retained fragment.
Never infer its claim, value or permissions from a reflect answer, extraction,
or observation. Optional fact_text is a trusted host's explicit reviewed
mapping and never an automatic semantic match. A source
is eligible only when the matching original document, live unit, scope and
revision agree. Models supply references, not evidence text or new values.

resolve() produces kwargs for Ledger.record. Pass a fresh, independent write
result through snapshot(), then call verify_page() before serving the page.
Only the local ledger is updated. There is no network client, background scan,
or authorization override here. Calling code must perform privacy checks first.
"""
from __future__ import annotations

import asyncio
from dataclasses import KW_ONLY, dataclass, replace
from uuid import UUID

from .ledger import REQUIRED, SOURCES, Claim, Scope, fingerprint, identifier, instant
from .pages import Pages, Snapshot


class _Unverified(Exception):
    def __init__(self, reason, sources=()):
        self.reason, self.sources = reason, sources
        super().__init__(reason)


def _require(test, reason='invalid_source'):
    if not test:
        raise _Unverified(reason)


def _unit_id(value):
    try:
        if isinstance(value, str) and value == str(UUID(value)):
            return value
    except ValueError:
        pass
    raise _Unverified('invalid_reference')


@dataclass(frozen=True)
class SourceSpec:
    """Pinned source manifest. revision is the retained document revision.

    fragment defaults to an exact canonical line. An explicitly reviewed raw
    line can be supplied instead. It must include the precise object and value.
    fact_id is a lookup hint, excluded from the durable source identifier.
    fact_text optionally pins a separately host-reviewed extraction verbatim.
    The host owns its mapping to the original claim and value. An empty field
    preserves the original exact-line rule and durable source identifier.
    """
    scope: Scope
    bank_id: str
    claim: Claim
    value: str
    document_id: str
    revision: str
    fact_id: str
    _: KW_ONLY
    kind: str = 'world'
    fact_type: str = 'world'
    fragment: str = ''
    fact_text: str = ''

    def __post_init__(self):
        for key in (self.bank_id, self.document_id, self.revision):
            identifier(key)
        if not isinstance(self.value, str) or not self.value.strip() or len(self.value) > 4096:
            raise ValueError('invalid value')
        if (self.fact_type not in ('world', 'experience') or self.kind not in SOURCES
                or self.kind != REQUIRED.get(self.claim.attribute, self.kind)):
            raise ValueError('invalid evidence type')
        if (self.claim.subject not in self.line or self.value not in self.line
                or self.line.splitlines() != [self.line]):
            raise ValueError('expected a single reviewed source line')
        if (type(self.fact_text) is not str or self.fact_text and
                (not self.fact_text.strip() or len(self.fact_text)>65536 or
                 self.fact_text.splitlines()!=[self.fact_text] or
                 self.claim.subject not in self.fact_text or self.value not in self.fact_text)):
            raise ValueError('expected bounded explicit reviewed fact text')
        if str(UUID(self.fact_id)) != self.fact_id:
            raise ValueError('expected a canonical UUID')

    @property
    def line(self):
        return self.fragment or f'{self.claim.label()} = {self.value}'

    @property
    def source(self):
        parts = [self.scope.client, self.scope.project, self.bank_id,
                                    self.document_id, self.revision, self.claim.key,
                                    self.kind, self.fact_type, self.line, self.value]
        if self.fact_text and self.fact_text!=self.line:
            parts.append(['reviewed-fact-text-v1',self.fact_text])
        return 'hs-' + fingerprint(parts)


class HindsightSources:
    """A single trusted client/project/bank binding. Reuse the caller's request context."""

    def __init__(self, engine, request_context, scope: Scope, bank_id: str, *, timeout=10, bank_generation=None):
        self.engine, self.request = engine, request_context
        self.scope, self.bank = scope, identifier(bank_id)
        self.timeout = timeout
        # Host-bound, monotone commit counter covering both documents and facts.
        # Never accept a revision supplied by the producer or the model.
        if bank_generation is not None and not callable(bank_generation):
            raise ValueError('expected bank generation reader')
        self.bank_generation = bank_generation

    def _metadata(self, metadata, *, spec=None, required=False):
        expected = {'client': self.scope.client, 'project': self.scope.project}
        if spec is not None:
            expected['revision'] = spec.revision
        _require(isinstance(metadata, dict), 'invalid_metadata')
        for key, value in expected.items():
            if required or key in metadata:
                _require(metadata.get(key) == value, 'scope_mismatch' if key != 'revision' else 'wrong_revision')
        for key, value in (('bank_id', self.bank), ('source_client', self.scope.client),
                           ('project_id', self.scope.project)):
            _require(metadata.get(key, value) == value, 'scope_mismatch')

    def _validate_unit(self, row, ref):
        _require(isinstance(row, dict) and row.get('id') == ref, 'invalid_reference')
        _require(row.get('bank_id', self.bank) == self.bank, 'scope_mismatch')
        _require(row.get('state') == 'valid' and row.get('invalidated_at') is None, 'invalidated')
        self._metadata(row.get('metadata', {}))

    async def _unit(self, ref):
        row = await self.engine.get_memory_unit(self.bank, _unit_id(ref), request_context=self.request)
        if row is not None:
            self._validate_unit(row, ref)
        return row

    def _matches(self, row, spec):
        return (row.get('document_id') == spec.document_id
                and row.get('type', row.get('fact_type')) == spec.fact_type
                and row.get('text') == (spec.fact_text or spec.line))

    async def _original(self, spec):
        _require((spec.scope, spec.bank_id) == (self.scope, self.bank), 'scope_mismatch')
        document = await self.engine.get_document(spec.document_id, self.bank, request_context=self.request)
        _require(document is not None, 'missing_document')
        _require(document.get('bank_id') == self.bank and document.get('id') == spec.document_id,
                 'scope_mismatch')
        self._metadata(document.get('document_metadata'), spec=spec, required=True)
        lines = document['original_text'].splitlines()
        _require(spec.line in lines, 'missing_fragment')
        _require(lines.count(spec.line) == 1, 'ambiguous_source')
        # Detail can return an archived unit. Explicit invalidation must never
        # be bypassed by finding a similar still-live extraction.
        pinned = await self._unit(spec.fact_id)
        if pinned is not None:
            _require(self._matches(pinned, spec), 'wrong_object')
            self._metadata(pinned.get('metadata', {}), spec=spec)
        # Bound every lookup to one document. Refuse incomplete or unstable
        # pagination, including duplicate rows straddling a page boundary.
        seen, matching = set(), []
        total = None
        while total is None or len(seen) < total:
            page = await self.engine.list_memory_units(
                self.bank, fact_type=spec.fact_type, state='valid', document_id=spec.document_id,
                limit=100, offset=len(seen), request_context=self.request)
            if total is None:
                total = page['total']
            _require(type(total) is int and 0 <= total <= 1000 and total == page['total']
                     and page.get('offset') == len(seen), 'incomplete_lookup')
            _require(isinstance(page['items'], list) and (page['items'] or not total), 'incomplete_lookup')
            for row in page['items']:
                unit_id = _unit_id(row['id'])
                _require(unit_id not in seen and len(seen) < total, 'incomplete_lookup')
                seen.add(unit_id)
                if self._matches(row, spec):
                    self._validate_unit(row, unit_id)
                    self._metadata(row.get('metadata', {}), spec=spec)
                    matching.append(unit_id)
        _require(matching, 'missing_fact')
        _require(len(matching) == 1, 'ambiguous_source')
        current = matching[0]
        _require(not pinned or current == spec.fact_id, 'source_changed')
        if current != spec.fact_id:
            replacement = await self._unit(current)
            _require(replacement and self._matches(replacement, spec), 'source_changed')
            self._metadata(replacement.get('metadata', {}), spec=spec)
        return current

    async def _originals(self, specs):
        originals, failures = {}, {}
        for spec in specs:
            try:
                current = await self._original(spec)
            except _Unverified as error:
                failures[spec.source] = error.reason
                continue
            _require(current not in originals, 'ambiguous_source')
            originals[current] = spec
        if failures:
            raise _Unverified(next(iter(failures.values())), tuple(failures))
        return originals

    async def _trace(self, ref, originals, *, expected_type=None):
        # Hindsight 1.4.1 observations point directly at world/experience units.
        # Never use the embedded source_memories snippets. Check every id again
        # through a scoped lookup and reject nested observations and cycles.
        if ref in originals:
            spec = originals[ref]
            _require(expected_type in (None, spec.fact_type), 'wrong_object')
            return (spec.source,)
        row = await self._unit(ref)
        _require(row is not None, 'missing_fact')
        _require(row.get('type') == 'observation' and expected_type in (None, 'observation'), 'wrong_object')
        ids = row.get('source_memory_ids')
        _require(isinstance(ids, list) and 0 < len(ids) <= 100, 'missing_lineage')
        _require(all(_unit_id(key) in originals for key in ids), 'invalid_reference')
        return tuple(sorted({originals[key].source for key in ids}))

    async def resolve(self, spec: SourceSpec, reference=None):
        """Return reviewed Ledger.record arguments, or a reason without a payload."""
        try:
            async with asyncio.timeout(self.timeout):
                current = await self._original(spec)
                if reference is not None and reference != spec.fact_id:
                    await self._trace(reference, {current: spec})
                    _require(await self._original(spec) == current, 'source_changed')
            record = dict(claim=spec.claim, source=spec.source, value=spec.value, kind=spec.kind,
                          fragment=fingerprint(spec.line), source_scope=self.scope)
            return dict(status='verified', source=spec.source, fact_id=current, record=record)
        except _Unverified as error:
            return dict(status=error.reason)
        except TimeoutError:
            return dict(status='timeout')
        except Exception:
            return dict(status='unavailable')

    def _references(self, model):
        response = model.get('reflect_response')
        _require(isinstance(response, dict) and not response.get('refresh_skipped'), 'stale_page')
        based_on = response.get('based_on')
        _require(isinstance(based_on, dict), 'invalid_reference')
        refs = {}
        for kind, items in based_on.items():
            if not items:
                continue
            _require(kind in ('world', 'experience', 'observation') and isinstance(items, list),
                     'invalid_reference')
            for item in items:
                unit_id = _unit_id(item['id'])
                _require(item.get('bank_id', self.bank) == self.bank, 'scope_mismatch')
                _require(refs.setdefault(unit_id, kind) == kind and len(refs) <= 100, 'invalid_reference')
        _require(refs, 'invalid_reference')
        return refs

    def snapshot(self, model, *, revision):
        """Convert a 1.4.1 write response into a comparison object. Never inject it."""
        _require(type(revision) is int and revision >= 0, 'wrong_revision')
        _require(model and model.get('bank_id') == self.bank, 'scope_mismatch')
        _require(not model.get('last_refresh_failed_at') and not model.get('is_stale'), 'stale_page')
        instant(model['last_refreshed_at'])
        return Snapshot(self.scope.client, self.scope.project, identifier(model['id']), revision,
                        model['name'], model['content'], model['last_refreshed_at'], tuple(self._references(model)))

    async def _readback(self, written, originals):
        model = await self.engine.get_mental_model(self.bank, written.page, detail='full',
                                                   request_context=self.request)
        _require(model is not None, 'missing_page')
        _require(model.get('is_stale') is False, 'stale_page')
        readback = self.snapshot(model, revision=written.revision)
        _require(written == readback, 'readback_mismatch')
        resolved = {ref: await self._trace(ref, originals, expected_type=kind)
                    for ref, kind in self._references(model).items()}
        return readback, resolved

    async def publication_receipt(self, written: Snapshot, specs, *, recheck):
        """Read real page and original lineage without mutating local page status.

        Used by the async maintenance owner, which holds the budget lease and
        performs the single final Pages.verify. References are normalized only
        after tracing each actual fact back to the reviewed source manifests.
        """
        if not callable(recheck):raise TypeError('expected live receipt check')
        def check():
            if recheck() is not True:raise PermissionError('publication receipt unavailable')
        check();specs=tuple(specs);sources={s.source for s in specs}
        _require(0<len(specs)<=100 and len(sources)==len(specs),'ambiguous_source')
        _require((written.client,written.project)==(self.scope.client,self.scope.project),'scope_mismatch')
        async with asyncio.timeout(self.timeout):
            originals=await self._originals(specs);check()
            observed,resolved=await self._readback(written,originals);check()
            found={source for origins in resolved.values() for source in origins}
            _require(found==sources,'missing_evidence')
            _require(await self._originals(specs)==originals,'source_changed');check()
        def normalize(snapshot):
            refs=tuple(sorted({source for ref in snapshot.references for source in resolved[ref]}))
            return replace(snapshot,references=refs)
        return normalize(written),normalize(observed),tuple(sorted(sources))

    async def verify_page(self, pages: Pages, written: Snapshot, specs):
        """Re-read a written model. A failed source check quarantines its ledger evidence.

        The returned context is built solely from verified facts. Recheck at
        each use, including after a successful earlier call. An older refresh
        cannot invalidate or restore a newer revision.
        """
        if (pages.ledger.scope != self.scope or
                (written.client, written.project) != (self.scope.client, self.scope.project)):
            raise ValueError('wrong bank')
        specs = tuple(specs)
        sources = {spec.source for spec in specs}
        failed = sources
        try:
            if any(pages.ledger.excluded_source(ref) for ref in sources):
                return dict(status=pages.invalidate(written, 'excluded_source'), context='')
            previously_used = {src for fact in pages.current(written)['facts'] for src in fact['evidence']
                               if src.startswith('hs-')}
            if previously_used - sources:
                raise _Unverified('missing_manifest', previously_used - sources)
            async with asyncio.timeout(self.timeout):
                _require(0 < len(specs) <= 100 and len(sources) == len(specs), 'ambiguous_source')
                originals = await self._originals(specs)
                readback, resolved = await self._readback(written, originals)
                unknown = sources - {item for values in resolved.values() for item in values}
                if unknown:
                    raise _Unverified('missing_evidence', unknown)
                # These engine reads need separate connections. Confirm that
                # the sources still exist after the page and lineage lookups.
                _require(await self._originals(specs) == originals, 'source_changed')
            status = pages.verify(written, readback, observations=lambda scope, ref: resolved[ref],
                                  rechecked=sources)
            if status == 'verified':
                result = pages.current(readback)
                if result['verified']:
                    return dict(status='verified', context=result['context'], sources=sorted(sources))
                status = 'superseded'
            if status == 'superseded':
                return dict(status=status, context='')
            if status in ('contradiction', 'unverified_text'):
                # The document, live unit and lineage just passed two independent
                # checks. A bad draft disqualifies the page, not those records.
                # Pages.verify has already rolled back any release of old holds.
                return dict(status=status, context='')
        except _Unverified as error:
            status, failed = error.reason, error.sources or sources
        except asyncio.CancelledError:
            pages.invalidate(written, 'cancelled', sources=sources)
            raise
        except TimeoutError:
            status = 'timeout'
        except Exception:
            status = 'unavailable'
        status = pages.invalidate(written, status, sources=failed)
        return dict(status=status, context='')
