"""Bounded observations from this task read, with no execution capability."""
from .ledger import encode
from .task_resume import _matches_run


def runtime_view(result, live, observations):
    """Expose current owned probe status without process IDs or source paths."""
    if (result.get('status') not in ('track','verify','read_result') or
            result.get('changed_fields') or result.get('unchecked_fields')):
        return None
    task=result.get('task')
    if type(task) is not dict:
        return None
    run=task.get('run')
    if (type(run) is not dict or not _matches_run(run,live) or
            result.get('lease') is not None or len(observations)!=1):
        return dict(status='unknown',new_execution=False)
    observed=observations[0]
    if type(observed) is not dict or any(
            key not in run or key not in observed or encode(run[key])!=encode(observed[key])
            for key in ('id','build','attempt')):
        return dict(status='unknown',new_execution=False)
    status=observed.get('status')
    if status=='running' and result['status']=='track':
        return dict(status='running',source='current_host_probe',new_execution=False)
    if status in ('passed','failed','exited') and result['status']=='read_result':
        # Result availability alone does not verify the contents or the build's
        # test outcome. Those remain in the existing operation readback path.
        return dict(status='result_available',source='current_host_probe',new_execution=False)
    return dict(status='unknown',new_execution=False)
