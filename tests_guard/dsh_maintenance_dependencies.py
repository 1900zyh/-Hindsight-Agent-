"""Synthetic providers around dedicated real maintenance engines."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

async def create_engines(options, *, validator):
    from tests_guard.pg_fixture import restrict_network
    from tests_guard.pg_reprocess import FixtureReplies,FixtureVectors
    from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
    from hindsight_api.engine.memory_engine import MemoryEngine
    from hindsight_api.engine.task_backend import SyncTaskBackend
    from hindsight_api.engine.response_models import ReflectResult
    from hindsight_api.tracing import get_span_recorder
    from hindsight_api.operation_runs import timed_operation
    from hindsight_api.schema_context import _current_bank_id
    from hindsight_api.engine.llm_trace import add_provider_input_tokens
    from memory_guard import Ledger,Scope
    from memory_guard.pages import Pages
    settings=options['settings'];restrict_network(settings['port'])
    root=Path(options['root']);audit=root/'maintenance-provider.json'
    state=dict(pid=os.getpid(),refreshes=0,scripted_generation_events=0,vector_inputs=0,closed=False,real_model_calls=0)
    def save():audit.write_text(json.dumps(state,ensure_ascii=False),encoding='utf8')
    def construct(extension='',operation_validator=None):
        with patch.dict(os.environ,{'HINDSIGHT_API_MODEL_CALL_EXTENSION':extension}):
            engine=MemoryEngine(db_url='postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings),
                memory_llm_provider='none',skip_llm_verification=True,operation_validator=operation_validator,
                cross_encoder=RRFPassthroughCrossEncoder(),embeddings=FixtureVectors(),
                task_backend=SyncTaskBackend(),query_analyzer=SimpleNamespace(load=lambda:None),pool_min_size=1,pool_max_size=3)
        engine._llm_config=engine._retain_llm_config=engine._consolidation_llm_config=FixtureReplies()
        return engine
    writer=construct('memory_guard.maintenance_usage:MaintenanceUsageExtension',validator)
    reader=construct()
    try:
        await writer.initialize();await reader.initialize()
        ledger=Ledger(options['ledger_home'],Scope('dsh',options['project']))
        pages=Pages(ledger)
        async def reflect(**kwargs):
            draft=pages.draft(options['page_id'],options['page_name']);assert draft is not None
            state['refreshes']+=1;state['scripted_generation_events']+=1;save()
            token=_current_bank_id.set(options['bank'])
            try:
                with timed_operation('reflect',options['bank']):
                    get_span_recorder().record_llm_call(provider='scripted',model='fixture',scope='reflect',messages=[],response_content=None,
                        input_tokens=2,output_tokens=1,cached_tokens=0,thoughts_tokens=0,duration=.001)
            finally:_current_bank_id.reset(token)
            manifest=json.loads(Path(options['manifest']).read_text(encoding='utf8'))
            spec=manifest[0]['sources'][0]
            line=' / '.join(v for v in spec['claim'].values() if v)+' = '+spec['value']
            return ReflectResult(text=draft.content,based_on={'world':[{'id':spec['fact_id'],'text':line}]})
        writer.reflect_async=reflect
        encode=writer.embeddings.encode_documents
        async def vectors(texts):
            state['vector_inputs']+=2;save();add_provider_input_tokens(2)
            return await encode(texts)
        writer.embeddings.encode_documents=vectors
        original_close=writer.close
        async def close():
            try:await original_close()
            finally:state['closed']=True;save()
        writer.close=close
        save();return writer,reader
    except BaseException:
        await writer.close();await reader.close();raise
