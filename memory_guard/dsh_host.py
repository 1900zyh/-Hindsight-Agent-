"""Run an explicitly configured DSH SDK host and its isolated memory storage.

The startup factory owns engine configuration, the SDK bootstrap and live
permission. This module discovers no credentials, installs no plugins and
selects no model. A private child standard-I/O channel carries storage calls.
Loss of that channel revokes this host instance and cancels unfinished work.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import inspect
import json
import math
from pathlib import Path
import secrets
import subprocess
import sys


class HostUnavailable(RuntimeError):
    """The host cannot attest completion of this operation."""


def _strict_permission(callback):
    try:
        result = callback()
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            return False
        return result is True
    except Exception:
        return False


class DshHostRuntime:
    """One child SDK process with one immutable startup binding.

    ``bootstrap`` is a trusted absolute JavaScript module exporting createHost.
    ``env`` is explicit so the caller can keep installed client configuration
    and provider credentials out of an isolated process. No saved grant is
    restored. The caller supplies a fresh synchronous is_authorized lookup.
    """

    def __init__(self, storage, *, node_executable, bootstrap, bootstrap_options,
                 cwd, env, is_authorized, timeout=30, max_frame=1048576, memory_reads=None):
        from .dsh_storage import DshHostStorage
        if not isinstance(storage, DshHostStorage):
            raise TypeError('expected bound DSH storage')
        if memory_reads is not None:
            from .dsh_reads import DshHostReads
            if (type(memory_reads) is not DshHostReads or memory_reads.ledger is not storage.ledger or
                    memory_reads.scope != storage.scope or memory_reads.bank != storage.bank or
                    memory_reads.engine is not storage.writer.engine or
                    memory_reads.request_context is not storage.writer.request):
                raise ValueError('expected the same fixed DSH memory binding')
        self.memory_reads = memory_reads
        self.storage = storage
        self.node = self._file(node_executable)
        self.bootstrap = self._file(bootstrap)
        self.cwd = Path(cwd).resolve(strict=True)
        if not Path(cwd).is_absolute() or not self.cwd.is_dir():
            raise ValueError('expected an absolute working directory')
        if (not isinstance(env, dict) or any(not isinstance(k, str) or not k or
                not isinstance(v, str) for k, v in env.items()) or not callable(is_authorized)):
            raise ValueError('expected explicit environment and current permission')
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or
                not math.isfinite(timeout) or timeout <= 0 or type(max_frame) is not int or
                not 1024 <= max_frame <= 67108864):
            raise ValueError('invalid host limits')
        # A JSON copy prevents a startup caller mutating the options mid-launch.
        self.options = json.loads(json.dumps(bootstrap_options, allow_nan=False))
        self.env = dict(env)
        self.is_authorized = is_authorized
        self.timeout, self.max_frame = timeout, max_frame
        self.child = None
        self._nonce = secrets.token_hex(32)
        self._epoch = 0
        self._active = False
        self._started = False
        self._closing = False
        self._commands = {}
        self._requests = {}
        self._workers = set()
        self._sequence = self._storage_sequence = 0
        self._write_lock = asyncio.Lock()
        self._reader_task = self._exit_task = self._stderr_task = None
        self._ready = self._stopped = None
        self._spawn_task = None
        self._shutdown_done = None
        self.stderr = bytearray()

    @staticmethod
    def _file(value):
        path = Path(value)
        if not path.is_absolute() or not path.resolve(strict=True).is_file():
            raise ValueError('expected an absolute executable or bootstrap file')
        return path.resolve(strict=True)

    def _current(self, epoch):
        return (self._active and self._epoch == epoch and self.child is not None and
                self.child.returncode is None and _strict_permission(self.is_authorized))

    def _invalidate(self):
        self._active = False
        self._epoch += 1
        if self.memory_reads is not None:
            self.memory_reads.close()
        for row in tuple(self._requests.values()):
            row['cancelled'] = True
            row['task'].cancel()
        for future in tuple(self._commands.values()):
            if not future.done():
                future.set_exception(HostUnavailable('DSH host completion unconfirmed'))
        if self._ready is not None and not self._ready.done():
            self._ready.set_exception(HostUnavailable('DSH startup unconfirmed'))

    async def _send(self, value, *, recheck=None):
        data = (json.dumps(dict(value, nonce=self._nonce), ensure_ascii=False,
                           separators=(',', ':'), allow_nan=False) + '\n').encode('utf8')
        if len(data) > self.max_frame:
            raise HostUnavailable('DSH frame exceeds configured limit')
        async with self._write_lock:
            if recheck is not None and not _strict_permission(recheck):
                raise HostUnavailable('DSH output permission changed')
            if self.child is None or self.child.returncode is not None or self.child.stdin.is_closing():
                raise HostUnavailable('DSH channel unavailable')
            self.child.stdin.write(data)
            await self.child.stdin.drain()

    async def start(self):
        """Start the real child, await its automatic discovery and recovery."""
        if self._started or self._closing:
            raise HostUnavailable('DSH host has already started')
        self._started = self._active = True
        loop = asyncio.get_running_loop()
        self._ready, self._stopped = loop.create_future(), loop.create_future()
        runtime = Path(__file__).with_name('bridge') / 'dsh_runtime.mjs'
        try:
            self._spawn_task = asyncio.create_task(asyncio.create_subprocess_exec(
                str(self.node), str(runtime), '--bootstrap', str(self.bootstrap),
                cwd=self.cwd, env=self.env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=self.max_frame, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))
            # A cancelled startup must still obtain and reap a process whose
            # creation is already in flight. Shutdown shares this same task.
            self.child = await asyncio.shield(self._spawn_task)
            if self._closing or not self._active:
                raise HostUnavailable('DSH startup was closed')
            self._reader_task = asyncio.create_task(self._read())
            self._exit_task = asyncio.create_task(self._watch_exit())
            self._stderr_task = asyncio.create_task(self._read_stderr())
            await self._send(dict(kind='init', options=self.options, maxFrame=self.max_frame))
            return await asyncio.wait_for(asyncio.shield(self._ready), self.timeout)
        except BaseException:
            await self.shutdown()
            # Consume the startup exception even if spawning/sending failed first.
            if self._ready.done() and not self._ready.cancelled():
                self._ready.exception()
            raise

    async def _read_stderr(self):
        while block := await self.child.stderr.read(4096):
            self.stderr.extend(block)
            if len(self.stderr) > 65536:
                del self.stderr[:-65536]

    async def _watch_exit(self):
        await self.child.wait()
        self._invalidate()

    async def _storage(self, identifier, operation, payload, epoch, row):
        def recheck():
            return not row['cancelled'] and self._current(epoch)
        result = None
        def discard_read():
            if operation == 'read' and self.memory_reads is not None:
                self.memory_reads.discard_delivery(result)
        try:
            if operation == 'read':
                if (self.memory_reads is None or set(payload) != {'scope', 'operation', 'query'}):
                    raise HostUnavailable('DSH memory reader unavailable')
                result = await self.memory_reads.request(payload['scope'], payload['operation'],
                                                         payload['query'], recheck=recheck)
            else:
                result = await self.storage.dispatch(operation, payload, recheck=recheck)
            if not recheck():
                raise HostUnavailable('DSH permission changed')
            def can_deliver():
                if not recheck():
                    return False
                if operation == 'read':
                    return self.memory_reads.check_delivery(payload['scope'], result, recheck=recheck)
                return self.storage.check_delivery(operation, payload, recheck=recheck)
            await self._send(dict(kind='storage-result', id=identifier, operation=operation, result=result),
                             recheck=can_deliver)
        except asyncio.CancelledError:
            discard_read()
            # A write may have reached the engine. The durable outbox remains
            # responsible for later read-only reconciliation. Never claim undo.
            raise
        except Exception:
            discard_read()
            if self._active and not row['cancelled'] and self.child.returncode is None:
                try:
                    await self._send(dict(kind='storage-result', id=identifier, operation=operation, failed=True))
                except Exception:
                    self._invalidate()
        finally:
            self._requests.pop(identifier, None)

    async def _read(self):
        try:
            while line := await self.child.stdout.readline():
                if len(line) > self.max_frame or not line.endswith(b'\n'):
                    raise HostUnavailable('DSH framing lost')
                value = json.loads(line)
                if not isinstance(value, dict) or value.get('nonce') != self._nonce:
                    raise HostUnavailable('DSH framing lost')
                kind = value.get('kind')
                if kind == 'storage':
                    identifier, operation = value.get('id'), value.get('operation')
                    if (not self._active or type(identifier) is not int or
                            identifier != self._storage_sequence + 1 or
                            operation not in ('pending', 'prepare', 'qualify', 'observe', 'excluded', 'status', 'read') or
                            not isinstance(value.get('payload'), dict)):
                        raise HostUnavailable('DSH storage request rejected')
                    self._storage_sequence = identifier
                    row = dict(cancelled=False)
                    task = asyncio.create_task(self._storage(identifier, operation, value['payload'], self._epoch, row))
                    row['task'] = task
                    self._requests[identifier] = row
                    self._workers.add(task)
                    task.add_done_callback(self._workers.discard)
                elif kind == 'cancel-storage':
                    identifier = value.get('id')
                    if type(identifier) is not int or identifier <= 0 or identifier > self._storage_sequence:
                        raise HostUnavailable('DSH cancellation rejected')
                    row = self._requests.get(identifier)
                    if row:
                        row['cancelled'] = True
                        row['task'].cancel()
                elif kind == 'ready':
                    if self._ready.done() or not isinstance(value.get('result'), dict):
                        raise HostUnavailable('DSH startup framing lost')
                    self._ready.set_result(value['result'])
                elif kind == 'command-result':
                    identifier = value.get('id')
                    if type(identifier) is not int or identifier not in self._commands:
                        raise HostUnavailable('DSH command framing lost')
                    future = self._commands.pop(identifier)
                    if not future.done():
                        if value.get('failed') is True:
                            future.set_exception(HostUnavailable('DSH command completion unconfirmed'))
                        elif 'result' in value and 'failed' not in value:
                            future.set_result(value['result'])
                        else:
                            raise HostUnavailable('DSH command framing lost')
                elif kind == 'stopped':
                    if not self._closing or self._stopped.done():
                        raise HostUnavailable('DSH shutdown framing lost')
                    self._stopped.set_result(True)
                elif kind == 'fatal':
                    raise HostUnavailable('DSH child failed')
                else:
                    raise HostUnavailable('DSH framing lost')
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            self._invalidate()
            if not self._closing and self.child.returncode is None:
                self.child.kill()

    async def command(self, operation, payload=None):
        """Submit an explicit host command. No command selects a bootstrap."""
        if (not self._active or self._ready is None or not self._ready.done() or
                self._ready.cancelled() or self._ready.exception() is not None or
                operation not in ('prompt', 'updateQueue', 'resumeQueue', 'flush', 'recover', 'status', 'host') or
                (payload is not None and not isinstance(payload, dict))):
            raise HostUnavailable('DSH command unavailable')
        self._sequence += 1
        identifier = self._sequence
        future = asyncio.get_running_loop().create_future()
        self._commands[identifier] = future
        sent = False
        try:
            await self._send(dict(kind='command', id=identifier, operation=operation, payload=payload or {}))
            sent = True
            return await asyncio.wait_for(asyncio.shield(future), self.timeout)
        except (asyncio.CancelledError, TimeoutError):
            # Keep the cancelled future registered until the matching response
            # arrives. Late replies cannot be mistaken for a later command.
            future.cancel()
            if not sent:
                self._invalidate()
                await self.shutdown()
                raise
            try:
                await self._send(dict(kind='cancel-command', id=identifier))
            except Exception:
                self._invalidate()
            raise
        except Exception:
            if not future.done():
                future.cancel()
            if not sent:
                # The child may have seen none or part of a command. Reusing
                # this sequence after a send error would lose request pairing.
                self._invalidate()
                await self.shutdown()
            raise

    async def shutdown(self):
        """Revoke first, await cleanup, and terminate an unresponsive child.

        Cancellation or termination makes no assertion about remote rollback.
        A new instance must obtain new permission and reconcile durable work.
        """
        if self._shutdown_done is None:
            self._closing = True
            self._invalidate()
            # Caller cancellation cannot mark cleanup complete or abandon an
            # in-flight spawn. Every later shutdown awaits this same work.
            self._shutdown_done = asyncio.create_task(self._close())
        await asyncio.shield(self._shutdown_done)

    async def _close(self):
        if self.child is None and self._spawn_task is not None:
            try:
                self.child = await asyncio.shield(self._spawn_task)
            except (Exception, asyncio.CancelledError):
                pass
        if self.child is not None:
            if self._reader_task is None:
                # No init was sent and no protocol reader owns these pipes.
                # A shutdown frame would be invalid before the init frame.
                if self.child.returncode is None:
                    self.child.kill()
                await self.child.communicate()
            elif self.child.returncode is None:
                try:
                    await self._send(dict(kind='shutdown'))
                    await asyncio.wait_for(asyncio.shield(self.child.wait()), self.timeout)
                except (Exception, asyncio.CancelledError):
                    if self.child.returncode is None:
                        self.child.kill()
                    await self.child.wait()
            if self.child.stdin is not None:
                self.child.stdin.close()
            tasks = [task for task in (self._reader_task, self._exit_task, self._stderr_task)
                     if task is not None]
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        if self._workers:
            await asyncio.gather(*tuple(self._workers), return_exceptions=True)


async def _main(factory):
    spec = importlib.util.spec_from_file_location('_memory_guard_host_bootstrap', factory)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    runtime = module.create_host()
    if inspect.isawaitable(runtime):
        runtime = await runtime
    if not isinstance(runtime, DshHostRuntime):
        raise TypeError('startup factory must return DshHostRuntime')
    tasks = set()
    def emit(value):
        print(json.dumps(value, ensure_ascii=False, allow_nan=False), flush=True)
    async def command(value):
        identifier = value.get('id')
        try:
            result = await runtime.command(value.get('operation'), value.get('payload'))
            emit(dict(id=identifier, result=result))
        except Exception:
            emit(dict(id=identifier, failed=True))
    try:
        emit(dict(ready=await runtime.start()))
        while True:
            raw = await asyncio.to_thread(sys.stdin.buffer.readline, runtime.max_frame + 1)
            if not raw:
                break
            if len(raw) > runtime.max_frame or not raw.endswith(b'\n'):
                raise HostUnavailable('host input framing lost')
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise HostUnavailable('host input rejected')
            if value.get('operation') == 'shutdown':
                break
            task = asyncio.create_task(command(value))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tuple(tasks), return_exceptions=True)
        await runtime.shutdown()
        close = getattr(module, 'close_host', None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result


if __name__ == '__main__':
    # A trusted factory imports the canonical module. Keep that import bound
    # to this executing module so its runtime has the same class identity.
    sys.modules['memory_guard.dsh_host'] = sys.modules[__name__]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bootstrap', required=True, type=Path,
                        help='trusted absolute Python file exporting create_host()')
    args = parser.parse_args()
    factory = DshHostRuntime._file(args.bootstrap)
    try:
        asyncio.run(_main(factory))
    except (Exception, KeyboardInterrupt):
        print('DSH host stopped without confirmed completion', file=sys.stderr)
        sys.exit(1)
