"""Async single-bank reservation around existing Ledger jobs and page guards.

No scheduler thread, engine construction or model client. The trusted owner
invokes step and supplies a bounded async publication and actual usage source.
The independent request lock spans await, ledger write transactions do not.
"""
import asyncio
import math
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
import inspect
from types import MappingProxyType
import uuid

from .ledger import fingerprint, identifier
from .maintenance import Maintenance,CrossProjectPublication


@dataclass
class UsageCapture:
    """One reservation's numerical call receipts, including failed attempts.

    count=0 is accepted only when mark_no_calls() is attested by the owned
    execution adapter. A missing or malformed receipt never becomes free usage.
    """
    ticket: str
    bank: str
    calls: dict = field(default_factory=dict)
    invalid: bool = False
    no_calls: bool = False
    closed: bool = False
    on_late: object = field(default=None,repr=False)

    def reject_late(self):
        self.invalid=True
        if callable(self.on_late):self.on_late()

    def record(self, *, call_id, bank, input_tokens, output_tokens, thoughts_tokens=0, cached_tokens=0):
        if self.closed:
            self.reject_late()
            return
        numbers = (input_tokens, output_tokens, thoughts_tokens, cached_tokens)
        if (bank != self.bank or not isinstance(call_id,str) or not call_id or
                any(type(n) is not int or not 0 <= n < 2**63 for n in numbers) or
                cached_tokens > input_tokens):
            self.invalid = True
            return
        value = tuple(numbers)
        if call_id in self.calls and self.calls[call_id] != value:
            self.invalid = True
        self.calls[call_id] = value

    def mark_no_calls(self):
        self.no_calls = True

    def total(self):
        if self.invalid or not self.calls and not self.no_calls:
            raise ValueError('unverified async refresh usage')
        # Cached prompt tokens are a subset. Thoughts can be billed separately.
        total = sum(i+o+t for i,o,t,_c in self.calls.values())
        if total >= 2**63:
            raise ValueError('async usage exceeds storage range')
        return total


class AsyncMaintenance(Maintenance):
    """Single async publication using the existing persistent usage reservation.

    publish(draft, cap, key, capture) returns (written, independent_readback).
    The callback owns engine-level generation deadlines and pre-call limits.
    Its adapter must record all generation attempts, including rejected drafts.
    An external write can finish after a correction. The final local guard will
    reject it and preserve the newer pending job, without asserting rollback.
    """
    def __init__(self, ledger, *, bank_id, daily_limit, per_refresh, lease=300, active_pages=None, page_names=None,semantic_host=None):
        if semantic_host is not None:
            from .semantic_pages import SemanticPageHost
            if type(semantic_host) is not SemanticPageHost or semantic_host.ledger is not ledger or semantic_host.sources.bank!=bank_id:
                raise ValueError('expected same-bank fixed semantic maintenance host')
            semantic_host.check()
            names={p.page_id:p.name for p in semantic_host.registrations.values()}
            if page_names is not None and page_names!=names:raise ValueError('semantic maintenance registration differs')
            page_names=names
        self._semantic_host=self._registered_semantic_host=semantic_host
        if page_names is not None:
            if (type(page_names) is not dict or not page_names or
                    any(type(name) is not str or not name.strip() or len(name)>256 or '\x00' in name
                        for name in page_names.values())):
                raise ValueError('expected fixed registered page names')
            page_names={identifier(page):name for page,name in page_names.items()}
        self._page_names=None if page_names is None else MappingProxyType(page_names)
        super().__init__(ledger,daily_limit=daily_limit,per_refresh=per_refresh,lease=lease,active_pages=active_pages)
        self.bank = identifier(bank_id)
        with self.db.connect(write=True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS async_maintenance_identity(binding TEXT PRIMARY KEY)')
            binding = fingerprint([ledger.scope.client,ledger.scope.project,self.bank])
            rows = list(db.execute('SELECT binding FROM async_maintenance_identity'))
            if rows and [row[0] for row in rows] != [binding]:
                raise ValueError('async bank binding changed')
            if not rows:
                db.execute('INSERT INTO async_maintenance_identity VALUES(?)',(binding,))

    async def step(self, publish, *, name='项目状态', is_authorized):
        if not callable(publish) or not callable(is_authorized):
            raise TypeError('expected owned asynchronous publisher and live policy')
        denied = False
        def current():
            nonlocal denied
            if denied:
                return False
            try:
                value = is_authorized()
                if inspect.isawaitable(value):
                    if inspect.iscoroutine(value):value.close()
                    value = False
                denied = value is not True
            except Exception:
                denied = True
            return not denied
        if not current():return 'unauthorized'
        if self.paused():return 'paused'
        semantic=self._semantic_host
        if semantic is not self._registered_semantic_host:raise PermissionError('semantic maintenance host replaced')
        if semantic is not None:
            semantic.check()
            if semantic.ledger is not self.db or semantic.sources.bank!=self.bank:raise PermissionError('semantic maintenance binding changed')
            await semantic.reconcile_maintenance()
            if not current():return 'unauthorized'
        jobs = self._ordered(self.pages.pending(due_only=True))
        if self._page_names is not None:
            jobs=[job for job in jobs if job['page'] in self._page_names]
        for job in jobs:
            draft = self.pages.draft(job['page'],self._page_names[job['page']] if self._page_names is not None else name)
            if draft is not None:break
        else:return 'missing_evidence' if jobs else 'idle'
        if not current():return 'unauthorized'
        with ExitStack() as resources:
            with self.db.connect(write=True) as db:
                now = self.db.clock();day = int(now//86400)
                if db.execute('SELECT 1 FROM worker WHERE slot=1 AND expires>?',(now,)).fetchone():return 'busy'
                if reason := self._check(db,draft,job):return reason
                charged = db.execute('SELECT coalesce(sum(tokens),0) FROM usage WHERE day=?',(day,)).fetchone()[0]
                if charged+self.maximum > self.daily:return 'deferred'
                if not self._request_lock(resources):return 'busy'
                if not current():return 'unauthorized'
                ticket = uuid.uuid4().hex
                db.execute('INSERT OR REPLACE INTO worker VALUES(1,?,?)',(ticket,now+self.lease))
                db.execute('INSERT INTO usage VALUES(?,?,?,0)',(day,ticket,self.maximum))
                db.execute("UPDATE pages SET status='stale' WHERE page=?",(draft.page,))
                if semantic is not None:semantic.begin_maintenance(db,draft,ticket,day)
            capture = UsageCapture(ticket,self.bank)
            loop=asyncio.get_running_loop()
            def late_usage():
                # Called by the numerical recorder. Queue storage work off the
                # synchronous engine record hook, preserving its no-I/O rule.
                if semantic is not None:semantic.quarantine_maintenance(draft.page)
                loop.call_soon_threadsafe(quarantine_late)
            def quarantine_late():
                self._stop('late_usage')
                with self.db.connect(write=True) as db:
                    db.execute('UPDATE usage SET tokens=max(tokens,?),settled=0 WHERE day=? AND job=?',
                        (self.maximum,day,ticket))
                self.pages.invalidate(draft,'late_usage')
                if semantic is not None:semantic.invalidate_maintenance(draft,ticket,'late_usage')
            capture.on_late=late_usage
            key = fingerprint([draft.client,draft.project,draft.page,job['rev'],draft.content,draft.references])
            result = 'interrupted';settled = False;scope_incident=False
            try:
                response = publish(draft,self.maximum,key,capture)
                if not inspect.isawaitable(response):raise TypeError('expected async refresh')
                publication = await response
                if not isinstance(publication,tuple) or len(publication) not in (2,3):
                    raise ValueError('expected actual publication snapshots')
                written,readback = publication[:2]
                rechecked=publication[2] if len(publication)==3 else ()
                capture.closed = True
                try:tokens = capture.total()
                except ValueError:
                    self._stop('unverified_usage')
                    # Preserve an independently observed foreign publication
                    # even when its provider never returned usable usage.
                    self._scope(draft,written,readback)
                    raise
                # Scope errors must not hide charged usage, including foreign readback.
                settled = True
                self._scope(draft,written,readback,usage=(day,ticket,tokens))
                if not current():result='unauthorized';return result
                with self.db.connect() as db:
                    if reason := self._check(db,draft,job,ticket=ticket):result=reason;return result
                if semantic is None:
                    result = self.pages.verify(written,readback,ticket=ticket,rechecked=rechecked)
                else:
                    if self._semantic_host is not semantic:raise PermissionError('semantic maintenance host changed')
                    result=await semantic.finalize_maintenance(draft,written,readback,ticket=ticket,is_authorized=current)
                return result
            except BaseException as error:
                result = type(error).__name__
                scope_incident=isinstance(error,CrossProjectPublication)
                raise
            finally:
                capture.closed = True
                # Failed/aborted requests are billable too. Unknown usage retains
                # the full reservation and pauses further model work for review.
                if not settled:
                    try:tokens = capture.total()
                    except ValueError:self._stop('wrong_scope' if scope_incident else 'unverified_usage')
                    else:
                        try:self._settle(day,ticket,tokens)
                        except ValueError:pass  # _settle charged and latched over_budget.
                with self.db.connect(write=True) as db:
                    if result not in ('verified','semantic_verified'):
                        db.execute("UPDATE pages SET status='stale' WHERE page=?",(draft.page,))
                        db.execute("UPDATE jobs SET state='pending',reason=?,due=min(due,?) WHERE page=? "
                            "AND rev=(SELECT max(rev) FROM jobs WHERE page=?)",(result,self.db.clock(),draft.page,draft.page))
                    db.execute('DELETE FROM worker WHERE slot=1 AND ticket=?',(ticket,))
                if semantic is not None and result!='semantic_verified':semantic.invalidate_maintenance(draft,ticket,result)


class AsyncMaintenanceLoop:
    """Explicitly started owner task with one coalescing wake flag.

    The caller still owns all ledger inputs and immediate correction writes.
    Wake is a scheduling hint, never a new authorization. close cancels and
    joins this owned task, relying on the publisher's cooperative cancellation.
    """
    def __init__(self,worker,publish,*,is_authorized,name='项目状态',interval_seconds=30,
                 refresh_timeout=120,on_result=lambda result:None):
        if (type(worker) is not AsyncMaintenance or not callable(publish) or not callable(is_authorized) or
                not callable(on_result) or any(type(n) not in (int,float) or not math.isfinite(n) or n<=0
                for n in (interval_seconds,refresh_timeout))):
            raise ValueError('expected explicit maintenance loop owner and limits')
        self.worker,self.publish,self.authorize=worker,publish,is_authorized
        self.name,self.interval,self.timeout=name,interval_seconds,refresh_timeout
        self.on_result=on_result;self.wake=asyncio.Event();self.task=None;self.closed=False

    def start(self):
        if self.closed or self.task is not None:raise RuntimeError('maintenance loop already started or closed')
        self.task=asyncio.create_task(self._run(),name='GuardAsyncMaintenance')
        return self.task

    def notify(self):
        if not self.closed:self.wake.set()

    async def _run(self):
        while not self.closed:
            self.wake.clear()
            try:
                async with asyncio.timeout(self.timeout):
                    result=await self.worker.step(self.publish,name=self.name,is_authorized=self.authorize)
            except asyncio.CancelledError:raise
            except Exception as error:
                result=type(error).__name__
            callback=self.on_result(result)
            if inspect.isawaitable(callback):
                if inspect.iscoroutine(callback):callback.close()
                raise TypeError('expected synchronous bounded result observer')
            if self.closed:break
            if result in ('verified','semantic_verified') or self.wake.is_set():
                # Drain distinct ready pages without waiting a polling interval.
                # A failed or budget-deferred page still waits for a new wake.
                await asyncio.sleep(0)
                continue
            try:await asyncio.wait_for(self.wake.wait(),self.interval)
            except TimeoutError:pass

    async def close(self):
        if self.task is asyncio.current_task():
            self.closed=True;self.wake.set()
            return
        if not self.closed:
            self.closed=True;self.wake.set()
            if self.task is not None:self.task.cancel()
        if self.task is not None:
            # Every concurrent closer waits for the same owned cleanup. A
            # second close must not interrupt a publisher's cancellation finally.
            await asyncio.shield(asyncio.gather(self.task,return_exceptions=True))
