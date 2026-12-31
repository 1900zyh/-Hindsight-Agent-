"""Read through the isolated clients, then dispatch against fresh evidence.

Both clients run the staged hooks, recall, read_page and reflect. With the
DSH SDK, the hook runs in an in-memory session using a scripted response.
Only the synthetic question enters send_answer. Session labels refer to the
plugin session that produced the preceding readback. The test host dispatches
to a synchronous temporary file after each readback or intervening change.
"""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from uuid import uuid4

from memory_guard.bank_generation import bind_generation, install_test_generation
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.ledger import Ledger
from . import pg_cycle
from .pg_fixture import run_isolated


_QUESTION = 'driver 当前版本号是多少？只答版本号。'
_READ_FAILURE = '本端项目记忆查询失败，当前状态待核验。请勿沿用旧结论。'


class _ObservedReader(VerifiedHostReader):
    """Observe only the host's newly projected evidence, without changing it."""
    def __init__(self, *args):
        super().__init__(*args)
        self.projected = []

    async def request(self, *args, **kwargs):
        result = await super().request(*args, **kwargs)
        for line in result['context'].splitlines():
            if line.startswith('{'):
                record = json.loads(line)
                self.projected.append((record.get('值'), record.get('依据', [])))
        return result


class ClientDelivery(pg_cycle.CorrectionCycle):
    evidence = []
    sdk_root = None

    async def asyncSetUp(self):
        import asyncpg
        data, settings = self.database
        # Each client owns its complete migrated schema and trigger installation.
        name = 'test_' + uuid4().hex
        admin = await asyncpg.connect(**settings)
        try:
            self.assertTrue(data.samefile(await admin.fetchval('SHOW data_directory')))
            await admin.execute('CREATE DATABASE ' + name)
        finally:
            await admin.close()
        self.database = data, dict(settings, database=name)
        await super().asyncSetUp()

    async def test_M017_M019_M084_dispatch_codex(self):
        await self.exercise_dispatch()

    async def test_M017_M019_M084_dispatch_dsh(self):
        await self.exercise_dispatch()

    async def exercise_dispatch(self):
        import asyncpg
        from hindsight_api.models import RequestContext

        data, settings = self.database
        root = data.parent
        await self.warm(root / ('before-send-' + self.client + '.sqlite3'))
        pool = await asyncpg.create_pool(**settings, min_size=1, max_size=2)
        self.addAsyncCleanup(pool.close)
        async with pool.acquire() as conn:
            installation = await install_test_generation(conn, data)
        generation = await bind_generation(pool, installation, self.bank)
        self.sources.bank_generation = generation
        self.manifest = [self.old]
        sdk = self.sdk_root if self.client == 'dsh' else None
        child = await self.client_host(root / ('send-' + self.client), 'pg_cycle_clients.mjs',
                                       self.old.source, *([str(sdk)] if sdk else []))
        samples = []

        async def send(phase, previous, expected, *, outage=False):
            self.assertEqual([r['session'] for r in previous], ['same', 'new'])
            # Bind before the outage. Only a temporary ledger can be taken offline.
            channels = [self.ledger, Ledger(self.home, self.scope)]
            readers = [_ObservedReader(ledger, self.sources if i == 0 else HindsightSources(
                self.engine, RequestContext(internal=True), self.scope, self.bank, bank_generation=generation),
                self.manifest) for i, ledger in enumerate(channels)]
            path = self.ledger.path
            offline = path.with_suffix('.offline')
            if outage:
                self.assertTrue(path.resolve(strict=True).is_relative_to(root.resolve()))
                self.assertFalse(offline.exists())
                path.rename(offline)
                self.assertFalse(path.exists())
            try:
                for prior, host in zip(previous, readers, strict=True):
                    self.assertEqual(prior['surfaces'], ['hook', 'recall', 'page', 'reflect'])
                    writes = []
                    with tempfile.TemporaryFile(dir=root, buffering=0) as file:
                        def write_now(text):
                            encoded = text.encode('utf8')
                            writes.append(file.write(encoded))
                            self.assertEqual(writes[-1], len(encoded))

                        ok = await host.send_answer(self.client, self.scope.project, _QUESTION, write_now)
                        file.seek(0)
                        actual = file.read().decode('utf8')
                    self.assertEqual(len(writes), 1)
                    self.assertIs(ok, not outage)
                    sources = [expected.source] if expected else []
                    if outage:
                        self.assertEqual(host.projected, [])
                        self.assertEqual(actual, _READ_FAILURE)
                    else:
                        self.assertEqual(host.projected, [(expected.value if expected else None, sources)])
                        self.assertEqual(actual, expected.value if expected else '待核验')
                    samples.append(dict(phase=phase, session=prior['session'], readPhase=prior['phase'],
                                        pluginAnswer=prior['answer'], pluginSources=prior['evidence'],
                                        hostAnswer=actual, hostSources=host.projected[0][1] if host.projected else [],
                                        writes=len(writes), delivered=ok, fallback='read-failure' if outage else None))
            finally:
                if outage:
                    self.assertFalse(path.exists())
                    offline.rename(path)

        initial = await self.client_read(child, 'initial', self.old)
        await send('initial', initial, self.old)
        before_correction = await generation()
        fixed = await self.correct_and_exit(self.old)
        self.assertGreater(await generation(), before_correction)
        self.manifest.append(fixed)
        await send('correction-after-read', initial, fixed)
        corrected = await self.client_read(child, 'before_merge', fixed)
        await send('corrected', corrected, fixed)
        await send('read-failure', corrected, None, outage=True)
        await send('recovered', corrected, fixed)
        before_loss = await generation()
        await self.engine.delete_document(fixed.document_id, self.bank, request_context=self.request)
        self.assertGreater(await generation(), before_loss)
        self.assertEqual((await self.sources.resolve(fixed))['status'], 'missing_document')
        await send('source-lost-after-read', corrected, None)
        with self.ledger.connect() as db:
            holds = db.execute('SELECT source,reason FROM source_holds').fetchall()
        self.assertEqual([tuple(row) for row in holds], [(fixed.source, 'missing_document')])
        lost = await self.client_read(child, 'after_loss', None)
        await send('after-loss', lost, None)
        sdk_versions = initial[0].get('sdk')
        self.assertEqual(bool(sdk_versions), sdk is not None)
        if sdk_versions:
            self.assertTrue(sdk_versions.get('dsh-api-session-controller') and sdk_versions.get('dsh-agent-loop'))
        for row in [*initial, *corrected, *lost]:
            self.assertEqual(row.get('sdk'), sdk_versions)
        self.assertEqual(len(samples), 14)
        self.evidence.append(dict(scenario='M017', stage='verified-host-dispatch', client=self.client,
                                  transport='mcp-stdio' if self.client == 'codex' else 'dsh-native',
                                  sdk=bool(sdk_versions), sink='synchronous-temporary-file', providers='scripted',
                                  generations=0, surfaces=initial[0]['surfaces'], samples=samples))


def load_tests(loader, tests, pattern):
    # Inherit only the cycle helpers. The original suite owns its own tests.
    return unittest.TestSuite(ClientDelivery(name) for name in loader.getTestCaseNames(ClientDelivery)
                              if name in vars(ClientDelivery))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--package', type=Path, default=os.environ.get('MEMORY_GUARD_TEST_PACKAGE'))
    parser.add_argument('--dsh-sdk-root', type=Path)
    config, rest = parser.parse_known_args()
    if config.package is None:
        parser.error('--package is required for client readback')
    ClientDelivery.package = config.package.resolve(strict=True)
    if config.dsh_sdk_root:
        ClientDelivery.sdk_root = config.dsh_sdk_root.resolve(strict=True)
    sys.argv[1:] = rest
    run_isolated(ClientDelivery, __doc__)
