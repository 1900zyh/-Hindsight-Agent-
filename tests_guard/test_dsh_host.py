"""M020. Real child-process IPC with a synthetic trusted SDK bootstrap.

The child imports the real executable runtime and lifecycle. SDK services and
the storage dispatch method are fakes. These tests establish framing, shutdown
and cancellation behavior without a model, network, installed client or engine.
"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from memory_guard.dsh_host import DshHostRuntime, HostUnavailable
from memory_guard.dsh_storage import DshHostStorage


_BOOTSTRAP = r'''
import { registerStagedController } from __CONTROLLER__
export async function createHost(options) {
  if (options.failStartup) throw new Error('Synthetic startup refusal')
  const listeners = new Map()
  const session = { header: { id: 'synthetic-session52', cwd: 'synthetic' } }
  const agent = { id: session.header.id, session }
  const ctx = {
    on(name, callback) {
      if (!listeners.has(name)) listeners.set(name, new Set())
      listeners.get(name).add(callback)
      return () => listeners.get(name).delete(callback)
    },
    sessions: { async flush() { return true } },
    sessionPersistence: { async open() { throw new Error('No original log in IPC fixture') } },
  }
  const controller = { ctx: { invocation: { peer: { principal: { kind: 'owner' } } } }, commands: {} }
  registerStagedController(controller)
  let cancelled = 0
  async function waitForCancel(signal) {
    await new Promise((resolve, reject) => {
      const abort = () => { cancelled++; reject(new Error('Synthetic operation cancelled')) }
      if (signal.aborted) abort()
      else signal.addEventListener('abort', abort, { once: true })
    })
  }
  return { ctx, controller, agent, ownerPrimarySession: true, project: 'synthetic-host52',
    cwd: 'synthetic', scopeStamp: 'synthetic-scope52', identity: () => 'synthetic-scope52',
    isAuthorized: () => true, reviewOriginal() { throw new Error('No prompt admission in IPC fixture') },
    ownerContext: { sessionController: { prompt: async (payload, signal) => waitForCancel(signal) } },
    async command(payload, { signal }) {
      if (payload.action === 'echo') return { value: payload.value, cancelled, pid: process.pid }
      if (payload.action === 'wait') {
        await waitForCancel(signal)
      }
      if (payload.action === 'exit') process.exit(83)
      if (payload.action === 'bad-nonce') {
        process.stdout.write(JSON.stringify({ kind: 'ready', nonce: '0'.repeat(64), result: {} }) + '\n')
        return null
      }
      if (payload.action === 'oversized') {
        process.stdout.write('x'.repeat(options.maxOutput ?? 8192) + '\n')
        return null
      }
      if (payload.action === 'eof') { process.stdout.end(); return null }
      throw new Error('Unknown synthetic command')
    },
    async close() {
      if (options.shutdownDelay) await new Promise(resolve => setTimeout(resolve, options.shutdownDelay))
    },
  }
}
'''


@unittest.skipUnless(shutil.which('node'), 'Node.js is required for executable host IPC tests')
class DshHostTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='dsh-host-ipc-'))).resolve()
        controller = Path(__file__).resolve().parents[1] / 'memory_guard/bridge/dsh_controller.mjs'
        self.bootstrap = self.home / 'trusted-bootstrap.mjs'
        self.bootstrap.write_text(_BOOTSTRAP.replace('__CONTROLLER__', json.dumps(controller.as_uri())), encoding='utf8')
        self.allowed = True
        self.calls = []
        self.hook = None
        # The real type guard remains active. Its dispatch method alone is a
        # unit-test fake, so no project database or DPAPI state is created.
        self.storage = object.__new__(DshHostStorage)
        async def dispatch(operation, payload, *, recheck):
            self.calls.append((operation, payload))
            if self.hook is not None:
                result = await self.hook(operation, payload, recheck)
                if result is not None:
                    return result
            if not recheck():
                return dict(status='blocked', reason='host_changed')
            if operation == 'pending':
                return dict(status='ok', items=[])
            return dict(status='ok')
        self.storage.dispatch = dispatch
        self.storage.check_delivery = lambda operation, payload, *, recheck: recheck()
        self.runtime = None

    def make_runtime(self, **changes):
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        env.update({name: str(self.home) for name in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA',
                                                      'TEMP', 'TMP', 'TMPDIR')})
        options = dict(node_executable=Path(shutil.which('node')).resolve(), bootstrap=self.bootstrap,
                       bootstrap_options={}, cwd=self.home, env=env, is_authorized=lambda: self.allowed,
                       timeout=5)
        options.update(changes)
        self.runtime = DshHostRuntime(self.storage, **options)
        self.addAsyncCleanup(self.runtime.shutdown)
        return self.runtime

    async def inactive(self, runtime):
        async with asyncio.timeout(5):
            while runtime._active:
                await asyncio.sleep(0.01)

    async def test_M020_start_imports_real_runtime_and_automatically_discovers_pending(self):
        runtime = self.make_runtime()
        ready = await runtime.start()
        self.assertEqual(ready['recovery'], [])
        self.assertEqual(ready['status']['state'], 'running')
        self.assertEqual(self.calls, [('pending', {})])
        self.assertNotEqual(runtime.child.pid, os.getpid())
        result = await runtime.command('host', dict(action='echo', value='合成输入52'))
        self.assertEqual(result['value'], '合成输入52')
        self.assertEqual(result['pid'], runtime.child.pid)
        await runtime.shutdown()
        self.assertEqual(runtime.child.returncode, 0)

    async def test_M020_options_and_environment_are_copied_before_start(self):
        options = dict(failStartup=False)
        environment = dict(PATH=os.environ['PATH'])
        for name in ('SYSTEMROOT', 'WINDIR'):
            if name in os.environ:
                environment[name] = os.environ[name]
        runtime = self.make_runtime(bootstrap_options=options, env=environment)
        options['failStartup'] = True
        environment['SYNTHETIC_LATE_VALUE'] = 'untrusted-late-change'
        self.assertNotIn('SYNTHETIC_LATE_VALUE', runtime.env)
        self.assertEqual((await runtime.start())['recovery'], [])

    async def test_M020_cancelled_command_signal_reaches_trusted_host(self):
        runtime = self.make_runtime()
        await runtime.start()
        work = asyncio.create_task(runtime.command('host', dict(action='wait')))
        await asyncio.sleep(0.1)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        result = await runtime.command('host', dict(action='echo', value=52))
        self.assertEqual(result['cancelled'], 1)
        self.assertTrue(runtime._active)

    async def test_M020_command_timeout_preserves_late_response_identity(self):
        runtime = self.make_runtime()
        await runtime.start()
        runtime.timeout = 0.1
        with self.assertRaises(TimeoutError):
            await runtime.command('host', dict(action='wait'))
        runtime.timeout = 5
        result = await runtime.command('host', dict(action='echo', value=52))
        self.assertEqual(result['cancelled'], 1)
        self.assertEqual(runtime._commands, {})

    async def test_M020_cancelled_prompt_signal_reaches_owner_controller(self):
        runtime = self.make_runtime()
        await runtime.start()
        work = asyncio.create_task(runtime.command('prompt', dict(sessionId='synthetic-session52')))
        await asyncio.sleep(0.1)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        result = await runtime.command('host', dict(action='echo', value=52))
        self.assertEqual(result['cancelled'], 1)

    async def test_M020_cancelled_recover_cancels_its_storage_request(self):
        runtime = self.make_runtime()
        await runtime.start()
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def hook(operation, payload, recheck):
            if operation == 'pending':
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    self.assertFalse(recheck())
                    cancelled.set()
        self.hook = hook
        work = asyncio.create_task(runtime.command('recover'))
        await asyncio.wait_for(started.wait(), 5)
        work.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await work
        await asyncio.wait_for(cancelled.wait(), 5)
        self.hook = None
        self.assertEqual((await runtime.command('host', dict(action='echo', value=52)))['value'], 52)

    async def test_M020_child_exit_revokes_pending_commands(self):
        runtime = self.make_runtime()
        await runtime.start()
        with self.assertRaises(HostUnavailable):
            await runtime.command('host', dict(action='exit'))
        await self.inactive(runtime)
        self.assertEqual(await asyncio.wait_for(runtime.child.wait(), 5), 83)
        with self.assertRaises(HostUnavailable):
            await runtime.command('status')

    async def test_M020_wrong_nonce_invalidates_channel(self):
        runtime = self.make_runtime()
        await runtime.start()
        with self.assertRaises(HostUnavailable):
            await runtime.command('host', dict(action='bad-nonce'))
        await self.inactive(runtime)

    async def test_M020_oversized_child_frame_invalidates_channel(self):
        runtime = self.make_runtime(max_frame=2048)
        await runtime.start()
        with self.assertRaises(HostUnavailable):
            await runtime.command('host', dict(action='oversized'))
        await self.inactive(runtime)

    async def test_M020_oversized_parent_command_fails_closed_without_live_desynchronization(self):
        runtime = self.make_runtime(max_frame=2048)
        await runtime.start()
        with self.assertRaises(HostUnavailable):
            await runtime.command('host', dict(action='echo', value='x' * 4096))
        self.assertFalse(runtime._active)
        self.assertIsNotNone(runtime.child.returncode)
        with self.assertRaises(HostUnavailable):
            await runtime.command('status')

    async def test_M020_channel_eof_cancels_inflight_storage(self):
        runtime = self.make_runtime()
        await runtime.start()
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def hook(operation, payload, recheck):
            if operation == 'pending':
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    self.assertFalse(recheck())
                    cancelled.set()
        self.hook = hook
        recover = asyncio.create_task(runtime.command('recover'))
        await asyncio.wait_for(started.wait(), 5)
        try:
            await runtime.command('host', dict(action='eof'))
        except HostUnavailable:
            pass
        with self.assertRaises(HostUnavailable):
            await recover
        await asyncio.wait_for(cancelled.wait(), 5)
        self.assertFalse(runtime._active)

    async def test_M020_shutdown_cancels_storage_and_is_idempotent(self):
        runtime = self.make_runtime()
        await runtime.start()
        started, cancelled = asyncio.Event(), asyncio.Event()
        async def hook(operation, payload, recheck):
            if operation == 'pending':
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    self.assertFalse(recheck())
                    cancelled.set()
        self.hook = hook
        recover = asyncio.create_task(runtime.command('recover'))
        await asyncio.wait_for(started.wait(), 5)
        await runtime.shutdown()
        with self.assertRaises(HostUnavailable):
            await recover
        await asyncio.wait_for(cancelled.wait(), 5)
        await runtime.shutdown()
        self.assertEqual(runtime.child.returncode, 0)

    async def test_M020_concurrent_shutdown_callers_wait_for_the_same_child_cleanup(self):
        runtime = self.make_runtime(bootstrap_options=dict(shutdownDelay=300))
        await runtime.start()
        first = asyncio.create_task(runtime.shutdown())
        async with asyncio.timeout(5):
            while not runtime._closing:
                await asyncio.sleep(0)
        completed = runtime._shutdown_done
        second = asyncio.create_task(runtime.shutdown())
        await asyncio.sleep(0.02)
        self.assertIs(runtime._shutdown_done, completed)
        self.assertFalse(first.done())
        self.assertFalse(second.done())
        self.assertIsNone(runtime.child.returncode)
        await asyncio.gather(first, second)
        self.assertTrue(completed.done())
        self.assertEqual(runtime.child.returncode, 0)

    async def test_M020_shutdown_during_process_creation_waits_and_reaps_the_new_child(self):
        runtime = self.make_runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        spawn = asyncio.create_subprocess_exec
        async def delayed_spawn(*args, **kwargs):
            entered.set()
            await release.wait()
            return await spawn(*args, **kwargs)
        with patch('asyncio.create_subprocess_exec', side_effect=delayed_spawn):
            startup = asyncio.create_task(runtime.start())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                closing = asyncio.create_task(runtime.shutdown())
                await asyncio.sleep(0)
                self.assertFalse(closing.done())
                self.assertFalse(runtime._shutdown_done.done())
                self.assertIsNone(runtime.child)
                release.set()
                with self.assertRaises(HostUnavailable):
                    await startup
                await closing
                self.assertIsNotNone(runtime.child.returncode)
                self.assertTrue(runtime._shutdown_done.done())
                self.assertEqual(self.calls, [])
            finally:
                release.set()
                await asyncio.gather(startup, return_exceptions=True)
                await runtime.shutdown()

    async def test_M020_cancelled_startup_still_reaps_a_process_being_created(self):
        runtime = self.make_runtime()
        entered, release = asyncio.Event(), asyncio.Event()
        spawn = asyncio.create_subprocess_exec
        async def delayed_spawn(*args, **kwargs):
            entered.set()
            await release.wait()
            return await spawn(*args, **kwargs)
        with patch('asyncio.create_subprocess_exec', side_effect=delayed_spawn):
            startup = asyncio.create_task(runtime.start())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                startup.cancel()
                await asyncio.sleep(0)
                self.assertFalse(startup.done())
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await startup
                self.assertTrue(runtime._shutdown_done.done())
                self.assertIsNotNone(runtime.child.returncode)
                self.assertEqual(self.calls, [])
            finally:
                release.set()
                await asyncio.gather(startup, return_exceptions=True)
                await runtime.shutdown()

    async def test_M020_cancelled_shutdown_caller_leaves_shared_cleanup_running(self):
        runtime = self.make_runtime(bootstrap_options=dict(shutdownDelay=300))
        await runtime.start()
        first = asyncio.create_task(runtime.shutdown())
        async with asyncio.timeout(5):
            while runtime._shutdown_done is None:
                await asyncio.sleep(0)
        completed = runtime._shutdown_done
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        self.assertFalse(completed.done())
        self.assertIsNone(runtime.child.returncode)
        await runtime.shutdown()
        self.assertIs(runtime._shutdown_done, completed)
        self.assertTrue(completed.done())
        self.assertEqual(runtime.child.returncode, 0)

    async def test_M020_shutdown_before_start_cannot_be_followed_by_a_spawn(self):
        runtime = self.make_runtime()
        await runtime.shutdown()
        with self.assertRaises(HostUnavailable):
            await runtime.start()
        self.assertIsNone(runtime.child)
        self.assertEqual(self.calls, [])

    async def test_M020_cancellation_before_command_send_completes_closes_the_host(self):
        runtime = self.make_runtime()
        await runtime.start()
        await runtime._write_lock.acquire()
        work = asyncio.create_task(runtime.command('host', dict(action='echo', value=52)))
        try:
            async with asyncio.timeout(5):
                while not runtime._commands:
                    await asyncio.sleep(0)
            work.cancel()
            await asyncio.sleep(0)
            self.assertFalse(runtime._active)
        finally:
            runtime._write_lock.release()
        with self.assertRaises(asyncio.CancelledError):
            await work
        self.assertTrue(runtime._shutdown_done.done())
        self.assertIsNotNone(runtime.child.returncode)
        with self.assertRaises(HostUnavailable):
            await runtime.command('status')

    async def test_M020_permission_change_during_storage_rechecks_before_receipt(self):
        runtime = self.make_runtime()
        await runtime.start()
        started, release = asyncio.Event(), asyncio.Event()
        checks = []
        async def hook(operation, payload, recheck):
            if operation == 'pending':
                started.set()
                await release.wait()
                checks.append(recheck())
                return dict(status='ok', items=[])
        self.hook = hook
        recover = asyncio.create_task(runtime.command('recover'))
        await asyncio.wait_for(started.wait(), 5)
        self.allowed = False
        release.set()
        with self.assertRaises(HostUnavailable):
            await recover
        self.assertEqual(checks, [False])

    async def test_M020_startup_failure_leaves_no_running_child(self):
        runtime = self.make_runtime(bootstrap_options=dict(failStartup=True))
        with self.assertRaises(HostUnavailable):
            await runtime.start()
        self.assertIsNotNone(runtime.child.returncode)
        self.assertFalse(runtime._active)
        self.assertEqual(self.calls, [])

    async def test_M020_runtime_cannot_restart_or_change_bootstrap_through_command(self):
        runtime = self.make_runtime()
        await runtime.start()
        with self.assertRaises(HostUnavailable):
            await runtime.start()
        for operation in ('bootstrap', 'init', 'storage', 'shutdown'):
            with self.assertRaises(HostUnavailable):
                await runtime.command(operation, {})
        self.assertEqual((await runtime.command('host', dict(action='echo', value=52)))['value'], 52)

    async def test_M020_startup_configuration_requires_absolute_files_and_strict_limits(self):
        for changes in (dict(node_executable='node'), dict(bootstrap='relative.mjs'),
                        dict(cwd='.'), dict(timeout=True), dict(timeout=float('inf')),
                        dict(max_frame=True), dict(max_frame=100), dict(max_frame=67108865), dict(env={'KEY': 1}),
                        dict(is_authorized=True)):
            with self.assertRaises((TypeError, ValueError)):
                self.make_runtime(**changes)


    async def test_M020_module_cli_factory_imports_the_same_runtime_class_and_closes_cleanly(self):
        repo = Path(__file__).resolve().parents[1]
        marker = self.home / 'factory-closed.txt'
        factory = self.home / 'trusted-factory.py'
        environment = {key: value for key, value in os.environ.items()
                       if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        environment.update({name: str(self.home) for name in ('HOME', 'USERPROFILE', 'APPDATA',
                           'LOCALAPPDATA', 'TEMP', 'TMP', 'TMPDIR')})
        environment.update(PYTHONIOENCODING='utf8', PYTHONDONTWRITEBYTECODE='1',
                           PYTHON_DOTENV_DISABLED='1', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
        factory.write_text(chr(10).join([
            'from pathlib import Path', 'import sys',
            'from memory_guard.dsh_host import DshHostRuntime',
            'from memory_guard.dsh_storage import DshHostStorage',
            'runtime = None',
            'def create_host():',
            '    global runtime',
            "    assert DshHostRuntime is sys.modules['__main__'].DshHostRuntime",
            '    storage = object.__new__(DshHostStorage)',
            '    async def dispatch(operation, payload, *, recheck):',
            "        return dict(status='ok', items=[]) if operation == 'pending' and recheck() else dict(status='blocked')",
            '    storage.dispatch = dispatch',
            '    storage.check_delivery = lambda operation, payload, *, recheck: recheck()',
            f'    runtime = DshHostRuntime(storage, node_executable={str(Path(shutil.which("node")).resolve())!r},',
            f'        bootstrap={str(self.bootstrap)!r}, bootstrap_options={{}}, cwd={str(repo)!r},',
            f'        env={environment!r}, is_authorized=lambda: True, timeout=5)',
            '    return runtime',
            'def close_host():',
            '    assert runtime is not None and runtime.child.returncode is not None',
            f"    Path({str(marker)!r}).write_text('closed', encoding='utf8')",
            '',
        ]), encoding='utf8')
        child = await asyncio.create_subprocess_exec(
            sys.executable, '-B', '-X', 'utf8', '-m', 'memory_guard.dsh_host', '--bootstrap', str(factory),
            cwd=repo, env=environment, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            startup = json.loads(await asyncio.wait_for(child.stdout.readline(), 10))
            self.assertEqual(startup['ready']['recovery'], [])
            self.assertEqual(startup['ready']['status']['state'], 'running')
            child.stdin.write((json.dumps(dict(id=1, operation='status')) + chr(10)).encode())
            await child.stdin.drain()
            status = json.loads(await asyncio.wait_for(child.stdout.readline(), 5))
            self.assertEqual(status['id'], 1)
            self.assertEqual(status['result']['state'], 'running')
            child.stdin.write((json.dumps(dict(operation='shutdown')) + chr(10)).encode())
            await child.stdin.drain()
            child.stdin.close()
            output, error = await asyncio.wait_for(child.communicate(), 10)
            self.assertEqual(child.returncode, 0, error.decode('utf8', errors='replace'))
            self.assertEqual(output, b'')
            self.assertEqual(marker.read_text(encoding='utf8'), 'closed')
        finally:
            if child.returncode is None:
                child.kill()
                await child.communicate()


if __name__ == '__main__':
    unittest.main()
