"""Read one host-bound checkpoint, never an action, grant or process command."""
from collections.abc import Callable
from dataclasses import dataclass, field

from .checkpoint_time import notice
from .ledger import Scope, encode, fingerprint
from .reader import _state
from .tasks import (TaskStore, _check, _known, _matching_tasks, _named_question, _selector,
                    checkpoint_column, paused_checkpoint_question, requested_task_id)


@dataclass(frozen=True, kw_only=True)
class TaskResumeRequest:
    """Only a trusted host may select a prior task or inspect a running job.

    Supply live values from the registered project and a bounded, read-only
    probe of an existing host-owned handle. Never run a command from a record.
    """
    scope: Scope
    task_id: str | None = None
    session: str = ''
    environment: dict = field(default_factory=dict, repr=False)
    probe: Callable | None = field(default=None, repr=False)


def _identity(task):
    return {k: task[k] for k in ('task_id', 'title') if k in task}


def _matches_run(run, live):
    # A checkpoint can advance while its run still names an earlier build.
    # Match the actual run independently before touching the host handle.
    for key in ('build', 'attempt', 'branch', 'environment'):
        if key in ('build', 'attempt') or key in run:
            if not _known(run.get(key)) or not _known(live.get(key)) or encode(run[key]) != encode(live[key]):
                return False
    return True


def _probe(run, live, observe, observations):
    if not _matches_run(run, live):
        return None
    result = observe(dict(run))
    if not isinstance(result, dict):
        return None
    for key in ('id', 'build', 'attempt', 'branch', 'environment'):
        if key in ('id', 'build', 'attempt') or key in result:
            expected = run.get(key, live.get(key))
            if not _known(result.get(key)) or encode(result[key]) != encode(expected):
                return None
    # Bind receipt identity even when two probes yield the same status.
    observations.append({k: result[k] for k in ('id', 'build', 'attempt', 'status', 'evidence') if k in result})
    return result


def _project(result, live):
    status = result['status']
    row = {'任务': status, '允许执行': False, '检查点': []}
    if status == 'missing' and result.get('reason') == 'task_binding_conflict':
        # Report the relation between the request and its binding without
        # exposing either ID, checkpoint existence, or any stored metadata.
        row['reason'] = 'task_binding_conflict'
    elif status == 'choose':
        row['检查点'] = [_identity(t) for t in result['candidates']]
        row['提示'] = '请先选择具体任务，等待选择期间不得执行。'
    elif status == 'degraded':
        row['提示'] = result['notice']
    elif result.get('summary'):
        changed, unchecked = result.get('changed_fields', []), result.get('unchecked_fields', [])
        row.update(changed_fields=changed, unchecked_fields=unchecked,
                   test=result['test'], deployment=result['deployment'])
        if changed or unchecked:
            row['提示'] = result['notice']
        if 'branch' in changed + unchecked:
            row['任务'] = 'verify'
            return row
        summary, task = result['summary'], result['task']
        # A terminal run can bypass probing, and an old test may have no
        # counterpart in the saved environment. Neither proves current progress.
        if status == 'ready' and (
                task.get('run') and not _matches_run(task['run'], live)
                or any(task.get(k) and result[k] in ('recheck', 'unknown') for k in ('test', 'deployment'))):
            row['任务'] = status = 'verify'
        if status in ('ready', 'paused') and not (changed or unchecked):
            # No raw environment, historical grant, process handle or plan.
            row['检查点'] = [{k: v for k, v in summary.items() if k not in ('branch', 'authorization_source')}]
            if status == 'paused':
                row['检查点'][0].pop('next_step', None)
        else:
            row['检查点'] = [_identity(summary) | {k: summary[k] for k in ('constraints', 'risk') if k in summary}]
    return row


def _resume(store, selector, request, live, window, observations):
    selected = request.task_id
    expected = requested_task_id(selector)
    if expected == '':
        return {'status': 'missing', 'reason': 'invalid_task_selector'}
    if expected is not None and selected is not None and expected != selected:
        return {'status': 'missing', 'reason': 'task_binding_conflict'}
    # A host's previous selection cannot override the activity date or topic.
    if selected is not None and window is not None:
        check = store.resume(selector, environment=live, activity_window=window, _timeout=.3)
        if check['status'] == 'degraded':
            return check
        choices = check['candidates'] if check['status'] == 'choose' else [check.get('summary')]
        if not any(t and t['task_id'] == selected for t in choices):
            return {'status': 'missing'}
        window = None
    elif selected is not None and _selector(selector):
        check = store.resume(task_id=selected, environment=live, _timeout=.3)
        if check['status'] in ('degraded', 'missing'):
            return check
        # A direct host selection bypasses the store's state filter. Never
        # probe an active run in response to a question about a pause.
        if paused_checkpoint_question(selector) and check['status'] != 'paused':
            return {'status': 'missing'}
        if not _matching_tasks([check['task']], selector, _named_question(selector)):
            return {'status': 'missing'}
    probe = None
    if request.probe is not None:
        def probe(run):
            return _probe(run, live, request.probe, observations)
    return store.resume(selector, task_id=selected, session=request.session, environment=live,
                        activity_window=window, probe=probe, _timeout=.3)


def read_task(ledger, branch, lookup, query, *, selector=None, window=None, budget=1800):
    if lookup is None or not query.strip():
        return None
    revision = _state(ledger)
    request = lookup(query)
    if request is None:
        return None
    if (type(request) is not TaskResumeRequest or request.scope != ledger.scope
            or type(request.environment) is not dict or type(request.session) is not str
            or request.probe is not None and not callable(request.probe)):
        raise ValueError('invalid task binding')
    if request.task_id is not None:
        _check(request.task_id)
    live = dict(request.environment)
    live.setdefault('branch', branch)
    if not isinstance(live['branch'], str) or branch and branch != live['branch']:
        raise PermissionError('task branch mismatch')
    selector = query if selector is None else selector
    observations = []
    store = TaskStore(ledger.directory / 'tasks.sqlite3', request.scope.client, request.scope.project)
    result = _resume(store, selector, request, live, window, observations)
    # An absent task store must not reveal a time receipt for a binding
    # already ruled out by the question. Do not replace that refusal.
    if (result.get('reason') not in ('invalid_task_selector', 'task_binding_conflict')
            and (result['status'] == 'degraded' or not store.path.is_file())):
        message = None if window else notice(ledger, request.task_id or _selector(selector), live['branch'])
        if message:
            result = dict(status='degraded', notice=message)
    row = _project(result, live)
    # The normal checkpoint stays compact. An explicitly requested field is
    # read from this same, already scoped snapshot, then checked against the
    # whole-context budget below. Never clip a requested value or its caveats.
    column = checkpoint_column(selector)
    if column and column[1] in ('phase', 'goal', 'progress', 'next_step'):
        field = column[1]
        if (row['任务'] in ('ready', 'paused') and len(row['检查点']) == 1
                and field in row['检查点'][0] and result.get('task')
                and row['检查点'][0]['task_id'] == result['task']['task_id']):
            row['检查点'][0][field] = result['task'][field]
    # A replay of a named checkpoint does not prove that the host selected
    # it for a later, otherwise anonymous question.
    if (request.task_id is not None and (column := checkpoint_column(selector)) and column[0] is None
            and len(row['检查点']) == 1 and row['检查点'][0]['task_id'] == request.task_id):
        row['已选任务'] = True
    context = encode(row)
    if len(context.encode()) > budget:
        context = encode({'任务': 'degraded', '检查点': [], '允许执行': False,
                          '提示': '任务信息超出预算，请先核对完整检查点和限制，勿重复启动。'})
        if len(context.encode()) > budget:
            context = ''
    if _state(ledger) != revision:
        raise RuntimeError('task state changed during read')
    stamp = fingerprint([request.task_id, request.session, live, window, row, observations])
    return dict(revision=revision, context=context, task_binding=stamp, retrieved=[], injected=[])
