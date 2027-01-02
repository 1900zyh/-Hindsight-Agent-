"""Scripted model/vector dependencies, real explicitly owned temporary engine."""
async def create_engine(options):
    import os
    from types import SimpleNamespace
    from tests_guard.pg_reprocess import FixtureVectors,FixtureReplies
    from tests_guard.pg_fixture import restrict_network
    from hindsight_api.config import clear_config_cache
    settings=options['settings']
    os.environ.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei',HINDSIGHT_API_RERANKER_PROVIDER='rrf',
        HINDSIGHT_API_MIGRATION_CONCURRENCY='1',HINDSIGHT_API_MIGRATION_ISOLATION='false',
        HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false',HINDSIGHT_API_LLM_MAX_RETRIES='0',
        HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false',HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
        HINDSIGHT_API_LLM_TRACE_DETAIL='metadata',PYTHON_DOTENV_DISABLED='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    clear_config_cache()
    from hindsight_api.engine.memory_engine import MemoryEngine
    from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
    from hindsight_api.engine.task_backend import SyncTaskBackend
    restrict_network(settings['port'])
    class Replies(FixtureReplies):
        async def call(self,**kwargs):
            result=await super().call(**kwargs)
            for fact in result.content['facts']:
                fact['what']='The driver version is '+('7' if '7' in fact['what'] else '6')+'.'
            return result
    engine=MemoryEngine(db_url='postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings),
        memory_llm_provider='none',skip_llm_verification=True,embeddings=FixtureVectors(),
        cross_encoder=RRFPassthroughCrossEncoder(),task_backend=SyncTaskBackend(),
        query_analyzer=SimpleNamespace(load=lambda:None),pool_min_size=1,pool_max_size=3)
    script=Replies();script.lines=['driver / version = 6','之前driver版本记错了，正确是7。']
    engine._llm_config=engine._retain_llm_config=engine._consolidation_llm_config=script
    try:
        await engine.initialize()
    except BaseException:
        await engine.close()
        raise
    return engine
