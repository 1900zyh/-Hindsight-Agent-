"""Fixture identities bind each execution to its parent's actual child handle.

PIDs may be reused after exit. Parent nonces identify independent launches.
Child boot nonces are generated once when the actual process module executes.
"""
from uuid import UUID


def _nonce(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError('expected a canonical execution nonce')
    return value


def execution(identity, *, launch_nonce, launcher_pid, returncode, expected_exit,
              parent_pid, allow_redirector=False):
    """Use parent-held inputs only after waiting for this specific child handle."""
    _nonce(launch_nonce)
    if (type(identity) is not dict or set(identity) != {'launchNonce','bootNonce','pid','parentPid'}
            or identity['launchNonce'] != launch_nonce):
        raise ValueError('child execution is not bound to this launch')
    _nonce(identity['bootNonce'])
    for pid in (launcher_pid,parent_pid,identity['pid'],identity['parentPid']):
        if type(pid) is not int or pid <= 0:
            raise ValueError('invalid process observation')
    if (type(returncode) is not int or type(expected_exit) is not int or returncode != expected_exit
            or type(allow_redirector) is not bool or launcher_pid == parent_pid
            or identity['pid'] == parent_pid):
        raise ValueError('independent completed child execution required')
    if allow_redirector:
        # Windows venv launchers can remain the actual Python host's parent.
        if not ((identity['pid'] == launcher_pid and identity['parentPid'] == parent_pid)
                or (identity['pid'] != launcher_pid and identity['parentPid'] == launcher_pid)):
            raise ValueError('host process is not bound to its launcher')
    elif identity['pid'] != launcher_pid or identity['parentPid'] != parent_pid:
        raise ValueError('child process does not match its parent handle')
    return dict(identity=dict(identity),launchNonce=launch_nonce,launcherPid=launcher_pid,
        returncode=returncode,expectedExit=expected_exit,parentPid=parent_pid,allowRedirector=allow_redirector)


def executions(records, expected_count):
    """Require complete distinct launches and boots, while allowing PID reuse."""
    if type(records) is not list or type(expected_count) is not int or len(records) != expected_count:
        raise ValueError('incomplete execution inventory')
    checked=[]
    for row in records:
        if type(row) is not dict or set(row) != {'identity','launchNonce','launcherPid','returncode',
                'expectedExit','parentPid','allowRedirector'}:
            raise ValueError('invalid execution receipt')
        checked.append(execution(row['identity'],launch_nonce=row['launchNonce'],
            launcher_pid=row['launcherPid'],returncode=row['returncode'],expected_exit=row['expectedExit'],
            parent_pid=row['parentPid'],allow_redirector=row['allowRedirector']))
    if (len({row['launchNonce'] for row in checked}) != expected_count
            or len({row['identity']['bootNonce'] for row in checked}) != expected_count):
        raise ValueError('replayed execution identity')
    return checked
