"""Bridge synchronous task checks to the existing ProjectWorker permission RPC.

No principal, grant, command registry or transport is created. Call only from
the actual ProjectWorker request context whose permissions.current() checks
the independent input reader's delivered cancel/invalidation state.
"""
import asyncio
from concurrent.futures import CancelledError,TimeoutError
import inspect
from threading import Event
from contextvars import ContextVar
from dataclasses import dataclass,field


_CURRENT_CHECK=ContextVar('memory_guard_task_worker_current',default=None)


def task_request_current():
    """Current task call's fresh parent lookup for a startup-owned host policy."""
    check=_CURRENT_CHECK.get()
    return check is not None and check()is True


@dataclass(frozen=True)
class TaskWorkerBindings:
    """One startup-owned task host, never selected by a transport payload."""
    host: object
    _host: object=field(init=False,repr=False)
    _methods: tuple=field(init=False,repr=False)
    _store: object=field(init=False,repr=False)
    _path: object=field(init=False,repr=False)
    _scope: tuple=field(init=False,repr=False)
    _session: str=field(init=False,repr=False)
    _callbacks: tuple=field(init=False,repr=False)

    def __post_init__(self):
        from .task_selection import TaskSelectionHost
        from .task_card_selection import TaskCardSelectionHost
        if type(self.host)not in(TaskSelectionHost,TaskCardSelectionHost):
            raise TypeError('expected a fixed actual task selection host')
        object.__setattr__(self,'_host',self.host)
        object.__setattr__(self,'_methods',tuple(getattr(self.host,name,None)for name in
            ('receive','view','propose_selected','request','approve_card','close')))
        object.__setattr__(self,'_store',self.host.store)
        object.__setattr__(self,'_path',self.host.store.path)
        object.__setattr__(self,'_scope',(self.host.store.client,self.host.store.project))
        object.__setattr__(self,'_session',self.host.session)
        object.__setattr__(self,'_callbacks',tuple(getattr(self.host,name)for name in
            ('is_current','environment','action_for','create_execution','execution_for','probe')))

    def current(self):
        host=self.host
        return (host is self._host and
                tuple(getattr(host,name,None)for name in ('receive','view','propose_selected','request','approve_card','close'))==self._methods and
                not host.closed and host.store is self._store and host.store.path==self._path and
                (host.store.client,host.store.project)==self._scope and host.session==self._session and
                all(getattr(host,name)is callback for name,callback in zip(
                    ('is_current','environment','action_for','create_execution','execution_for','probe'),self._callbacks)))


async def dispatch_task_call(runtime,binding,payload):
    """Execute one precise task operation on an explicitly configured host."""
    from .task_selection import TaskUserInput
    from .task_card_selection import TaskCardAction,TaskCardSelectionHost
    if (type(binding)is not TaskWorkerBindings or type(payload)is not dict or
            set(payload)!={'operation','input'}or type(payload['input'])is not dict):
        raise ValueError('expected a fixed task operation and exact input')
    operation,value=payload['operation'],payload['input']
    if operation not in('receive','view','propose','approve','start','continue'):
        raise ValueError('unsupported task operation')
    if operation=='receive':
        if set(value)!={'session','turn','source','text','reply_to'}:
            raise ValueError('expected complete trusted live input identity')
        event=TaskUserInput(**value)
    elif operation=='approve':
        if type(binding.host)is not TaskCardSelectionHost or set(value)!={'id','peer_id','session','card_id','task_id','action','version','revision'}:
            raise ValueError('expected exact trusted owner card action')
        event=TaskCardAction(**value)
    elif operation=='propose':
        if set(value)!={'question'}or not isinstance(value['question'],str):
            raise ValueError('expected displayed proposal question identity')
    elif value:
        raise ValueError('task execution input cannot choose a task or command')
    host=binding.host
    def invoke(recheck):
        def current():return binding.current()and recheck()is True and binding.current()
        if not current():raise PermissionError('startup task host changed')
        token=_CURRENT_CHECK.set(current)
        try:
            if operation=='receive':result=host.receive(event)
            elif operation=='view':result=host.view()
            elif operation=='propose':result=host.propose_selected(value['question'])
            elif operation=='approve':result=host.approve_card(event,recheck=current)
            else:result=host.request(operation,recheck=current)
            if not current():raise PermissionError('task host changed before result')
            return result
        finally:_CURRENT_CHECK.reset(token)
    return await run_task_call(runtime,invoke)


async def run_task_call(runtime, call, *, timeout=5):
    """Run one synchronous task API with an operation-scoped parent recheck.

call(recheck) runs in asyncio.to_thread with CURRENT propagated. A recheck
queries the real parent policy using permissions.recheck_parent() on the
worker event loop. Any denial/error is latched for this call. A later request
must independently reauthorize. Return does not mean a failed operation is
safe to repeat and never converts an unknown durable receipt to success.
"""
    if (not callable(call) or inspect.iscoroutinefunction(call) or
            type(timeout) not in (int,float) or not 0<timeout<=60 or
            asyncio.get_running_loop()is not runtime.loop):
        raise TypeError('expected synchronous task call on the actual worker loop')
    active=Event();active.set()
    denied=Event()

    def recheck():
        if not active.is_set()or denied.is_set()or runtime.permissions.current()is not True:
            denied.set();return False
        try:
            # A task callback accidentally calling recheck from the loop would
            # block that loop's own permission-result handler. Refuse it.
            try:loop=asyncio.get_running_loop()
            except RuntimeError:loop=None
            if loop is runtime.loop:
                denied.set();return False
            future=asyncio.run_coroutine_threadsafe(runtime.permissions.recheck_parent(),runtime.loop)
            try:allowed=future.result(timeout=timeout)
            except (CancelledError,TimeoutError):
                future.cancel();denied.set();return False
            current=(allowed is True and active.is_set()and not denied.is_set()and
                     runtime.permissions.current()is True)
            if not current:denied.set()
            return current
        except Exception:
            denied.set();return False

    def invoke():
        if not recheck():raise PermissionError('current task parent policy unavailable')
        result=call(recheck)
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):result.close()
            raise TypeError('task call returned an awaitable')
        if not recheck():raise PermissionError('task parent policy changed before completion')
        return result

    work=asyncio.create_task(asyncio.to_thread(invoke))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        active.clear();denied.set()
        # Keep storage/owned handles alive until the synchronous call observes
        # its delivered cancellation. No thread termination is attempted.
        while not work.done():
            try:await asyncio.shield(work)
            except asyncio.CancelledError:continue
            except Exception:break
        if not work.cancelled():
            try:work.result()
            except Exception:pass
        raise
    finally:
        active.clear()
