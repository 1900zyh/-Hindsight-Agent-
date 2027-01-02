"""One explicitly requested maintenance step on the private worker channel.

The startup owns every page, engine, budget and callback. This adapter neither
starts a loop nor accepts a target from the caller. Parent permission remains
request-scoped and cooperative across independent processes.
"""
import asyncio
from dataclasses import asdict, dataclass, field
import inspect

from .async_maintenance import AsyncMaintenance
from .ledger import encode,fingerprint


def _literal(callback):
    value = callback()
    if inspect.isawaitable(value):
        if inspect.iscoroutine(value):
            value.close()
        return False
    return value is True


def _path_identity(path):
    state=path.stat()
    return path.resolve(),state.st_dev,state.st_ino


def _receipt_state(binding):
    ledger=binding.worker.db
    with ledger.connect()as db:
        day=int(ledger.clock()//86400)
        public=dict(revision=ledger._revision(db),
            pending=sum(row['page']in binding.worker._page_names for row in db.execute("SELECT page FROM jobs WHERE state='pending'")),
            usage=dict(db.execute('''SELECT coalesce(sum(tokens),0)AS charged,count(*)AS requests,
                coalesce(sum(1-settled),0)AS uncertain FROM usage WHERE day=?''',(day,)).fetchone()))
        state=fingerprint([day,public,
            [tuple(row)for row in db.execute('SELECT * FROM pages ORDER BY page')],
            [tuple(row)for row in db.execute('SELECT * FROM jobs ORDER BY page,rev')],
            [tuple(row)for row in db.execute('SELECT * FROM usage ORDER BY day,job')],
            [tuple(row)for row in db.execute('SELECT * FROM worker ORDER BY slot')],
            [tuple(row)for row in db.execute('SELECT * FROM bindings ORDER BY page,claim')],
            [tuple(row)for row in db.execute('SELECT * FROM source_holds ORDER BY source')],
            [tuple(row)for row in db.execute("SELECT rev,blocked(json_extract(payload,'$.turn_ref'))FROM events ORDER BY rev")]])
        return state,public


class _MaintenanceResponse(dict):
    """Private confirmation stays outside the serialized result fields."""
    def __init__(self,binding,status):
        self.state,values=_receipt_state(binding)
        values=dict(status=status,**values)
        super().__init__(values)
        self.binding=binding
        self.content=encode(values)


def check_maintenance_response(binding,result):
    try:
        return (type(binding)is MaintenanceWorkerBindings and type(result)is _MaintenanceResponse and
            result.binding is binding and MaintenanceWorkerBindings.authorized(binding) and
            result.content==encode(dict(result)) and result.state==_receipt_state(binding)[0] and
            MaintenanceWorkerBindings.current(binding))
    except Exception:
        return False


@dataclass(frozen=True)
class MaintenanceWorkerBindings:
    """A fixed canonical page service and the existing single-bank worker."""
    worker: object
    service: object
    is_current: object
    _pin: tuple = field(init=False, repr=False)
    _methods: tuple = field(init=False, repr=False)

    def __post_init__(self):
        from .service_integration import GuardedPageService
        if (type(self.worker) is not AsyncMaintenance or type(self.service) is not GuardedPageService or
                not callable(self.is_current) or self.worker.db is not self.service.pages.ledger or
                self.worker.bank != self.service.sources.bank or
                self.worker._semantic_host is not None or self.worker._registered_semantic_host is not None or
                self.worker._page_names is None or dict(self.worker._page_names) !=
                {p.page_id:p.name for p in self.service.registrations.values()}):
            raise TypeError('expected one fixed canonical maintenance composition')
        object.__setattr__(self, '_pin', self._identity())
        object.__setattr__(self, '_methods', (self.current,self.authorized))

    def _identity(self):
        worker, service = self.worker, self.service
        ledger, sources, validator = worker.db, service.sources, service.validator
        pages = tuple(sorted(service.registrations))
        return (
            id(worker), id(service), id(self.is_current),
            id(ledger), _path_identity(ledger.path), _path_identity(ledger.directory), ledger.scope, ledger.clock, ledger.connect,
            tuple(getattr(ledger,n)for n in('_resolve','_revision','_events','_validate','excluded_source')),
            id(worker.pages), worker.pages.ledger is ledger,
            worker.bank, worker.daily, worker.maximum, worker.lease,
            id(worker._page_names), encode(dict(worker._page_names)), worker._active_pages,
            worker._semantic_host, worker._registered_semantic_host,
            tuple(getattr(worker,n) for n in
                ('step','usage','paused','_check','_settle','_scope','_ordered','_request_lock')),
            tuple(getattr(worker.pages,n) for n in ('pending','draft','verify','reconcile','draft_with_facts',
                '_project','_keys','_scheduled','statement','current','invalidate')),
            service._closed, id(service._lock), id(service.engine), id(service.request),
            service.engine._initialized, id(service.engine._model_call_extension),
            id(service.engine._model_call_recorder),
            id(service.engine._model_call_recorder.extension),
            service.engine._model_call_recorder.record_llm_call,
            service.engine._model_call_extension.record,service.engine._model_call_extension.record_operation,
            service.engine.refresh_mental_model, service.engine.close,
            id(service.pages), service.pages.ledger is ledger,
            tuple(getattr(service.pages,n)for n in('pending','draft','verify','reconcile','draft_with_facts',
                '_project','_keys','_scheduled','statement','current','invalidate')),
            tuple(getattr(service,n) for n in ('publish_for_maintenance','close','replace_manifest')),
            id(sources), sources.scope, sources.bank, id(sources.engine), id(sources.request),
            sources.engine._initialized, sources.engine.get_document, sources.engine.get_memory_unit,
            sources.engine.list_memory_units, sources.engine.get_mental_model, sources.engine.close,
            sources.timeout, sources.bank_generation, sources.publication_receipt, sources.resolve,
            tuple(getattr(sources,n)for n in('snapshot','_originals','_original','_unit','_trace','_readback',
                '_references','_metadata','_validate_unit','_matches')),
            id(validator), service.engine._operation_validator is validator, validator.check_sources,
            validator.validate_mental_model_candidate,
            id(service.registrations), encode([asdict(service.registrations[p]) for p in pages]),
            id(getattr(validator,'_service_pages',None)),
            tuple((p, tuple(id(v) for v in validator._service_pages[(sources.bank,p)]),
                id(validator._guard_bindings[(sources.bank,p)]),
                (sources.bank,p) in getattr(validator,'_retired_service_pages',())) for p in pages),
        )

    def current(self):
        try:
            return ((self.current,self.authorized) == self._methods and
                not self.service._closed and MaintenanceWorkerBindings._identity(self) == self._pin)
        except Exception:
            return False

    def authorized(self):
        try:
            return (MaintenanceWorkerBindings.current(self) and _literal(self.is_current) and
                MaintenanceWorkerBindings.current(self))
        except Exception:
            return False


async def dispatch_maintenance_call(runtime, binding, payload, *, timeout=10):
    """Run at most one due registered page with the current parent request.

    Cancellation joins the actual async publication and its billing cleanup.
    An uncooperative external provider may have committed before cancellation.
    Unknown usage keeps the existing reservation and pause.
    """
    if (type(binding) is not MaintenanceWorkerBindings or type(payload) is not dict or
            set(payload) != {'operation','input'} or payload['operation'] != 'step' or
            type(payload['input']) is not dict or payload['input'] or
            type(timeout) not in (int,float) or not 0 < timeout <= 60 or
            asyncio.get_running_loop() is not runtime.loop):
        raise ValueError('expected an exact empty-input maintenance step')
    permissions = runtime.permissions
    permission_pin = permissions.current, permissions.recheck_parent
    active, denied = True, False

    def current():
        nonlocal denied
        if not active or denied:
            return False
        try:
            valid = (runtime.permissions is permissions and
                (permissions.current,permissions.recheck_parent) == permission_pin and
                MaintenanceWorkerBindings.authorized(binding) and _literal(permissions.current) and
                MaintenanceWorkerBindings.current(binding) and
                runtime.permissions is permissions and
                (permissions.current,permissions.recheck_parent) == permission_pin and
                _literal(permissions.current) and MaintenanceWorkerBindings.current(binding) and
                runtime.permissions is permissions and
                (permissions.current,permissions.recheck_parent) == permission_pin)
        except Exception:
            valid = False
        if not valid:
            denied = True
        return valid is True

    async def fresh():
        nonlocal denied
        if not current():
            raise PermissionError('current maintenance parent unavailable')
        try:
            allowed = await asyncio.wait_for(permission_pin[1](), timeout)
        except asyncio.CancelledError:
            denied = True
            raise
        except Exception:
            allowed = False
        if allowed is not True:
            denied = True
        if not current():
            raise PermissionError('maintenance parent permission changed')

    async def publish(draft, cap, key, capture):
        await fresh()
        result = await binding.service.publish_for_maintenance(
            draft,cap,key,capture,is_authorized=current)
        await fresh()
        return result

    async def invoke():
        await fresh()
        status = await binding.worker.step(publish,is_authorized=current)
        await fresh()
        result = _MaintenanceResponse(binding,status)
        await fresh()
        if not check_maintenance_response(binding,result):
            raise PermissionError('maintenance result changed before delivery')
        return result

    work = asyncio.create_task(invoke(), name='GuardRequestedMaintenance')
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        active, denied = False, True
        work.cancel()
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not work.cancelled():
            try:
                work.result()
            except Exception:
                pass
        raise
    finally:
        active = False
