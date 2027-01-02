"""A separate real engine and SDK host for the synthetic read/correction test."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

from memory_guard import Claim, Ledger, Scope
from memory_guard.dsh_host import DshHostRuntime
from memory_guard.dsh_reads import DshHostReads
from memory_guard.dsh_storage import DshHostStorage, UserRevision
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import VerifiedHostReader
from .pg_fixture import restrict_network
from .pg_reprocess import FixtureReplies, FixtureVectors


FIRST = 'driver 当前版本是6。'
CORRECTION = '之前driver版本记错了，正确是7。'
QUESTION = 'driver 当前版本号是多少？只答版本号。'


async def run(config):
    from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
    from hindsight_api.engine.memory_engine import MemoryEngine
    from hindsight_api.engine.task_backend import SyncTaskBackend
    from hindsight_api.models import RequestContext

    settings, root = config['settings'], Path(config['root'])
    restrict_network(settings['port'])
    dsn = 'postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings)
    engine = MemoryEngine(db_url=dsn, memory_llm_provider='none', skip_llm_verification=True,
        cross_encoder=RRFPassthroughCrossEncoder(), embeddings=FixtureVectors(),
        task_backend=SyncTaskBackend(), query_analyzer=SimpleNamespace(load=lambda: None),
        pool_min_size=1, pool_max_size=3)
    script = FixtureReplies()
    script.lines = [FIRST, CORRECTION]
    extraction_entered, release_extraction = asyncio.Event(), asyncio.Event()
    extraction_progress = dict(started=0, finished=0)
    original_call = script.call
    async def held_call(*, scope, **kwargs):
        if scope == 'retain_extract_facts':
            extraction_progress['started'] += 1
            extraction_entered.set()
            await release_extraction.wait()
        result = await original_call(scope=scope, **kwargs)
        if scope == 'retain_extract_facts':
            extraction_progress['finished'] += 1
        return result
    script.call = held_call
    engine._llm_config = engine._retain_llm_config = engine._consolidation_llm_config = script
    await engine.initialize()
    scope = Scope('dsh', config['bank'])
    ledger = Ledger(config['guard'], scope)
    sources = HindsightSources(engine, RequestContext(internal=True), scope, config['bank'])
    claim = Claim('driver', 'version')
    reviews, reader_factories, results, storage_trace, read_trace = [], [], [], [], []
    home = root / 'home'
    home.mkdir(exist_ok=True)

    def review(turn, admission):
        assert turn.role == 'user' and turn.origin == 'user_turn'
        assert admission['owner'] is True and admission['primary_session'] is True
        reviews.append(dict(turn_id=turn.turn_id, text=turn.text, admission=admission))
        if turn.text == FIRST:
            return UserRevision(claim, '6', 'fact', 0)
        if turn.text == CORRECTION:
            return UserRevision(claim, '7', 'correct', 1)
        return None

    def reader_factory():
        reader = VerifiedHostReader(ledger, sources, [])
        reader_factories.append(dict(index=len(reader_factories) + 1, revision=ledger.revision))
        return reader

    environment = {key: value for key, value in os.environ.items()
                   if key.upper() in {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
    environment.update({key: str(home) for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA')})
    environment.update({key: str(root) for key in ('TEMP', 'TMP', 'TMPDIR')})
    resume_session_id = None
    try:
        for phase in ('live', 'restart'):
            storage = DshHostStorage(ledger, sources, bank_id=config['bank'],
                scope_identity=config['stamp'], is_authorized=lambda admission: True, review_correction=review)
            dispatch = storage.dispatch
            async def traced_dispatch(operation, payload, *, recheck, _dispatch=dispatch):
                result = await _dispatch(operation, payload, recheck=recheck)
                storage_trace.append(dict(phase=phase, operation=operation, result=result))
                return result
            storage.dispatch = traced_dispatch
            reads = DshHostReads(ledger, sources, reader_factory=reader_factory, home=home,
                                 is_authorized=lambda: True)
            read_request = reads.request
            async def traced_read(scope, operation, query='', *, recheck, _request=read_request):
                result = await _request(scope, operation, query, recheck=recheck)
                read_trace.append(dict(phase=phase, scope=dict(scope), operation=operation, query=query,
                    result=result, ledger_revision=ledger.revision,
                    extraction_progress=dict(extraction_progress)))
                return result
            reads.request = traced_read
            options = dict(root=str(root), repo=config['repo'], sdk=config['sdk'], package=config['package'],
                project=scope.project, phase=phase, resumeSessionId=resume_session_id)
            runtime = DshHostRuntime(storage, node_executable=Path(shutil.which('node')).resolve(),
                bootstrap=Path(__file__).with_name('dsh_read_sdk.mjs'), bootstrap_options=options,
                cwd=Path(config['repo']), env=environment, is_authorized=lambda: True, timeout=60, memory_reads=reads)
            try:
                ready = await runtime.start()
                fixture = await runtime.command('host', dict(action='receipt'))
                session_id = fixture['primarySessionId']
                if resume_session_id is not None:
                    assert session_id == resume_session_id
                resume_session_id = session_id
                sequence = [('first53', FIRST), ('query653', QUESTION),
                            ('correct53', CORRECTION), ('query753', QUESTION)] if phase == 'live' else [('restart-query53', QUESTION)]
                for request_id, prompt in sequence:
                    accepted = await runtime.command('prompt', dict(sessionId=session_id, requestId=request_id,
                        mode='queue', clientTimeZone='UTC', content=[dict(type='text', text=prompt)]))
                    assert accepted == dict(accepted=True), accepted
                    await runtime.command('host', dict(action='wait'))
                before_delivery = await runtime.command('host', dict(action='receipt'))
                if phase == 'live':
                    await asyncio.wait_for(extraction_entered.wait(), 5)
                    assert extraction_progress == dict(started=1, finished=0), extraction_progress
                    assert ledger.revision == 2
                    assert ledger.resolve(claim)['value'] == '7'
                    assert len(before_delivery['calls']) == 4
                progress_before_release = dict(extraction_progress)
                release_extraction.set()
                # Only after actual model inputs have been captured do we await
                # remote original delivery. This cannot supply the read barrier.
                final = await runtime.command('flush', {})
                public_log = await runtime.command('host', dict(action='public-log'))
                fixture = await runtime.command('host', dict(action='receipt'))
                assert not fixture['memoryFailures'], fixture['memoryFailures']
                assert not fixture['streamErrors'], fixture['streamErrors']
                await runtime.shutdown()
                assert runtime.child.returncode == 0
                results.append(dict(ready=ready, final=final, sdk=fixture, node_exit=runtime.child.returncode,
                    ledger_revision=ledger.revision, extraction_calls=list(script.calls), public_log=public_log,
                    extraction_before_release=progress_before_release,
                    captured_model_calls_before_remote_release=len(before_delivery['calls'])))
            except BaseException:
                sys.stderr.write(json.dumps(dict(storage_trace=storage_trace, reviews=reviews,
                    ledger_revision=ledger.revision), ensure_ascii=False) + '\n')
                for operation, payload in [('status', {}), ('host', dict(action='receipt'))]:
                    try:
                        diagnostic = await runtime.command(operation, payload)
                        sys.stderr.write(json.dumps(dict(phase=phase, operation=operation, diagnostic=diagnostic),
                                                    ensure_ascii=False) + '\n')
                    except Exception:
                        pass
                sys.stderr.write(runtime.stderr.decode('utf8', errors='replace'))
                raise
            finally:
                await runtime.shutdown()
        result = dict(host_pid=os.getpid(), phases=results, reviews=reviews, reader_factories=reader_factories,
            storage_trace=storage_trace, read_trace=read_trace, extraction_progress=extraction_progress,
            ledger_revision=ledger.revision, current=ledger.resolve(claim), extraction_calls=script.calls,
            providers='scripted', real_model_calls=0, parent_manually_qualified=False,
            parent_manually_recorded_correction=False, explicit_flush_before_questions=False)
        with (root / 'read-worker-result.json').open('x', encoding='utf8') as stream:
            json.dump(result, stream, ensure_ascii=False)
    finally:
        release_extraction.set()
        await engine.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    args = parser.parse_args()
    asyncio.run(run(json.loads(args.config.read_text(encoding='utf8'))))
