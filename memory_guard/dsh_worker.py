"""Explicit project worker owned by a trusted local Node plugin.

The worker starts no SDK, listener or model. The selected startup factory owns
actual engine/storage construction.
Permission means current delivered parent state, never atomic remote revocation.
"""
from __future__ import annotations

import argparse
import asyncio
from contextvars import ContextVar
from dataclasses import dataclass
import importlib.util
import inspect
import json
import os
from pathlib import Path
import sys
from threading import Event, Lock, Thread


OPERATIONS = frozenset(('pending', 'prepare', 'qualify', 'observe', 'excluded', 'status', 'read', 'task', 'maintenance'))
CURRENT = ContextVar('memory_guard_worker_operation', default=None)


def unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('duplicate member')
        value[key] = item
    return value


def number(value):
    return type(value) is int and 0 < value <= 9007199254740991


def pair_token(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and all(33 <= ord(item) <= 126 for item in value)


@dataclass(frozen=True)
class WorkerBindings:
    storage: object
    create_reads: object = None
    close: object = None
    tasks: object = None
    maintenance: object = None


class Permissions:
    """Per-request state mirrored by the independent private pipe reader."""
    def __init__(self, worker):
        self.worker = worker
        self.lock = Lock()
        self.active = False
        self.epoch = 0
        self.rows = {}
        self.pairs = {}
        self.retired_pairs = set()

    def activate(self):
        with self.lock:
            self.active = True
            self.epoch = 1

    def add(self, frame):
        with self.lock:
            if not self.active or frame['epoch'] != self.epoch or len(self.rows) >= self.worker.max_pending:
                raise ValueError('stale operation generation')
            self.rows[frame['id']] = dict(epoch=frame['epoch'], cancelled=False,
                operation=frame['operation'], channel=frame.get('channel'),
                pair=frame['payload'].get('pair'),
                admission=frame['payload'].get('admission'))

    def register_pair(self, channel, pair):
        with self.lock:
            if ((channel, pair) in self.retired_pairs or
                    channel in self.pairs and self.pairs[channel] != pair):
                raise ValueError('retired or overlapping read pair')
            self.pairs[channel] = pair

    def discard_pair(self, channel, pair):
        with self.lock:
            self.retired_pairs.add((channel, pair))
            if self.pairs.get(channel) == pair:
                self.pairs.pop(channel, None)
            ids = [key for key, row in self.rows.items()
                   if row['channel'] == channel and row['pair'] == pair]
            for identifier in ids:
                self.rows[identifier]['cancelled'] = True
            return ids

    def cancel(self, identifier):
        with self.lock:
            row = self.rows.get(identifier)
            if row is not None:
                row['cancelled'] = True

    def invalidate(self, epoch):
        with self.lock:
            if not number(epoch) or epoch != self.epoch + 1:
                raise ValueError('invalid generation transition')
            self.epoch = epoch
            self.retired_pairs.update(self.pairs.items())
            self.pairs.clear()
            for row in self.rows.values():
                row['cancelled'] = True

    def cancel_channel(self, channel):
        with self.lock:
            ids = [key for key, row in self.rows.items() if row['channel'] == channel]
            for identifier in ids:
                self.rows[identifier]['cancelled'] = True
            if channel in self.pairs:
                self.retired_pairs.add((channel, self.pairs.pop(channel)))
            return ids

    def stop(self):
        with self.lock:
            self.active = False
            for row in self.rows.values():
                row['cancelled'] = True

    def current(self):
        identifier = CURRENT.get()
        with self.lock:
            row = self.rows.get(identifier)
            return bool(self.active and row and not row['cancelled'] and row['epoch'] == self.epoch and
                        (row['operation'] != 'read' or
                         pair_token(row['pair']) and self.pairs.get(row['channel']) == row['pair']))

    def admission_current(self, admission):
        if not self.current():
            return False
        with self.lock:
            row = self.rows.get(CURRENT.get())
            return row is not None and row['admission'] == admission

    def read_current(self):
        if not self.current():
            return False
        with self.lock:
            row = self.rows.get(CURRENT.get())
            return row is not None and row['operation'] == 'read'

    async def recheck_parent(self):
        if not self.current():
            return False
        return await self.worker.ask_permission(CURRENT.get())


class ProjectWorker:
    def __init__(self, bootstrap):
        self.bootstrap = bootstrap
        self.loop = asyncio.get_running_loop()
        self.incoming = asyncio.Queue()
        self.permissions = Permissions(self)
        self.options = None
        self.binding = None
        self.bindings = None
        self.task_binding = None
        self.task_storage = None
        self.maintenance_binding = None
        self.maintenance_storage = None
        self.read_channels = None
        self.open_channels = set()
        self.deliveries = {}
        self.closed_channels = set()
        self.tasks = {}
        self.running = set()
        self.task_serial = asyncio.Lock()
        self.maintenance_serial = asyncio.Lock()
        self.questions = {}
        self.retired_questions = {}
        self.question_sequence = 0
        self.max_frame = 1048576
        self.max_pending = 128
        self.timeout = 10
        self.nonce = None
        self.out_sequence = 0
        self.write_lock = asyncio.Lock()
        self.output = sys.stdout.buffer
        self.started = False
        self.stopping = False
        self.startup = None
        self.input_stop = Event()
        self.input_reader = None

    def input_lines(self):
        """Read only available pipe bytes so shutdown can join the reader."""
        descriptor = sys.stdin.fileno()
        pending = bytearray()
        if os.name == 'nt':
            import ctypes
            import msvcrt
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            peek = kernel.PeekNamedPipe
            peek.argtypes = (wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                             wintypes.LPVOID, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID)
            peek.restype = wintypes.BOOL
            handle = msvcrt.get_osfhandle(descriptor)
            def available():
                count = wintypes.DWORD()
                if not peek(handle, None, 0, None, ctypes.byref(count), None):
                    if ctypes.get_last_error() in (109, 232):
                        return -1
                    raise OSError('input pipe unavailable')
                return count.value
        else:
            import select
            def available():
                return 65536 if select.select([descriptor], [], [], 0)[0] else 0
        while not self.input_stop.is_set():
            count = available()
            if count < 0:
                if pending:
                    raise ValueError('truncated input frame')
                return
            if not count:
                self.input_stop.wait(0.005)
                continue
            data = os.read(descriptor, min(count, 65536))
            if not data:
                if pending:
                    raise ValueError('truncated input frame')
                return
            pending.extend(data)
            while (position := pending.find(b'\n')) >= 0:
                line = bytes(pending[:position + 1])
                del pending[:position + 1]
                yield line
            if len(pending) > self.max_frame:
                raise ValueError('framing lost')

    def abort_now(self):
        self.permissions.stop()
        if self.startup is not None and not self.startup.done():
            self.startup.cancel()
        self.cancel_all()
        for _, future in tuple(self.questions.values()):
            if not future.done():
                future.set_result(False)

    def input_thread(self):
        expected = 1
        next_request = 1
        initialized = False
        try:
            for raw in self.input_lines():
                if len(raw) > self.max_frame or not raw.endswith(b'\n'):
                    raise ValueError('framing lost')
                frame = json.loads(raw, object_pairs_hook=unique,
                    parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite value')))
                if not isinstance(frame, dict) or type(frame.get('seq')) is not int or frame['seq'] != expected:
                    raise ValueError('parent sequence lost')
                expected += 1
                if not initialized:
                    nonce = frame.get('nonce')
                    if (frame.get('kind') != 'init' or not isinstance(nonce, str) or len(nonce) != 64 or
                            any(character not in '0123456789abcdef' for character in nonce) or
                            type(frame.get('maxFrame')) is not int or not 1024 <= frame['maxFrame'] <= 67108864 or
                            not number(frame.get('maxPending', 128)) or frame.get('maxPending', 128) > 65536 or
                            not isinstance(frame.get('binding'), dict) or not isinstance(frame.get('options'), dict)):
                        raise ValueError('invalid startup')
                    initialized = True
                    self.nonce, self.max_frame = nonce, frame['maxFrame']
                    self.max_pending = frame.get('maxPending', 128)
                    self.permissions.activate()
                elif frame.get('nonce') != self.nonce:
                    raise ValueError('instance mismatch')
                elif frame.get('kind') == 'request':
                    if (type(frame.get('id')) is not int or frame['id'] != next_request or
                            frame.get('operation') not in OPERATIONS or not isinstance(frame.get('payload'), dict) or
                            not number(frame.get('epoch')) or
                            (frame.get('channel') is not None and not number(frame['channel']))):
                        raise ValueError('invalid operation')
                    next_request += 1
                    self.permissions.add(frame)
                elif frame.get('kind') == 'cancel':
                    if not number(frame.get('id')) or frame['id'] >= next_request:
                        raise ValueError('unpaired cancellation')
                    self.permissions.cancel(frame['id'])
                    self.loop.call_soon_threadsafe(self.cancel_task, frame['id'])
                elif frame.get('kind') == 'invalidate':
                    self.permissions.invalidate(frame.get('epoch'))
                    self.loop.call_soon_threadsafe(self.cancel_all)
                elif frame.get('kind') == 'close-channel':
                    if not number(frame.get('channel')):
                        raise ValueError('invalid channel')
                    for identifier in self.permissions.cancel_channel(frame['channel']):
                        self.loop.call_soon_threadsafe(self.cancel_task, identifier)
                elif frame.get('kind') == 'open-channel':
                    if not number(frame.get('channel')):
                        raise ValueError('invalid channel')
                elif frame.get('kind') == 'discard-response':
                    if not number(frame.get('channel')) or not number(frame.get('id')) or frame['id'] >= next_request:
                        raise ValueError('unpaired response discard')
                elif frame.get('kind') in ('register-pair', 'discard-pair'):
                    if not number(frame.get('channel')) or not pair_token(frame.get('pair')):
                        raise ValueError('invalid pair registration')
                    if frame['kind'] == 'register-pair':
                        self.permissions.register_pair(frame['channel'], frame['pair'])
                    else:
                        for identifier in self.permissions.discard_pair(frame['channel'], frame['pair']):
                            self.loop.call_soon_threadsafe(self.cancel_task, identifier)
                elif frame.get('kind') == 'permission-result':
                    if (not number(frame.get('checkId')) or not number(frame.get('requestId')) or
                            type(frame.get('allowed')) is not bool or not number(frame.get('epoch'))):
                        raise ValueError('invalid permission response')
                    if frame['allowed'] is not True:
                        self.permissions.cancel(frame['requestId'])
                elif frame.get('kind') == 'shutdown':
                    self.permissions.stop()
                    self.loop.call_soon_threadsafe(self.abort_now)
                else:
                    raise ValueError('unknown parent message')
                self.loop.call_soon_threadsafe(self.incoming.put_nowait, frame)
                if frame.get('kind') == 'shutdown':
                    return
        except Exception:
            self.permissions.stop()
            self.loop.call_soon_threadsafe(self.abort_now)
            self.loop.call_soon_threadsafe(self.incoming.put_nowait, dict(kind='protocol-failed'))
            return
        self.permissions.stop()
        self.loop.call_soon_threadsafe(self.abort_now)
        self.loop.call_soon_threadsafe(self.incoming.put_nowait, dict(kind='eof'))

    def cancel_task(self, identifier):
        task = self.tasks.get(identifier)
        if task is not None and identifier in self.running:
            task.cancel()

    def cancel_all(self):
        for identifier in tuple(self.tasks):
            self.cancel_task(identifier)

    async def send(self, value, recheck=None):
        async with self.write_lock:
            frame = dict(value, nonce=self.nonce, seq=self.out_sequence + 1)
            data = (json.dumps(frame, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode('utf8')
            if len(data) > self.max_frame:
                raise ValueError('output frame too large')
            def write():
                if recheck is not None and recheck() is not True:
                    raise PermissionError('output permission unavailable')
                self.out_sequence += 1
                self.output.write(data)
                self.output.flush()
            # Keep the independent reader and event loop alive under pipe pressure.
            writing = asyncio.create_task(asyncio.to_thread(write))
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError:
                await asyncio.gather(writing, return_exceptions=True)
                raise

    async def ask_permission(self, identifier):
        self.question_sequence += 1
        question = self.question_sequence
        future = self.loop.create_future()
        self.questions[question] = (identifier, future)
        try:
            await self.send(dict(kind='permission-request', checkId=question, requestId=identifier),
                            recheck=self.permissions.current)
            allowed = await asyncio.wait_for(asyncio.shield(future), self.timeout)
            return allowed is True and self.permissions.current()
        finally:
            self.questions.pop(question, None)
            if not future.done():
                self.retired_questions[question] = identifier
                future.cancel()

    async def load(self, init):
        self.options, self.binding = init['options'], init['binding']
        spec = importlib.util.spec_from_file_location('_memory_guard_worker_bootstrap', self.bootstrap)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        value = module.create_worker(self)
        if inspect.isawaitable(value):
            value = await value
        if type(value) is not WorkerBindings:
            raise TypeError('expected WorkerBindings')
        self.bindings = value
        from memory_guard.dsh_storage import DshHostStorage
        storage = value.storage
        if (type(storage) is not DshHostStorage or
                self.binding != dict(client='dsh', project=storage.scope.project, bank=storage.bank, scope_identity=storage.scope_identity) or
                (value.create_reads is not None and not callable(value.create_reads)) or
                (value.close is not None and not callable(value.close))):
            raise ValueError('worker scope mismatch')
        if value.create_reads is not None:
            from memory_guard.dsh_read_channels import DshReadChannels
            self.read_channels = DshReadChannels(self.create_read_channel)
        if value.tasks is not None:
            from memory_guard.task_worker_permissions import TaskWorkerBindings
            tasks=value.tasks
            if (type(tasks)is not TaskWorkerBindings or
                    (tasks.host.store.client,tasks.host.store.project)!=(storage.scope.client,storage.scope.project)):
                raise ValueError('task worker scope mismatch')
            self.task_binding=tasks
            self.task_storage=storage
        if value.maintenance is not None:
            from memory_guard.maintenance_worker_permissions import MaintenanceWorkerBindings
            maintenance = value.maintenance
            if (type(maintenance) is not MaintenanceWorkerBindings or
                    maintenance.worker.db is not storage.ledger or maintenance.worker.bank != storage.bank or
                    not maintenance.current()):
                raise ValueError('maintenance worker scope mismatch')
            self.maintenance_binding = maintenance
            self.maintenance_storage = storage
        if not self.permissions.active:
            raise PermissionError('parent disconnected during startup')
        self.started = True
        await self.send(dict(kind='ready', binding=self.binding, format='memory-guard-project-worker-v1'))

    async def execute(self, frame):
        identifier, operation, payload = frame['id'], frame['operation'], frame['payload']
        self.running.add(identifier)
        token = CURRENT.set(identifier)
        reader, result = None, None
        channel = frame.get('channel')
        try:
            if not await self.permissions.recheck_parent():
                raise PermissionError('parent permission denied')
            if operation == 'maintenance':
                if channel not in self.open_channels or not self.maintenance_current():
                    raise PermissionError('maintenance host not configured at startup')
                from memory_guard.maintenance_worker_permissions import dispatch_maintenance_call,check_maintenance_response
                async with self.maintenance_serial:
                    if channel not in self.open_channels or not self.maintenance_current():
                        raise PermissionError('startup maintenance binding changed')
                    result = await dispatch_maintenance_call(self,self.maintenance_binding,payload)
            elif operation == 'task':
                if not self.task_current():
                    raise PermissionError('task host not configured at startup')
                from memory_guard.task_worker_permissions import dispatch_task_call
                async with self.task_serial:
                    if not self.task_current():raise PermissionError('startup task binding changed')
                    result=await dispatch_task_call(self,self.task_binding,payload)
            elif operation == 'read':
                if (set(payload) != {'scope', 'operation', 'query', 'pair'} or self.read_channels is None):
                    raise PermissionError('read channel unavailable')
                reader = self.read_channels
                result = await reader.request(channel, payload['pair'], payload['scope'], payload['operation'], payload['query'],
                                              recheck=self.permissions.current)
            else:
                result = await self.bindings.storage.dispatch(operation, payload, recheck=self.permissions.current)
            def can_deliver():
                if not self.permissions.current():
                    return False
                if operation == 'maintenance':
                    return (channel in self.open_channels and self.maintenance_current() and self.permissions.current()
                        and check_maintenance_response(self.maintenance_binding,result))
                elif operation == 'task':
                    return self.task_current()and self.permissions.current()
                elif reader is not None:
                    allowed = reader.check_delivery(channel, payload['pair'], payload['scope'], result, recheck=self.permissions.current)
                else:
                    allowed = self.bindings.storage.check_delivery(operation, payload, recheck=self.permissions.current)
                return allowed is True and self.permissions.current()
            if reader is not None:
                self.deliveries[channel] = (identifier, result, payload['pair'])
            await self.send(dict(kind='response', id=identifier, operation=operation, epoch=frame['epoch'], result=result),
                            recheck=can_deliver)
        except (Exception, asyncio.CancelledError):
            if reader is not None:
                reader.discard_delivery(channel, payload['pair'], result)
                if self.deliveries.get(channel, (None,))[0] == identifier:
                    self.deliveries.pop(channel, None)
            if not self.stopping and self.permissions.active:
                try:
                    await self.send(dict(kind='response', id=identifier, operation=operation, epoch=frame['epoch'], failed=True))
                except Exception:
                    self.abort_now()
        finally:
            self.tasks.pop(identifier, None)
            self.running.discard(identifier)
            with self.permissions.lock:
                self.permissions.rows.pop(identifier, None)
            CURRENT.reset(token)

    def task_current(self):
        return (self.task_binding is not None and self.bindings.tasks is self.task_binding and
                self.bindings.storage is self.task_storage and self.task_binding.current()and
                (self.task_binding.host.store.client,self.task_binding.host.store.project)==
                (self.task_storage.scope.client,self.task_storage.scope.project)and
                self.binding==dict(client='dsh',project=self.task_storage.scope.project,
                    bank=self.task_storage.bank,scope_identity=self.task_storage.scope_identity))

    def maintenance_current(self):
        return (self.maintenance_binding is not None and
                self.bindings.maintenance is self.maintenance_binding and
                self.bindings.storage is self.maintenance_storage and
                type(self.maintenance_binding).authorized(self.maintenance_binding) and
                self.maintenance_binding.worker.db is self.maintenance_storage.ledger and
                self.maintenance_binding.worker.bank == self.maintenance_storage.bank and
                self.binding == dict(client='dsh',project=self.maintenance_storage.scope.project,
                    bank=self.maintenance_storage.bank,scope_identity=self.maintenance_storage.scope_identity))

    def create_read_channel(self, channel):
        reader = self.bindings.create_reads(channel)
        from memory_guard.dsh_reads import DshHostReads
        storage = self.bindings.storage
        if (type(reader) is not DshHostReads or reader.ledger is not storage.ledger or
                reader.bank != storage.bank or reader.engine is not storage.writer.engine or
                reader.request_context is not storage.writer.request):
            raise ValueError('reader binding mismatch')
        return reader

    def open_channel(self, channel):
        if (not self.started or not number(channel) or channel in self.closed_channels or
                self.read_channels is None and self.maintenance_binding is None):
            raise ValueError('channel unavailable')
        if self.read_channels is not None:
            self.read_channels.open_channel(channel)
        self.open_channels.add(channel)

    def close_channel(self, channel):
        if not number(channel):
            raise ValueError('invalid channel')
        self.open_channels.discard(channel)
        self.closed_channels.add(channel)
        if self.read_channels is not None:
            self.read_channels.close_channel(channel)
        self.deliveries.pop(channel, None)

    async def run(self):
        self.input_reader = Thread(target=self.input_thread, name='MemoryGuardWorkerInput')
        self.input_reader.start()
        failed = False
        try:
            init = await self.incoming.get()
            if init.get('kind') != 'init':
                raise ValueError('startup unavailable')
            self.startup = asyncio.create_task(self.load(init))
            def startup_done(task):
                if not task.cancelled() and task.exception() is not None:
                    self.incoming.put_nowait(dict(kind='startup-failed'))
            self.startup.add_done_callback(startup_done)
            # Input keeps handling control while an actual engine initializes.
            while not self.stopping:
                frame = await self.incoming.get()
                kind = frame.get('kind')
                if kind in ('eof', 'shutdown', 'protocol-failed'):
                    failed = kind == 'protocol-failed'
                    break
                if kind == 'permission-result':
                    if self.retired_questions.pop(frame['checkId'], None) == frame['requestId']:
                        continue
                    row = self.questions.get(frame['checkId'])
                    if row is None or row[0] != frame['requestId']:
                        raise ValueError('unpaired parent permission')
                    _, future = row
                    if not future.done():
                        future.set_result(frame['allowed'] is True and frame['epoch'] == self.permissions.epoch)
                elif kind == 'request':
                    if not self.started:
                        raise ValueError('request before ready')
                    task = asyncio.create_task(self.execute(frame))
                    self.tasks[frame['id']] = task
                elif kind == 'open-channel':
                    self.open_channel(frame['channel'])
                elif kind == 'close-channel':
                    self.close_channel(frame['channel'])
                elif kind == 'discard-response':
                    delivered = self.deliveries.get(frame['channel'])
                    if delivered is not None and delivered[0] == frame['id']:
                        self.deliveries.pop(frame['channel'], None)
                        self.read_channels.discard_delivery(frame['channel'], delivered[2], delivered[1])
                elif kind == 'discard-pair':
                    if self.read_channels is None:
                        raise PermissionError('read channel not configured')
                    self.read_channels.discard_pair(frame['channel'], frame['pair'])
                    delivered = self.deliveries.get(frame['channel'])
                    if delivered is not None and delivered[2] == frame['pair']:
                        self.deliveries.pop(frame['channel'], None)
                elif kind == 'register-pair':
                    if self.read_channels is None:
                        raise PermissionError('read channel not configured')
                    self.read_channels.register_pair(frame['channel'], frame['pair'])
                elif kind == 'invalidate':
                    self.closed_channels.update(self.open_channels)
                    self.open_channels.clear()
                    if self.read_channels is not None:
                        self.read_channels.close()
                        from memory_guard.dsh_read_channels import DshReadChannels
                        self.read_channels = DshReadChannels(self.create_read_channel)
                    self.deliveries.clear()
                elif kind != 'cancel':
                    raise ValueError('unknown control')
                if self.startup.done():
                    self.startup.result()
        except (Exception, asyncio.CancelledError):
            failed = True
        finally:
            self.stopping = True
            self.input_stop.set()
            await asyncio.to_thread(self.input_reader.join)
            self.abort_now()
            self.closed_channels.update(self.open_channels)
            self.open_channels.clear()
            if self.startup is not None:
                await asyncio.gather(self.startup, return_exceptions=True)
            if self.read_channels is not None:
                self.read_channels.close()
            if self.tasks:
                await asyncio.gather(*tuple(self.tasks.values()), return_exceptions=True)
            if self.bindings is not None and self.bindings.close is not None:
                try:
                    result = self.bindings.close()
                    if inspect.isawaitable(result):
                        await result
                except Exception:
                    failed = True
            if self.nonce is not None:
                try:
                    await self.send(dict(kind='fatal' if failed else 'stopped'))
                except Exception:
                    pass
        return 1 if failed else 0


if __name__ == '__main__':
    sys.modules['memory_guard_worker'] = sys.modules[__name__]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bootstrap', required=True, type=Path)
    args = parser.parse_args()
    path = args.bootstrap
    if not path.is_absolute() or not path.resolve(strict=True).is_file():
        parser.error('expected a trusted absolute startup file')
    # Reserve stdout for the private protocol before importing any factory.
    output = sys.stdout
    async def main():
        worker = ProjectWorker(path.resolve())
        sys.stdout = sys.stderr
        try:
            return await worker.run()
        finally:
            sys.stdout = output
    sys.exit(asyncio.run(main()))
