"""Explicit Hindsight 1.4.1 refresh registration and verified readback.

The host constructs the validator before MemoryEngine and supplies it through
operation_validator. Bindings and SourceSpecs come from trusted startup code.
This module discovers no installation, provider, principal or database.
Registered pages contain the exact structured status projection from Pages.
Free-form summaries require a separate evidence design and are rejected here.
"""
import asyncio
from dataclasses import dataclass

from .hindsight import HindsightSources, SourceSpec
from .ledger import identifier
from .pages import Pages
from .validator import CandidateValidator
from hindsight_api.extensions.operation_validator import ValidationResult


@dataclass(frozen=True)
class ServicePage:
    page_id: str
    name: str
    specs: tuple[SourceSpec, ...]

    def __post_init__(self):
        identifier(self.page_id)
        if (not isinstance(self.name, str) or not self.name.strip() or
                type(self.specs) is not tuple or not 0 < len(self.specs) <= 100 or
                any(type(spec) is not SourceSpec for spec in self.specs) or
                len({spec.source for spec in self.specs}) != len(self.specs)):
            raise ValueError('expected a fixed page name and source manifest')


class ServiceCandidateValidator(CandidateValidator):
    """Candidate extension with exact source manifests for registered pages."""

    def register_service_page(self, bank_id, page, pages, sources):
        if (type(page) is not ServicePage or type(pages) is not Pages or
                type(sources) is not HindsightSources or sources.bank != bank_id or
                sources.scope != pages.ledger.scope or
                any((spec.bank_id, spec.scope) != (bank_id, sources.scope) for spec in page.specs)):
            raise ValueError('service source binding mismatch')
        super().bind_page(bank_id, page.page_id, pages)
        bindings = getattr(self, '_service_pages', {})
        self._service_pages = {**bindings, (bank_id, page.page_id): (page, pages, sources)}

    async def check_sources(self, bank_id, page_id, *, recheck=None):
        def check():
            if recheck is not None:
                recheck()
        check()
        if (bank_id, page_id) in getattr(self, '_retired_service_pages', ()):
            return None
        page, pages, sources = self._service_pages[(bank_id, page_id)]
        draft = await asyncio.to_thread(pages.draft, page_id, page.name)
        check()
        if draft is None or set(draft.references) != {spec.source for spec in page.specs}:
            return None
        for spec in page.specs:
            check()
            checked = await sources.resolve(spec)
            check()
            if checked.get('status') != 'verified':
                return None
        after = await asyncio.to_thread(pages.draft, page_id, page.name)
        check()
        return draft if draft == after and (bank_id, page_id) not in getattr(self, '_retired_service_pages', ()) else None

    async def validate_mental_model_candidate(self, ctx):
        binding = getattr(self, '_service_pages', {}).get((ctx.bank_id, ctx.mental_model_id))
        if binding is None:
            return await super().validate_mental_model_candidate(ctx)
        if (ctx.bank_id, ctx.mental_model_id) in getattr(self, '_retired_service_pages', ()):
            return ValidationResult.reject('页面服务绑定已关闭。', retry=False)
        page, _pages, _sources = binding
        if ctx.name != page.name:
            return ValidationResult.reject('页面名称与固定登记不一致。', retry=False)
        decision = await super().validate_mental_model_candidate(ctx)
        if not decision.allowed:
            return decision
        draft = await self.check_sources(ctx.bank_id, ctx.mental_model_id)
        if draft is None or draft.content != ctx.candidate_content.strip():
            return ValidationResult.reject('当前原件或页面修订无法核验，请显式重新读取。', retry=False)
        return decision


class GuardedPageService:
    """One bank's explicit refresh step with independent source/page reads.

    Startup must finish registration before exposing engine operations. The
    writer and read engine remain caller-owned. Tokens and provider deadlines
    are supplied/enforced by the host. This is not a background scheduler.
    """

    def __init__(self, *, engine, validator, pages, sources, request_context, registrations):
        if (type(validator) is not ServiceCandidateValidator or type(pages) is not Pages or
                type(sources) is not HindsightSources or sources.engine is engine or
                sources.scope != pages.ledger.scope or
                getattr(engine, '_operation_validator', None) is not validator or
                request_context is None or type(registrations) is not tuple or not registrations or
                any(type(page) is not ServicePage for page in registrations) or
                len({page.page_id for page in registrations}) != len(registrations)):
            raise ValueError('expected explicit writer, independent reader and registered validator')
        if any((sources.bank, page.page_id) in getattr(validator, '_guard_bindings', {}) for page in registrations):
            raise ValueError('page already bound')
        for page in registrations:
            if any((spec.bank_id, spec.scope) != (sources.bank, sources.scope) for spec in page.specs):
                raise ValueError('source manifest scope mismatch')
        self.engine, self.validator, self.pages, self.sources = engine, validator, pages, sources
        self.request = request_context
        self.registrations = {page.page_id: page for page in registrations}
        self._lock = asyncio.Lock()
        self._closed = False
        missing = object()
        before = {key:getattr(validator,key,missing) for key in ('_guard_bindings','_service_pages')}
        try:
            for page in registrations:
                validator.register_service_page(sources.bank, page, pages, sources)
        except BaseException:
            for key, value in before.items():
                if value is missing:
                    if hasattr(validator,key):
                        delattr(validator,key)
                else:
                    setattr(validator,key,value)
            raise

    async def refresh(self, page_id, *, is_authorized):
        return await self._refresh(page_id, is_authorized=is_authorized, only_if_due=False)

    async def _refresh(self, page_id, *, is_authorized, only_if_due):
        if page_id not in self.registrations or not callable(is_authorized):
            raise ValueError('unregistered page or missing live authorization')
        async with self._lock:
            denied = False
            def check():
                nonlocal denied
                if self._closed or denied:
                    raise PermissionError('service closed')
                try:
                    value = is_authorized()
                except Exception:
                    denied = True
                    raise PermissionError('service permission unavailable') from None
                if asyncio.iscoroutine(value):
                    value.close()
                if value is not True:
                    denied = True
                    raise PermissionError('service permission unavailable')
                if self._closed:
                    denied = True
                    raise PermissionError('service closed')
            check()
            if only_if_due:
                due = await asyncio.to_thread(self.pages.pending, due_only=True)
                check()
                if not any(job['page'] == page_id for job in due):
                    return dict(status='idle', context='')
            page = self.registrations[page_id]
            local = await asyncio.to_thread(self.pages.draft, page_id, page.name)
            check()
            if local is not None:
                await asyncio.to_thread(self.pages.invalidate, local, 'refresh_pending')
                check()
            draft = await self.validator.check_sources(self.sources.bank, page_id, recheck=check)
            check()
            if draft is None:
                return dict(status='missing_evidence', context='')
            check()
            try:
                model = await self.engine.refresh_mental_model(self.sources.bank, page_id,
                    mode='full', request_context=self.request)
                check()
                written = self.sources.snapshot(model, revision=draft.revision)
                result = await self.sources.verify_page(self.pages, written, page.specs)
                check()
                return result
            except BaseException:
                await asyncio.to_thread(self.pages.invalidate, draft, 'refresh_unconfirmed')
                raise

    async def publish_for_maintenance(self, draft, maximum_tokens, key, capture, *, is_authorized):
        """Actual engine publication receipt for the async budget owner.

        Does not call Pages.verify or invalidate jobs. The maintenance owner
        performs the only local publication verification with its own ticket.
        Model calls are attributed through the startup's existing unique usage
        extension. maximum_tokens is also checked against the persisted model's
        per-generation output cap, not asserted as a hard total-token limit.
        """
        from .maintenance_usage import capture_engine_usage
        if type(maximum_tokens) is not int or maximum_tokens<=0 or not callable(is_authorized):
            raise ValueError('expected maintenance output cap and policy')
        async with self._lock:
            denied=False
            def current():
                nonlocal denied
                if self._closed or denied:return False
                try:value=is_authorized()
                except Exception:value=False
                if asyncio.iscoroutine(value):value.close();value=False
                denied=value is not True or self._closed
                return not denied
            if not current():raise PermissionError('maintenance publication unavailable')
            page=self.registrations.get(draft.page)
            if page is None or draft.name!=page.name or (draft.client,draft.project)!=(self.pages.ledger.scope.client,self.pages.ledger.scope.project):
                raise PermissionError('maintenance page binding mismatch')
            fresh=await self.validator.check_sources(self.sources.bank,page.page_id,
                recheck=lambda: None if current() else (_ for _ in ()).throw(PermissionError('permission changed')))
            if fresh!=draft:raise PermissionError('maintenance draft superseded')
            model=await self.sources.engine.get_mental_model(self.sources.bank,page.page_id,detail='full',request_context=self.sources.request)
            cap=model.get('max_tokens') if model else None
            if type(cap) is not int or not 0<cap<=maximum_tokens:
                raise ValueError('page output cap exceeds maintenance reservation')
            if not current():raise PermissionError('maintenance permission changed')
            with capture_engine_usage(capture):
                written=await self.engine.refresh_mental_model(self.sources.bank,page.page_id,mode='full',request_context=self.request)
                if not current():raise PermissionError('maintenance permission changed')
                snapshot=self.sources.snapshot(written,revision=draft.revision)
                return await self.sources.publication_receipt(snapshot,page.specs,recheck=current)

    async def step(self, *, is_authorized):
        """Refresh the first due registered page. No task starts implicitly."""
        if self._closed:
            raise PermissionError('service closed')
        pending = await asyncio.to_thread(self.pages.pending, due_only=True)
        if self._closed:
            raise PermissionError('service closed')
        for job in pending:
            if job['page'] in self.registrations:
                result = await self._refresh(job['page'], is_authorized=is_authorized, only_if_due=True)
                if result['status'] != 'idle':
                    return result
        return dict(status='idle', context='')

    async def replace_manifest(self, page):
        """Trusted host supplies freshly reviewed sources after a correction."""
        async with self._lock:
            if self._closed:
                raise PermissionError('service closed')
            if (type(page) is not ServicePage or page.page_id not in self.registrations or
                    page.name != self.registrations[page.page_id].name or
                    any((spec.bank_id, spec.scope) != (self.sources.bank, self.sources.scope) for spec in page.specs)):
                raise ValueError('replacement manifest scope mismatch')
            self.registrations = {**self.registrations, page.page_id:page}
            self.validator._service_pages = {**self.validator._service_pages,
                (self.sources.bank, page.page_id):(page,self.pages,self.sources)}

    def close(self):
        # Already-started engine I/O can finish. Its result cannot be delivered.
        self._closed = True
        self.validator._retired_service_pages = set(getattr(self.validator, '_retired_service_pages', ())) | {
            (self.sources.bank,page_id) for page_id in self.registrations}
