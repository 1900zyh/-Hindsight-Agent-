"""Connect M099 to copied read-only client entries under the fixture supervisor."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

from memory_guard.erasure_clients import PHASES, validate_erasure_clients
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.reader import _state


class ErasureClients:
    @classmethod
    async def start(cls, case):
        self = cls()
        self.scope = case.scope
        self.readings = []
        self.target, self.peer = case.target.source, case.keep.source
        root = case.database[0].parent / ('erasure-client-' + case.bank)
        root.mkdir()
        env = {k: v for k, v in os.environ.items() if k.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR'):
            env[key] = str(root)
        self.child = await asyncio.create_subprocess_exec(
            'node', str(Path(__file__).with_name('pg_erasure_clients.mjs')), str(root), str(case.package),
            sys.executable, case.scope.client, case.scope.project, cwd=root, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        case.addAsyncCleanup(self.close)
        return self

    async def close(self):
        self.child.stdin.close()
        task = asyncio.create_task(self.child.communicate())
        try:
            await asyncio.wait_for(asyncio.shield(task), 8)
        except asyncio.TimeoutError:
            if self.child.returncode is None:
                self.child.kill()
            await asyncio.wait_for(task, 8)
            raise
        if self.child.returncode != 0:
            raise RuntimeError('erasure readback child failed')

    async def send(self, **request):
        self.child.stdin.write((json.dumps(request) + '\n').encode())
        await self.child.stdin.drain()

    async def read(self, case, phase):
        case.assertEqual(phase, PHASES[len(self.readings) // 2])
        case.assertEqual(case.scope, self.scope)
        case.assertEqual((case.target.source, case.keep.source), (self.target, self.peer))
        case.assertEqual(case.ledger.excluded_source(self.target), phase != 'initial')
        case.assertFalse(case.ledger.excluded_source(self.peer))
        # Preserve the original manifest even when pg_restore resurrects a
        # document. The independent turn authority must suppress it on its own.
        reader = VerifiedHostReader(case.ledger, case.sources, (case.target, case.keep))
        home = str(case.ledger.directory.parent.parent)
        for session in ('same', 'new'):
            stamp = _state(case.ledger)
            await self.send(type='read', home=home, phase=phase, session=session,
                            removedSource=self.target, retainedSource=self.peer)
            async with asyncio.timeout(30):
                for _ in range(7):
                    for operation in ('context', 'revision'):
                        envelope = json.loads(await self.child.stdout.readline())
                        case.assertEqual(envelope['type'], 'lookup')
                        request = envelope['request']
                        case.assertEqual(request['operation'], operation)
                        info = await reader.request(**request)
                        case.assertEqual(info['revision'], stamp)
                        if phase != 'initial':
                            case.assertNotIn(case.target.value, str(info))
                            case.assertNotIn(self.target, str(info))
                        await self.send(type='lookup-result', data=info)
                envelope = json.loads(await self.child.stdout.readline())
            case.assertEqual(envelope['type'], 'reading')
            row = envelope['receipt']
            case.assertEqual((row['phase'], row['session'], row['revision']), (phase, session, stamp))
            case.assertEqual(_state(case.ledger), stamp)
            self.readings.append(row)

    def receipt(self):
        client = self.scope.client
        result = dict(client=client, package='0.10.1', transport='mcp-stdio' if client == 'codex' else 'dsh-native',
                      binding='trusted-host-read', removedSource=self.target, retainedSource=self.peer,
                      readings=self.readings)
        if not validate_erasure_clients(result, client):
            raise ValueError('invalid client erasure evidence')
        return result
