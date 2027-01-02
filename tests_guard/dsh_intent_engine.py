"""Synthetic dependencies around a real worker-owned temporary Hindsight engine.

Loaded only from an explicit isolated test startup file. No production settings
or credentials are discovered. Language, vectors and semantic review are fixed.
"""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace


async def create_worker(runtime):
    root = Path(runtime.options['root']).resolve(strict=True)
    repository = Path(runtime.options['repository']).resolve(strict=True)
    sys.path.insert(0, str(repository))
    os.environ.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf',
        HINDSIGHT_API_MIGRATION_CONCURRENCY='1', HINDSIGHT_API_MIGRATION_ISOLATION='false',
        HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false', HINDSIGHT_API_LLM_MAX_RETRIES='0',
        HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false', HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
        HINDSIGHT_API_LLM_TRACE_DETAIL='metadata', PYTHON_DOTENV_DISABLED='1',
        HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    from memory_guard_worker import WorkerBindings
    from memory_guard import Claim, Ledger, Scope
    from memory_guard.dsh_storage import DshHostStorage, UserRevision
    from memory_guard.dsh_reads import DshHostReads
    from memory_guard.hindsight import HindsightSources
    from memory_guard.host_reader import VerifiedHostReader
    from tests_guard.pg_fixture import restrict_network
    from tests_guard.pg_reprocess import FixtureReplies, FixtureVectors
    from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
    from hindsight_api.engine.memory_engine import MemoryEngine
    from hindsight_api.engine.task_backend import SyncTaskBackend
    from hindsight_api.models import RequestContext

    settings = runtime.options['settings']
    restrict_network(settings['port'])
    engine = MemoryEngine(
        db_url='postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings),
        memory_llm_provider='none', skip_llm_verification=True,
        cross_encoder=RRFPassthroughCrossEncoder(), embeddings=FixtureVectors(),
        task_backend=SyncTaskBackend(), query_analyzer=SimpleNamespace(load=lambda: None),
        pool_min_size=1, pool_max_size=3)
    script = FixtureReplies()
    script.lines = ['driver / version = 6', '之前driver版本记错了，正确是7。']
    engine._llm_config = engine._retain_llm_config = engine._consolidation_llm_config = script
    try:
        await engine.initialize()
        scope = Scope('dsh', runtime.binding['project'])
        ledger = Ledger(root / 'guard', scope, create=True)
        claim = Claim('driver', 'version')
        # The seed models existing historical knowledge. The correction is
        # recorded only by the actual consumed SDK owner input.
        if ledger.revision == 0:
            ledger.record(claim, event_id='initial', source='initial-source', kind='world', value='6')
        sources = HindsightSources(engine, RequestContext(internal=True), scope, runtime.binding['bank'])
        reviews, trace = [], []

        from memory_guard.correction_intent import CorrectionIntentReviewer
        async def model(request):
            # Disclosed synthetic semantic judgment. Only span offsets returned.
            import re
            reviews.append(dict(original=request['original'],claim=request['claim']))
            original=request['original']
            value=re.search(r'(?:正确是|version = )([0-9]+)',original)
            if value is None:raise ValueError('fixture does not cover this utterance')
            await __import__('asyncio').sleep(0)
            return dict(intent='correction'if '记错' in original else 'assertion',
                currentness='current',value_quote=value.group(1))
        review=CorrectionIntentReviewer(ledger,claim,model,reviewer_version='scripted-intent1',
            rules_version='fixed-claim-rules1',is_authorized=lambda:runtime.permissions.active is True)

        storage = DshHostStorage(ledger, sources, bank_id=runtime.binding['bank'],
            scope_identity=runtime.binding['scope_identity'],
            is_authorized=runtime.permissions.admission_current, review_correction_async=review)
        dispatch = storage.dispatch

        async def traced(operation, payload, *, recheck):
            result = await dispatch(operation, payload, recheck=recheck)
            trace.append(dict(operation=operation, turn_id=payload.get('source', {}).get('turn_id'),
                              status=result.get('status'), document_id=result.get('document_id'),
                              trace_mode=result.get('trace_mode')))
            return result

        storage.dispatch = traced
        home = Path(runtime.options['gateway_home']).resolve(strict=True)

        def create_reads(channel):
            return DshHostReads(ledger, sources, home=home, is_authorized=runtime.permissions.read_current,
                reader_factory=lambda: VerifiedHostReader(ledger, sources, []))

        async def close():
            result = dict(pid=os.getpid(), parent_pid=os.getppid(), engine_type=type(engine).__name__,
                engine_initialized=engine._initialized, bank=runtime.binding['bank'],
                ledger_revision=ledger.revision, current=ledger.resolve(claim), reviews=reviews,
                storage_trace=trace, extraction_calls=script.calls, providers='scripted', real_model_calls=0)
            review.close()
            await engine.close()
            (root / 'engine-result.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf8')
            (root / 'worker-closed').write_text('closed', encoding='utf8')

        return WorkerBindings(storage, create_reads=create_reads, close=close)
    except BaseException:
        await engine.close()
        raise
