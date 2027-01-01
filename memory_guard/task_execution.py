"""Trusted host composition of TaskStore execution and observed checkpoints.

Only start() submits work. continue_task() probes an existing host operation and
records a verified observation. No stored text is treated as a command or grant.
submit/observe, current environment and phase labels come from the host. Natural
language interpretation and evidence verification remain that host's duty.
"""
from dataclasses import asdict, dataclass, replace
import inspect
import json

from .ledger import fingerprint
from .tasks import TaskStore, _check, _known, _environment_changes


def clone(value):
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


@dataclass(frozen=True, kw_only=True)
class TaskRunBinding:
    task_id: str
    action: str
    version: int
    revision: int
    operation_id: str
    session: str
    environment: dict
    phase: str
    running_progress: str
    passed_progress: str
    failed_progress: str
    next_phase: str
    next_step: str
    failure_next_step: str
    completes_task: bool = False
    lease_id: str = ''


class TaskExecutionHost:
    """One fixed approved operation, with durable recovery through TaskStore.

    submit(operation_id) synchronously submits once and returns None. It owns
    the actual handle. observe(run) reads that existing handle or durable result
    and echoes id/build/attempt and optional branch/environment plus status.
    Only passed/failed with a known evidence reference are terminal. Unknown,
    lost and timeout observations leave the operation unconfirmed.
    """
    def __init__(self, store, binding, *, submit, observe, live_environment):
        if type(store) is not TaskStore or type(binding) is not TaskRunBinding:
            raise TypeError('expected a fixed task store and run binding')
        _check(binding.task_id, binding.action, binding.operation_id, binding.session)
        if (type(binding.version) is not int or binding.version <= 0 or
                type(binding.revision) is not int or binding.revision <= 0 or
                type(binding.environment) is not dict or type(binding.completes_task) is not bool or
                not all(callable(f) and not inspect.iscoroutinefunction(f)
                        for f in (submit, observe, live_environment))):
            raise ValueError('invalid task execution binding')
        # Process tracking already requires these fields in TaskStore._run_status.
        if not all(_known(binding.environment.get(k)) for k in ('build', 'attempt')):
            raise ValueError('run tracking requires known build and attempt')
        self.store, self.binding = store, replace(binding, environment=clone(binding.environment))
        self.description = clone(asdict(self.binding))
        self.environment = clone(binding.environment)
        self.submit, self.observe, self.live_environment = submit, observe, live_environment
        self.run = {**self.environment, 'id':binding.operation_id, 'status':'started'}
        self.prefix = 'host-run-' + fingerprint([store.client,store.project,binding.task_id,binding.operation_id])

    def _live(self):
        live = self.live_environment()
        if type(live) is not dict or any(_environment_changes(self.environment, live)):
            return None
        return clone(live)

    def _write(self, kind, changes, revision):
        return self.store.checkpoint(self.binding.task_id, changes,
            expected_revision=revision, event_id=self.prefix+'-'+kind, session=self.binding.session)

    def _running(self):
        b = self.binding
        return self._write('started', dict(run=self.run, phase=b.phase,
            progress=b.running_progress), b.revision)

    def _host_current(self,recheck):
        if recheck is None:
            return
        if not callable(recheck):
            raise TypeError('expected a synchronous current host check')
        result=recheck()
        if inspect.isawaitable(result):
            if inspect.iscoroutine(result):result.close()
            raise TypeError('expected a synchronous current host check')
        if result is not True:
            raise PermissionError('current execution host unavailable')

    def start(self, *, recheck=None):
        self._host_current(recheck)
        b = self.binding
        live = self._live()
        self._host_current(recheck)
        if live is None:
            return dict(status='verify', executed=False)
        if not self.store.bind_execution(b.operation_id,self.description):
            return dict(status='blocked',executed=False)
        submitted = False
        def run(operation_id):
            nonlocal submitted
            # This callback runs inside TaskStore's final dispatch transaction.
            # Re-read the actual environment at the host submission boundary.
            if self._live() is None:
                raise PermissionError('task environment changed before dispatch')
            self._host_current(recheck)
            result = self.submit(operation_id)
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise TypeError('expected synchronous host submission')
            if result is not None:
                raise TypeError('submission must return None, terminal evidence comes from observe')
            submitted = True
            return None
        receipt = self.store.execute_once(b.task_id,b.action,version=b.version,
            operation_id=b.operation_id,run=run,session=b.session,lease_id=b.lease_id,environment=live)
        self._host_current(recheck)
        checkpoint = self._running() if submitted else None
        self._host_current(recheck)
        return dict(receipt, checkpoint=checkpoint)

    def continue_task(self, *, recheck=None):
        """Observe the fixed operation. This method never calls submit/start."""
        self._host_current(recheck)
        b = self.binding
        if self.store.execution_binding(b.operation_id) != self.description:
            return dict(status='blocked',executed=False)
        receipt = self.store.receipt(b.operation_id)
        if (receipt is None or (receipt['task'],receipt['action'],receipt['version']) !=
                (b.task_id,b.action,b.version) or receipt['status'] not in ('unknown','succeeded','failed')):
            return dict(status='blocked', executed=False)
        if self._live() is None:
            return dict(status='verify', executed=False)
        self._host_current(recheck)
        try:
            result = self.observe(clone(self.run))
        except (OSError,TimeoutError,ValueError):
            return dict(status='verify', executed=False)
        self._host_current(recheck)
        if not isinstance(result,dict) or any(result.get(k)!=v for k,v in self.run.items() if k!='status'):
            return dict(status='verify', executed=False)
        if self._live() is None:
            return dict(status='verify', executed=False)
        self._host_current(recheck)
        status = result.get('status')
        if status == 'running':
            receipt = self.store.receipt(b.operation_id)
            if receipt is None or receipt['status'] != 'unknown':
                return dict(status='verify', executed=False)
            self._host_current(recheck)
            checkpoint = self._running()
            self._host_current(recheck)
            task = checkpoint.get('task') or {}
            valid = (checkpoint['status'] in ('saved','merged','duplicate') and task.get('run')==self.run and
                     not checkpoint.get('conflicts') and (checkpoint['status'] != 'duplicate' or
                     type(checkpoint.get('applied_revision')) is int and checkpoint['applied_revision'] > 0))
            return dict(status='track' if valid else 'verify',executed=False,checkpoint=checkpoint)
        if status not in ('passed','failed') or not isinstance(result.get('evidence'),str) or not _known(result['evidence']):
            return dict(status='verify', executed=False)
        evidence = result['evidence']
        _check(evidence)
        outcome = 'succeeded' if status=='passed' else 'failed'
        if receipt['status']=='unknown':
            self._host_current(recheck)
            self.store.reconcile(b.operation_id,evidence,outcome=outcome)
            self._host_current(recheck)
            receipt = self.store.receipt(b.operation_id)
        if receipt is None or (receipt['status'],receipt['evidence'])!=(outcome,evidence):
            return dict(status='verify',executed=False)
        events = self.store.history(b.task_id)
        terminal = next((e for e in events if e['event']==self.prefix+'-terminal'),None)
        if terminal is not None:
            self._host_current(recheck)
            checkpoint = self._write('terminal',terminal['patch'],terminal['base'])
            self._host_current(recheck)
            applied = (type(terminal.get('revision')) is int and terminal['revision'] > 0 and
                       not terminal.get('conflicts') and checkpoint['status']=='duplicate' and
                       type(checkpoint.get('applied_revision')) is int and checkpoint['applied_revision'] > 0)
            return dict(status='read_result' if applied else 'verify',
                executed=False,outcome=outcome,evidence=evidence,checkpoint=checkpoint)
        started = next((e for e in events if e['event']==self.prefix+'-started' and e['revision']),None)
        revision = started['revision'] if started else b.revision
        current = self.store.resume(task_id=b.task_id)['task']
        if current is None:
            return dict(status='verify',executed=False)
        refs = current.get('evidence',[])
        refs = refs if isinstance(refs,list) else [refs]
        refs = list(dict.fromkeys([*refs,evidence]))
        passed = status=='passed'
        changes = dict(run={**self.run,'status':status,'evidence':evidence}, evidence=refs,
            phase=b.next_phase if passed else b.phase,
            progress=b.passed_progress if passed else b.failed_progress,
            next_step=b.next_step if passed else b.failure_next_step)
        if passed and b.completes_task:
            changes['status']='completed'
        self._host_current(recheck)
        checkpoint = self._write('terminal',changes,revision)
        self._host_current(recheck)
        applied = (checkpoint['status'] in ('saved','merged','duplicate') and not checkpoint.get('conflicts') and
                   (checkpoint['status'] != 'duplicate' or type(checkpoint.get('applied_revision')) is int and
                    checkpoint['applied_revision'] > 0))
        return dict(status='read_result' if applied else 'verify',
            executed=False,outcome=outcome,evidence=evidence,checkpoint=checkpoint)
