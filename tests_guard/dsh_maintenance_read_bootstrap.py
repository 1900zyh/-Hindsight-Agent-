"""Independent ordinary read process for the maintenance SDK fixture."""
async def create_worker(runtime):
    import json,os,sys
    from dataclasses import asdict
    from pathlib import Path
    repository=Path(runtime.options['repository']).resolve(strict=True);sys.path.insert(0,str(repository))
    from tests_guard.dsh_isolated_engine_fixture import create_engine
    from memory_guard import Claim,Ledger,Scope
    from memory_guard.hindsight import HindsightSources,SourceSpec
    from memory_guard.dsh_storage import DshHostStorage
    from memory_guard.dsh_reads import DshHostReads
    from memory_guard.host_reader import VerifiedHostReader,CorrectionProgressRequest
    from memory_guard.service_integration import ServicePage
    from memory_guard_worker import WorkerBindings
    from hindsight_api.models import RequestContext
    source=runtime.options;root=Path(source['root']);home=Path(source['gateway_home']);home.mkdir(exist_ok=True)
    settings=json.loads(Path(source['settings_file']).read_text(encoding='utf8'))
    engine=await create_engine(dict(settings=settings))
    scope=Scope('dsh',runtime.binding['project']);ledger=Ledger(source['ledger_home'],scope)
    sources=HindsightSources(engine,RequestContext(internal=True),scope,runtime.binding['bank'])
    registration=json.loads(Path(source['manifest_file']).read_text(encoding='utf8'))[0]
    values=registration['sources']
    specs=tuple(SourceSpec(**dict(v,scope=Scope(**v['scope']),claim=Claim(**v['claim']))) for v in values)
    canonical_pages=(ServicePage(registration['page_id'],registration['name'],specs),)
    storage=DshHostStorage(ledger,sources,bank_id=runtime.binding['bank'],scope_identity=runtime.binding['scope_identity'],
        is_authorized=lambda admission:runtime.permissions.current())
    dispatch=storage.dispatch;storage_trace=[]
    async def traced(operation,payload,*,recheck):
        result=await dispatch(operation,payload,recheck=recheck)
        storage_trace.append(dict(operation=operation,status=result.get('status'),stored=result.get('stored'),trace_mode=result.get('trace_mode')))
        (root/'original-storage-trace.json').write_text(json.dumps(storage_trace),encoding='utf8')
        return result
    storage.dispatch=traced
    def selected(query):
        if query=='查看当前更正进度':return CorrectionProgressRequest(scope=scope,branch='',event_id=source['progress_event'])
    def create_reads(channel):
        return DshHostReads(ledger,sources,reader_factory=lambda:VerifiedHostReader(ledger,sources,specs,correction_lookup=selected,correction_service_pages=canonical_pages),
            home=home,is_authorized=runtime.permissions.read_current)
    async def close():
        await engine.close()
        (root/'normal-read-close.json').write_text(json.dumps(dict(pid=os.getpid(),closed=True,revision=ledger.revision)))
    return WorkerBindings(storage,create_reads=create_reads,close=close)
