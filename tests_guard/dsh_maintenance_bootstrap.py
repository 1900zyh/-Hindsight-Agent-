"""Test-only startup selects the actual dedicated maintenance factory."""
async def create_worker(runtime):
    import json,os,sys
    from pathlib import Path
    from types import SimpleNamespace
    repository=Path(runtime.options['repository']).resolve(strict=True);sys.path.insert(0,str(repository))
    os.environ.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei',HINDSIGHT_API_RERANKER_PROVIDER='rrf',
        HINDSIGHT_API_MIGRATION_CONCURRENCY='1',HINDSIGHT_API_MIGRATION_ISOLATION='false',
        HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false',HINDSIGHT_API_LLM_MAX_RETRIES='0',
        HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false',HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
        HINDSIGHT_API_LLM_TRACE_DETAIL='metadata',PYTHON_DOTENV_DISABLED='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
    from memory_guard.isolated_dsh_maintenance_factory import create_worker as compose
    source=runtime.options;manifest=Path(source['manifest_file']);page=json.loads(manifest.read_text(encoding='utf8'))[0]
    settings=json.loads(Path(source['settings_file']).read_text(encoding='utf8'))
    options=dict(root=source['root'],ledger_home=source['ledger_home'],
        engine_factory=str(repository/'tests_guard/dsh_maintenance_dependencies.py'),
        engine_options=dict(settings=settings,root=source['root'],ledger_home=source['ledger_home'],
            project=runtime.binding['project'],bank=runtime.binding['bank'],page_id=page['page_id'],page_name=page['name'],manifest=str(manifest)),
        manifest=str(manifest),daily_limit=100,per_refresh=10,lease=30)
    try:
        return await compose(SimpleNamespace(options=options,binding=runtime.binding,permissions=runtime.permissions))
    except BaseException:
        import traceback
        (Path(source['root'])/'startup-error.txt').write_text(traceback.format_exc(),encoding='utf8')
        raise
