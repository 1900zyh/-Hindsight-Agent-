"""Synthetic factory for actual storage and read components. No engine call."""
from pathlib import Path
import sys
import asyncio
import os
from types import SimpleNamespace
from memory_guard_worker import WorkerBindings


async def create_worker(runtime):
    sys.path.insert(0, runtime.options['repository'])
    from memory_guard import Ledger, Scope, Claim
    from memory_guard.dsh_storage import DshHostStorage, UserRevision
    from memory_guard.dsh_reads import DshHostReads
    from memory_guard.host_reader import VerifiedHostReader
    root = Path(runtime.options['root'])
    if runtime.options.get('startup_delay'):
        await asyncio.sleep(runtime.options['startup_delay'])
    scope = Scope('dsh', 'synthetic-project')
    ledger = Ledger(root / 'ledger', scope, create=True)
    if ledger.revision == 0:
        ledger.record(Claim('driver', 'version'), event_id='initial', source='initial-source', kind='world', value='6')
    sources = SimpleNamespace(scope=scope, bank='synthetic-bank', engine=None, request=None)
    def review(turn, admission):
        if turn.text == '之前driver版本记错了，正确是7。':
            return UserRevision(Claim('driver', 'version'), '7', 'correct', 1)
        return None
    storage = DshHostStorage(ledger, sources, bank_id='synthetic-bank', scope_identity='synthetic-scope',
        is_authorized=runtime.permissions.admission_current, review_correction=review)
    dispatch = storage.dispatch
    async def intercepted(operation, payload, *, recheck):
        if operation == 'status':
            if runtime.options.get('exit_on_status'):
                os._exit(84)
            if runtime.options.get('probe_permission'):
                assert await runtime.permissions.recheck_parent()
            (root / 'status-entered').write_text('entered', encoding='utf8')
            try:
                await asyncio.sleep(runtime.options.get('status_delay', 0))
            finally:
                (root / 'status-finished').write_text(str(recheck()), encoding='utf8')
        return await dispatch(operation, payload, recheck=recheck)
    storage.dispatch = intercepted
    home = root / 'gateway'
    home.mkdir(exist_ok=True)
    def create_reads(channel):
        reader = DshHostReads(ledger, sources, home=home, is_authorized=runtime.permissions.read_current,
            reader_factory=lambda: VerifiedHostReader(ledger, sources, []))
        request = reader.request
        async def intercepted_read(scope, operation, query='', *, recheck):
            if runtime.options.get('read_delay'):
                (root / 'read-entered').write_text('entered', encoding='utf8')
                try:
                    await asyncio.sleep(runtime.options['read_delay'])
                finally:
                    (root / 'read-finished').write_text(str(recheck()), encoding='utf8')
            return await request(scope, operation, query, recheck=recheck)
        reader.request = intercepted_read
        return reader
    def close():
        (root / 'worker-closed').write_text('closed', encoding='utf8')
    return WorkerBindings(storage, create_reads=create_reads, close=close)
