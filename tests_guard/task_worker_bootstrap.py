"""Actual fixed task binding on candidate worker, synthetic fixture callbacks."""
import asyncio,json,os,subprocess,sys
from pathlib import Path
from types import SimpleNamespace
from memory_guard_worker import WorkerBindings


async def create_worker(runtime):
    sys.path.insert(0,runtime.options['repository'])
    from memory_guard import Ledger,Scope
    from memory_guard.dsh_storage import DshHostStorage
    from memory_guard.tasks import TaskStore
    from memory_guard.task_card_selection import TaskCardSelectionHost
    from memory_guard.task_execution import TaskExecutionHost,TaskRunBinding
    from memory_guard.task_worker_permissions import TaskWorkerBindings,task_request_current
    root=Path(runtime.options['root']);scope=Scope('dsh','card-fixture')
    ledger=Ledger(root/'ledger',scope,create=True)
    sources=SimpleNamespace(scope=scope,bank='card-bank',engine=None,request=None)
    storage=DshHostStorage(ledger,sources,bank_id='card-bank',scope_identity=runtime.binding['scope_identity'],
        is_authorized=runtime.permissions.admission_current)
    store=TaskStore(root/'tasks.sqlite3','dsh','card-fixture');live=dict(build='A',attempt=1)
    for tid,title in[('UI-4','界面校验'),('API-8','接口校验')]:
        store.checkpoint(tid,dict(title=title,goal=title,phase='准备',progress='待运行',next_step='计算',
            environment=live,allowed_actions=['compute'],constraints=['不得发布']),expected_revision=0,event_id='seed-'+tid)
    child=None;starts=[];checks=[];executions={};environment_reads=0
    marker=root/'final-submit-ready'

    def current(event):
        allowed=task_request_current()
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
        if child is None:return dict(run,status='unknown')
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
            starts.append(operation)
            code="import sys,json;from pathlib import Path;assert sys.stdin.readline().strip()=='finish';Path('result.json').write_text(json.dumps(dict(operation=sys.argv[1],sum=42)))"
            child=subprocess.Popen([getattr(sys,'_base_executable',sys.executable),'-I','-B','-c',code,operation],cwd=root,
                env={k:v for k,v in os.environ.items()if k.upper()in('SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')},
                stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        execution=TaskExecutionHost(store,binding,submit=submit,observe=observe,live_environment=environment)
        executions[task['task_id']]=execution;return execution

    host=TaskCardSelectionHost(store,session=runtime.options['session'],is_current=current,environment=lambda:dict(live),
        action_for=lambda task:'compute',create_execution=factory,execution_for=executions.get,probe=observe)

    # Only diagnostics are intercepted. Task operations go through the new
    # product worker dispatcher, exact schema and actual parent permission RPC.
    dispatch=storage.dispatch
    async def diagnostics(operation,payload,*,recheck):
        if operation=='status'and set(payload)=={'diagnostic'}and payload['diagnostic']in('inspect','release-child'):
            async with runtime.task_serial:
                if payload['diagnostic']=='release-child':
                    assert child is not None
                    _,error=await asyncio.to_thread(child.communicate,'finish\n',timeout=5)
                    assert child.returncode==0,error
                value=await asyncio.to_thread(inspect)
                await asyncio.to_thread(save)
                return value
        return await dispatch(operation,payload,recheck=recheck)
    storage.dispatch=diagnostics

    def close():
        host.close()
        if child:
            if child.poll()is None:child.kill();child.wait(timeout=5)
            for stream in(child.stdin,child.stdout,child.stderr):
                if stream and not stream.closed:stream.close()
        save()

    return WorkerBindings(storage,close=close,tasks=None if runtime.options.get('disableTasks')else TaskWorkerBindings(host))
