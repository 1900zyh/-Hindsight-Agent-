"""Explicit isolated maintenance composition. Import performs no I/O."""


async def create_worker(runtime):
    import asyncio
    from dataclasses import asdict
    import importlib.util
    import json
    from pathlib import Path
    from . import Claim, Ledger, Scope
    from .ledger import fingerprint, identifier
    from .hindsight import HindsightSources, SourceSpec
    from .dsh_storage import DshHostStorage
    from .async_maintenance import AsyncMaintenance
    from .maintenance_usage import MaintenanceUsageExtension
    from .service_integration import GuardedPageService, ServiceCandidateValidator, ServicePage
    from .maintenance_worker_permissions import MaintenanceWorkerBindings
    from memory_guard_worker import WorkerBindings
    from hindsight_api.models import RequestContext
    from hindsight_api.extensions.model_call import ModelCallRecorder
    from hindsight_api.tracing import get_span_recorder

    def need(ok, message):
        if not ok:
            raise ValueError(message)

    def absolute(value, *, directory=False):
        need(type(value) is str and Path(value).is_absolute(), 'explicit absolute startup path required')
        path = Path(value).resolve(strict=True)
        need(path.is_dir() if directory else path.is_file(), 'existing startup path required')
        return path

    def unique(pairs):
        row = {}
        for key,value in pairs:
            need(key not in row, 'duplicate startup member')
            row[key] = value
        return row

    options = json.loads(json.dumps(runtime.options, allow_nan=False))
    fields = {'root','ledger_home','engine_factory','engine_options','manifest','daily_limit','per_refresh','lease'}
    need(type(options) is dict and set(options) == fields, 'fixed maintenance options required')
    need(type(options['engine_options']) is dict, 'fixed engine options required')
    need(all(type(options[k]) is int and options[k] > 0 for k in ('daily_limit','per_refresh','lease')),
        'positive maintenance limits required')
    binding = json.loads(json.dumps(runtime.binding, allow_nan=False))
    need(type(binding) is dict and set(binding) == {'client','project','bank','scope_identity'} and
        binding['client'] == 'dsh', 'fixed DSH maintenance binding required')
    for value in binding.values():
        identifier(value)
    root = absolute(options['root'], directory=True)
    ledger_home = absolute(options['ledger_home'], directory=True)
    engine_path, manifest_path = absolute(options['engine_factory']), absolute(options['manifest'])
    engine_raw, manifest_raw = engine_path.read_bytes(), manifest_path.read_bytes()
    manifest = json.loads(manifest_raw, object_pairs_hook=unique,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite manifest')))
    need(type(manifest) is list and 0 < len(manifest) <= 100, 'bounded fixed page manifest required')
    scope = Scope('dsh', binding['project'])
    registrations = []
    for page in manifest:
        need(type(page) is dict and set(page) == {'page_id','name','sources'} and
            type(page['sources']) is list, 'fixed page source manifest required')
        specs = []
        for value in page['sources']:
            need(type(value) is dict and type(value.get('scope')) is dict and
                type(value.get('claim')) is dict, 'fixed reviewed source required')
            value = dict(value, scope=Scope(**value['scope']), claim=Claim(**value['claim']))
            spec = SourceSpec(**value)
            need(spec.scope == scope and spec.bank_id == binding['bank'], 'maintenance source scope mismatch')
            specs.append(spec)
        registrations.append(ServicePage(page['page_id'],page['name'],tuple(specs)))
    registrations = tuple(registrations)
    need(len({p.page_id for p in registrations}) == len(registrations), 'duplicate maintenance page')
    permissions = runtime.permissions
    permission_pin = permissions.current, permissions.recheck_parent
    need(permissions.active is True and all(callable(f) for f in permission_pin), 'current parent required')
    closed = False

    def current():
        try:
            return (not closed and runtime.permissions is permissions and permissions.active is True and
                (permissions.current,permissions.recheck_parent) == permission_pin and runtime.binding == binding and
                engine_path.read_bytes() == engine_raw and manifest_path.read_bytes() == manifest_raw)
        except Exception:
            return False

    need(current(), 'maintenance startup changed')
    ledger = Ledger(ledger_home,scope)
    identity = dict(format='isolated-dsh-maintenance-factory-v1',binding=binding,root=str(root),
        ledger_home=str(ledger_home),ledger=str(ledger.path.resolve()),
        engine_factory=str(engine_path),engine_digest=fingerprint(engine_raw.hex()),
        engine_options_digest=fingerprint(options['engine_options']),manifest=str(manifest_path),
        manifest_digest=fingerprint(manifest_raw.hex()),daily_limit=options['daily_limit'],
        per_refresh=options['per_refresh'],lease=options['lease'])
    pin_path = root/'maintenance-factory-binding.json'
    if pin_path.exists():
        need(json.loads(pin_path.read_bytes()) == identity, 'restart maintenance binding changed')
    else:
        with pin_path.open('x',encoding='utf8') as stream:
            json.dump(identity,stream,ensure_ascii=False)
    validator = ServiceCandidateValidator({})
    spec = importlib.util.spec_from_file_location('_owned_maintenance_engine_factory',engine_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    writer = reader = service = None
    close_writer = close_reader = close_service = None
    close_work = None

    async def close_resources():
        try:
            if close_service is not None:
                close_service()
        finally:
            try:
                if close_writer is not None:
                    await close_writer()
            finally:
                if close_reader is not None:
                    await close_reader()

    async def close():
        nonlocal closed, close_work
        closed = True
        if close_work is None:
            async def cleanup():
                cleanup_confirmed = False
                try:
                    await close_resources()
                    cleanup_confirmed = True
                finally:
                    with (root/'maintenance-factory-close.json').open('w',encoding='utf8') as stream:
                        json.dump(dict(closed=cleanup_confirmed,binding=binding,binding_digest=fingerprint(identity),
                            revision=ledger.revision,production_installed=False),stream,ensure_ascii=False)
            close_work = asyncio.create_task(cleanup())
        try:
            await asyncio.shield(close_work)
        except asyncio.CancelledError:
            while not close_work.done():
                try:
                    await asyncio.shield(close_work)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not close_work.cancelled():
                close_work.exception()
            raise

    try:
        engines = await module.create_engines(options['engine_options'],validator=validator)
        need(type(engines) is tuple and len(engines) == 2, 'expected dedicated writer and reader')
        writer, reader = engines
        close_writer = getattr(writer,'close',None)
        close_reader = getattr(reader,'close',None)
        need(callable(close_writer) and callable(close_reader), 'owned engine cleanup required')
        need(current() and writer is not reader and writer._initialized is True and reader._initialized is True and
            writer._operation_validator is validator and reader._operation_validator is None and
            type(writer._model_call_extension) is MaintenanceUsageExtension and reader._model_call_extension is None,
            'maintenance engines must preserve validator and sole usage extension')
        recorder = writer._model_call_recorder
        need(type(recorder) is ModelCallRecorder and recorder.extension is writer._model_call_extension and
            [r for r in get_span_recorder()._recorders if isinstance(r,ModelCallRecorder)] == [recorder],
            'expected one dedicated maintenance usage recorder')
        request = RequestContext(internal=True)
        sources = HindsightSources(reader,request,scope,binding['bank'])
        # This storage supplies the existing worker scope identity only. The
        # dedicated parent channel must authorize maintenance operations alone.
        storage = DshHostStorage(ledger,sources,bank_id=binding['bank'],scope_identity=binding['scope_identity'],
            is_authorized=lambda admission: False)
        from .pages import Pages
        pages = Pages(ledger)
        for page in registrations:
            pages.register(page.page_id,[s.claim for s in page.specs])
        service = GuardedPageService(engine=writer,validator=validator,pages=pages,sources=sources,
            request_context=request,registrations=registrations)
        close_service = service.close
        worker = AsyncMaintenance(ledger,bank_id=binding['bank'],daily_limit=options['daily_limit'],
            per_refresh=options['per_refresh'],lease=options['lease'],
            page_names={p.page_id:p.name for p in registrations})
        maintenance = MaintenanceWorkerBindings(worker,service,current)
        need(current() and maintenance.current(), 'maintenance binding changed during startup')
        return WorkerBindings(storage,close=close,maintenance=maintenance)
    except BaseException:
        closed = True
        await close_resources()
        raise
