"""Explicit synthetic application worker owning real engine/storage per process."""
import asyncio
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

CONFIG=json.loads(Path(sys.argv[1]).read_text(encoding='utf8'))
sys.path.insert(0,CONFIG['repository'])
os.environ.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei',HINDSIGHT_API_RERANKER_PROVIDER='rrf',
    HINDSIGHT_API_MIGRATION_CONCURRENCY='1',HINDSIGHT_API_MIGRATION_ISOLATION='false',
    HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false',HINDSIGHT_API_LLM_MAX_RETRIES='0',
    HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false',HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
    HINDSIGHT_API_LLM_TRACE_DETAIL='metadata',PYTHON_DOTENV_DISABLED='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
from memory_guard import Ledger,Scope,Claim
from memory_guard.codex_storage import CodexHostStorage
from memory_guard.codex_recovery import fold_codex_original
from memory_guard.codex_transcript_reader import CodexTranscriptReader
from memory_guard.dsh_storage import UserRevision
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import VerifiedHostReader
from tests_guard.pg_reprocess import FixtureReplies,FixtureVectors
from tests_guard.pg_fixture import restrict_network
from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
from hindsight_api.engine.memory_engine import MemoryEngine
from hindsight_api.engine.task_backend import SyncTaskBackend
from hindsight_api.models import RequestContext
from hindsight_api import __version__

output=sys.stdout
def emit(value):output.write(json.dumps(value,ensure_ascii=False)+'\n');output.flush()
async def main():
    data=CONFIG;root=Path(data['home']);allowed=data['allowed'];binding=data['binding'];settings=data['settings']
    restrict_network(settings['port'])
    engine=MemoryEngine(db_url='postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings),
        memory_llm_provider='none',skip_llm_verification=True,cross_encoder=RRFPassthroughCrossEncoder(),
        embeddings=FixtureVectors(),task_backend=SyncTaskBackend(),query_analyzer=SimpleNamespace(load=lambda:None),pool_min_size=1,pool_max_size=3)
    script=FixtureReplies();script.lines=['之前driver版本记错了，正确是7。']
    engine._llm_config=engine._retain_llm_config=engine._consolidation_llm_config=script
    storage=reader=None;trace=[];folds=[];registered=None
    sys.stdout=sys.stderr
    try:
        await engine.initialize()
        assert __version__=='1.4.1'
        ledger=Ledger(root/'guard',Scope('codex',binding['project']),create=True)
        sources=HindsightSources(engine,RequestContext(internal=True),ledger.scope,binding['bank'])
        def review(turn,admission):return UserRevision(Claim('driver','version'),'7','correct',1) if turn.text==script.lines[0] else None
        storage=CodexHostStorage(ledger,sources,bank_id=binding['bank'],scope_identity=binding['scopeStamp'],cwd=data['work'],
            is_authorized=lambda admission:allowed and data['phase']!='withheld',review_correction=review)
        if data.get('loseCommittedReceipt') and data['phase']=='recover':
            retain=storage.writer.retain
            async def lost(turn,*,recheck):
                result=await retain(turn,recheck=recheck)
                assert result['status']=='retained'
                raise RuntimeError('Explicit fixture loss after engine commit')
            storage.writer.retain=lost
        if data.get('trustedSession'):
            reader=CodexTranscriptReader(root/'codex/sessions',data['work'])
            registered=reader.register(data['trustedSession']['session_id'],data['trustedSession']['transcript_path'])
        emit(dict(type='ready',pid=os.getpid(),phase=data['phase'],initialized=True))
        while raw:=await asyncio.to_thread(sys.stdin.buffer.readline):
            frame=json.loads(raw);op=frame['operation'];payload=frame.get('payload',{})
            if op=='shutdown':break
            try:
                if op=='readTranscript':
                    assert allowed and data['trustedSession'] and payload['sessionId']==data['trustedSession']['session_id']
                    result=reader.read(registered)
                elif op=='foldTranscript':result=fold_codex_original(payload['rows'],**payload['expected']);folds.append(result)
                elif op=='current':result=ledger.resolve(Claim('driver','version'))
                elif op=='evidence':
                    assert allowed
                    verified=VerifiedHostReader(ledger,sources,[])
                    result=await verified.request('codex',binding['project'],'context',payload['query'],'')
                    assert (await verified.request('codex',binding['project'],'revision','',''))['revision']==result['revision']
                else:
                    result=await storage.dispatch(op,payload,recheck=lambda:allowed)
                    assert storage.check_delivery(op,payload,result,recheck=lambda:allowed)
                trace.append(dict(operation=op,status=result.get('status') if isinstance(result,dict) else None))
                emit(dict(id=frame['id'],result=result))
            except Exception as error:
                trace.append(dict(operation=op,error=type(error).__name__))
                emit(dict(id=frame['id'],failed=True))
    finally:
        if reader:reader.close()
        final=dict(pid=os.getpid(),phase=data['phase'],extraction_calls=script.calls,operations=trace,folds=folds,
            engineVersion=__version__,engineType=type(engine).__name__,
            ledger=ledger.resolve(Claim('driver','version')) if storage else None,
            outbox=storage.outbox.status() if storage else None,engineInitialized=engine._initialized)
        if storage:storage.close()
        await engine.close()
        final['engineClosed']=True
        (root/(data['phase']+'-worker-result.json')).write_text(json.dumps(final,ensure_ascii=False,indent=2),encoding='utf8')
        emit(dict(type='closed',pid=os.getpid(),engineClosed=True))
asyncio.run(main())
