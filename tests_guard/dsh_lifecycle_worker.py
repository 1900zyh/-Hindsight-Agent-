"""Synthetic process fixture for the real DSH host composition.

Each invocation creates and closes its own real Hindsight engine. The test
parent owns only the disposable database and an independent read-only reader.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
from uuid import uuid4
from .lifecycle_process import execution, executions

BOOT_NONCE = str(uuid4())

from memory_guard import Ledger, Scope
from memory_guard.hindsight import HindsightSources
from .pg_fixture import restrict_network
from .pg_reprocess import FixtureReplies, FixtureVectors


async def run(config, phase, launch_nonce):
    from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
    from hindsight_api.engine.memory_engine import MemoryEngine
    from hindsight_api.engine.task_backend import SyncTaskBackend
    from hindsight_api.models import RequestContext
    from memory_guard.dsh_host import DshHostRuntime
    from memory_guard.dsh_storage import DshHostStorage

    settings, root = config['settings'], Path(config['root'])
    restrict_network(settings['port'])
    dsn = 'postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings)
    engine = MemoryEngine(db_url=dsn, memory_llm_provider='none', skip_llm_verification=True,
        cross_encoder=RRFPassthroughCrossEncoder(), embeddings=FixtureVectors(),
        task_backend=SyncTaskBackend(), query_analyzer=SimpleNamespace(load=lambda: None),
        pool_min_size=1, pool_max_size=3)
    script = FixtureReplies()
    script.lines = ['driver / version = ' + name.upper() + '52'
                    for name in ('queued', 'consumed', 'changed', 'removed', 'live')]
    engine._llm_config = engine._retain_llm_config = engine._consolidation_llm_config = script
    await engine.initialize()
    scope = Scope('dsh', config['bank'])
    ledger = Ledger(config['guard'], scope)
    sources = HindsightSources(engine, RequestContext(internal=True), scope, config['bank'])
    authorized = phase != 'noauth'
    storage = DshHostStorage(ledger, sources, bank_id=config['bank'],
        scope_identity=config['stamp'], is_authorized=lambda admission: authorized)
    results = []
    try:
        for kind in (['queued', 'consumed', 'changed', 'removed'] if phase == 'prepare' else [None]):
            options = dict(root=str(root), sdk=config['sdk'], upstream=config['package'],
                repo=config['repo'], project=scope.project, phase=phase, kind=kind, launchNonce=str(uuid4()))
            environment = {key: value for key, value in os.environ.items()
                           if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
            environment.update({key: str(root) for key in ('HOME', 'USERPROFILE', 'APPDATA',
                'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR')})
            runtime = DshHostRuntime(storage, node_executable=Path(shutil.which('node')).resolve(),
                bootstrap=Path(__file__).with_name('dsh_lifecycle_sdk.mjs'),
                bootstrap_options=options, cwd=Path(config['repo']), env=environment,
                is_authorized=lambda: True, timeout=60)
            try:
                ready = await runtime.start()
                if phase == 'prepare':
                    request = dict(sessionId=ready.get('session_id', ready.get('sessionId')),
                        requestId=kind + '52', mode='queue', clientTimeZone='UTC',
                        content=[dict(type='text', text='driver / version = ' + kind.upper() + '52')])
                    # The bootstrap exposes its actual primary identity only as metadata.
                    fixture = await runtime.command('host', dict(action='receipt'))
                    if request['sessionId'] is None:
                        request['sessionId'] = fixture['primarySessionId']
                    prompt = await runtime.command('prompt', request)
                    assert prompt == dict(accepted=True), prompt
                elif phase == 'live':
                    fixture = await runtime.command('host', dict(action='receipt'))
                    request = dict(sessionId=fixture['primarySessionId'], requestId='live52', mode='queue',
                        clientTimeZone='UTC', content=[dict(type='text', text='driver / version = LIVE52'),
                            dict(type='text', text='synthetic / note = BLOCK52')])
                    assert await runtime.command('prompt', request) == dict(accepted=True)
                    await runtime.command('host', dict(action='wait'))
                    live_first = await runtime.command('flush', {})
                    assert live_first['stored'] == 1, live_first
                    assert live_first['intake']['prepared'] == 1, live_first
                    assert await runtime.command('prompt', request) == dict(accepted=True)
                    await runtime.command('host', dict(action='wait'))
                    live_duplicate = await runtime.command('flush', {})
                    assert live_duplicate['stored'] == 1, live_duplicate
                    assert live_duplicate['intake']['prepared'] == 1, live_duplicate
                elif phase == 'consume':
                    await runtime.command('host', dict(action='consume'))
                status = await runtime.command('status', {})
                receipt = await runtime.command('host', dict(action='receipt'))
                checkpoint = None
                if phase in ('prepare', 'consume'):
                    checkpoint = await runtime.command('host', dict(action='checkpoint', exitCode=81 if phase == 'prepare' else 82))
                    code = await asyncio.wait_for(runtime.child.wait(), 15)
                    assert code == checkpoint['expectedExit'], code
                else:
                    await runtime.shutdown()
                    code = runtime.child.returncode
                    assert code == 0, code
                assert receipt['nodePid'] == runtime.child.pid
                process_receipt = execution(receipt['execution'], launch_nonce=options['launchNonce'],
                    launcher_pid=runtime.child.pid, returncode=code, expected_exit=81 if phase == 'prepare' else 82 if phase == 'consume' else 0,
                    parent_pid=os.getpid())
                results.append(dict(ready=ready, status=status, receipt=receipt, execution=process_receipt,
                                    checkpoint=checkpoint, nodeExit=code))
            finally:
                if runtime.child is not None and runtime.child.returncode is None:
                    runtime.child.kill()
                    await runtime.child.wait()
                await runtime.shutdown()
        executions([row['execution'] for row in results], 4 if phase == 'prepare' else 1)
        output = dict(phase=phase, hostPid=os.getpid(),
            execution=dict(launchNonce=launch_nonce, bootNonce=BOOT_NONCE, pid=os.getpid(), parentPid=os.getppid()),
            results=results, extractionCalls=script.calls,
                      ledgerRevision=ledger.revision, providers='scripted', realModelCalls=0)
        target = root / ('worker-' + phase + '.json')
        with target.open('x', encoding='utf8') as stream:
            json.dump(output, stream, ensure_ascii=False)
    finally:
        await engine.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config', type=Path)
    parser.add_argument('phase', choices=('prepare', 'consume', 'noauth', 'recover', 'replay', 'live'))
    parser.add_argument('launch_nonce')
    args = parser.parse_args()
    asyncio.run(run(json.loads(args.config.read_text(encoding='utf8')), args.phase, args.launch_nonce))
