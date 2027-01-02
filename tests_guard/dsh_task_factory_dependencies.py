"""Trusted fixture factory reuses existing task host and fixed harmless child."""
import asyncio,json,os,subprocess,sys
from pathlib import Path
from types import SimpleNamespace
async def create_tasks(storage,options,*,is_authorized):
    from memory_guard.tasks import TaskStore
    from memory_guard.task_card_selection import TaskCardSelectionHost
    from memory_guard.task_execution import TaskExecutionHost,TaskRunBinding
    from memory_guard.task_worker_permissions import TaskWorkerBindings
    root=Path(options['root'])
    store=TaskStore(Path(options['store']),storage.scope.client,storage.scope.project);live=dict(build='A',attempt=1)
    for tid,title in[('UI-4','界面校验'),('API-8','接口校验')]:
        if store.resume(task_id=tid).get('task')is not None:continue
        store.checkpoint(tid,dict(title=title,goal=title,phase='准备',progress='待运行',next_step='计算',
            environment=live,allowed_actions=['compute'],constraints=['不得发布']),expected_revision=0,event_id='seed-'+tid)
    child=None;starts=[];checks=[];executions={};environment_reads=0
    marker=root/'final-submit-ready'

    def current(event):
        allowed=is_authorized(event)
        checks.append(dict(allowed=allowed,finalBoundary=marker.exists()))
        return allowed

    def inspect():
        return dict(pid=os.getpid(),parentPid=os.getppid(),processStarts=len(starts),startedOperations=list(starts),
            permissionQueries=list(checks),selectedTask=store.resume(task_id='UI-4')['task'],
            otherTask=store.resume(task_id='API-8')['task'],operationReceipt=store.receipt('owned-UI-4'),
            executionBinding=store.execution_binding('owned-UI-4'),processExit=None if child is None else child.poll())

    def save():
        (root/'worker-task-state.json').write_text(json.dumps(inspect(),ensure_ascii=False,indent=2),encoding='utf8')

    def observe(run):
        if child is None:
            if options.get('observe_root'):
                owned=Path(options['observe_root']);pid=int((owned/'owned-child.pid').read_text())
                if os.name=='nt':
                    import ctypes
                    from ctypes import wintypes
                    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
                    kernel.OpenProcess.argtypes=(wintypes.DWORD,wintypes.BOOL,wintypes.DWORD);kernel.OpenProcess.restype=wintypes.HANDLE
                    kernel.GetExitCodeProcess.argtypes=(wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD));kernel.GetExitCodeProcess.restype=wintypes.BOOL
                    kernel.CloseHandle.argtypes=(wintypes.HANDLE,)
                    handle=kernel.OpenProcess(0x1000,False,pid)
                    if handle:
                        try:
                            code=wintypes.DWORD()
                            if kernel.GetExitCodeProcess(handle,ctypes.byref(code))and code.value==259:return dict(run,status='running')
                        finally:kernel.CloseHandle(handle)
                else:
                    try:os.kill(pid,0)
                    except ProcessLookupError:pass
                    else:return dict(run,status='running')
                result=owned/'result.json'
                if result.exists():return dict(run,status='passed',evidence='result.json')
            return dict(run,status='unknown')
        if child.poll()is None:return dict(run,status='running')
        evidence=json.loads((root/'result.json').read_text())
        assert child.returncode==0 and evidence==dict(operation=run['id'],sum=42)
        return dict(run,status='passed',evidence='result.json')

    def factory(task,grant,session):
        binding=TaskRunBinding(task_id=task['task_id'],action='compute',version=grant['version'],revision=task['revision'],
            operation_id='owned-'+task['task_id'],session=session,environment=live,phase='运行',running_progress='运行中',
            passed_progress='通过',failed_progress='失败',next_phase='复核',next_step='读取报告',failure_next_step='核对失败')
        def environment():
            nonlocal environment_reads
            environment_reads+=1
            if environment_reads==2:marker.write_text('actual final environment boundary',encoding='utf8')
            return dict(live)
        def submit(operation):
            nonlocal child
            if options.get('observe_root'):raise AssertionError('restored task must only observe')
            starts.append(operation)
            code="import sys,json;from pathlib import Path;assert sys.stdin.readline().strip()=='finish';Path('result.json').write_text(json.dumps(dict(operation=sys.argv[1],sum=42)))"
            child=subprocess.Popen([getattr(sys,'_base_executable',sys.executable),'-I','-B','-c',code,operation],cwd=root,
                env={k:v for k,v in os.environ.items()if k.upper()in('SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')},
                stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            (root/'owned-child.pid').write_text(str(child.pid))
        execution=TaskExecutionHost(store,binding,submit=submit,observe=observe,live_environment=environment)
        executions[task['task_id']]=execution;return execution

    host=TaskCardSelectionHost(store,session=options['session'],is_current=is_authorized,environment=lambda:dict(live),
        action_for=lambda task:'compute',create_execution=factory,execution_for=executions.get,probe=observe)

    host_close=host.close
    def close():
        host_close()
        if child:
            if child.poll()is None:child.kill();child.wait(timeout=5)
            for stream in(child.stdin,child.stdout,child.stderr):
                if stream and not stream.closed:stream.close()
        save()

    host.close=close
    state=SimpleNamespace(host=host,inspect=inspect,child=lambda:child,save=save,store=store,starts=starts,checks=checks,executions=executions)
    sys.modules['_task_factory75_state']=state
    return TaskWorkerBindings(host)
