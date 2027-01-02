"""Actual local SDK task cards with a synthetic peer and scripted provider."""
import hashlib,json,os,subprocess,sys,tempfile
from pathlib import Path
REPO=Path(__file__).resolve().parents[1]
from memory_guard.tasks import TaskStore
from memory_guard.task_selection import TaskUserInput
from memory_guard.task_execution import TaskExecutionHost,TaskRunBinding
HERE=Path(__file__).resolve().parent

from memory_guard.task_card_selection import TaskCardAction,TaskCardSelectionHost

def main():
 sdk=Path(sys.argv[1]).resolve(strict=True)
 installed=[sdk/name for name in ('dsh-action-cards/lib/index.js','dsh-action-cards/lib/typert.host.js','dsh-api-gateway/lib/index.js','dsh-api-remote-access/lib/index.js','dsh-api-session-controller/lib/index.js')]
 before={str(path):hashlib.sha256(path.read_bytes()).hexdigest()for path in installed}
 with tempfile.TemporaryDirectory(prefix='guard-owner-card-')as folder:
  root=Path(folder);store=TaskStore(root/'tasks.sqlite3','dsh','card-fixture');live=dict(build='A',attempt=1)
  for tid,title in [('UI-4','界面校验'),('API-8','接口校验')]:store.checkpoint(tid,dict(title=title,goal=title,phase='准备',progress='待运行',next_step='计算',environment=live,allowed_actions=['compute'],constraints=['不得发布']),expected_revision=0,event_id='seed-'+tid)
  child=None;starts=[];host=None;executions={}
  def observe(run):
   if child is None:return dict(run,status='unknown')
   if child.poll()is None:return dict(run,status='running')
   evidence=json.loads((root/'result.json').read_text());assert child.returncode==0 and evidence==dict(operation=run['id'],sum=42)
   return dict(run,status='passed',evidence='result.json')
  def factory(task,grant,session):
   binding=TaskRunBinding(task_id=task['task_id'],action='compute',version=grant['version'],revision=task['revision'],operation_id='owned-'+task['task_id'],session=session,environment=live,phase='运行',running_progress='运行中',passed_progress='通过',failed_progress='失败',next_phase='复核',next_step='读取报告',failure_next_step='核对失败')
   def submit(operation):
    nonlocal child
    starts.append(operation)
    code="import sys,json;from pathlib import Path;assert sys.stdin.readline().strip()=='finish';Path('result.json').write_text(json.dumps(dict(operation=sys.argv[1],sum=42)))"
    executable=getattr(sys,'_base_executable',sys.executable)
    child=subprocess.Popen([executable,'-I','-B','-c',code,operation],cwd=root,env=env,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
   execution=TaskExecutionHost(store,binding,submit=submit,observe=observe,live_environment=lambda:dict(live));executions[task['task_id']]=execution;return execution
  env={k:v for k,v in os.environ.items()if k.upper()in('SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
  for key in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA'):env[key]=str(root)
  node=subprocess.Popen(['node',str(HERE/'task_card_sdk.mjs'),str(root),str(sdk),str(REPO)],cwd=REPO,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
  receipt=None
  try:
   for line in node.stdout:
    frame=json.loads(line)
    if frame.get('done'):receipt=frame['receipt'];break
    try:
     operation,payload=frame['operation'],frame['payload']
     if operation=='ingress':
      event=TaskUserInput(**payload)
      if host is None:host=TaskCardSelectionHost(store,session=event.session,is_current=lambda _:True,environment=lambda:dict(live),action_for=lambda task:'compute',create_execution=factory,execution_for=executions.get,probe=observe)
      result=host.receive(event)
     elif operation=='proposal':result=host.propose_selected(payload['cardId'])
     elif operation=='approve-card':result=host.approve_card(TaskCardAction(**payload),recheck=lambda:True)
     elif operation=='execute':result=host.request(payload['operation'],recheck=lambda:True)
     elif operation in ('inspect','finish'):
      if operation=='finish':
       assert child is not None
       _,error=child.communicate('finish\n',timeout=10);assert child.returncode==0,error
       terminal=host.request('continue',recheck=lambda:True);assert terminal['status']=='read_result'
      result=dict(processStarts=len(starts),selectedTask=store.resume(task_id='UI-4')['task'],otherTask=store.resume(task_id='API-8')['task'],operationReceipt=store.receipt('owned-UI-4'))
     else:raise ValueError('unsupported fixture operation')
     response=dict(id=frame['id'],result=result)
    except Exception as error:response=dict(id=frame['id'],error=repr(error))
    node.stdin.write(json.dumps(response,ensure_ascii=False)+'\n');node.stdin.flush()
   node.stdin.close();rc=node.wait(timeout=20);stderr=node.stderr.read()
   if receipt is None:raise AssertionError(stderr)
   after={str(path):hashlib.sha256(path.read_bytes()).hexdigest()for path in installed}
   receipt.update(nodeExit=rc,nodeStderr=stderr,realOwnedSubprocess=child is not None,processExit=None if child is None else child.returncode,liveRemoteLoginTested=False,actualHumanConsentCollected=False,formalDesktopLoaded=False,installedSourceHashes=before,unmodifiedInstallation=before==after)
   print(json.dumps(receipt,ensure_ascii=False))
   assert rc==0 and receipt['status']=='passed',(receipt.get('error'),stderr)
  finally:
   if host:host.close()
   for process in (node,child):
    if process:
     if process.poll()is None:process.kill();process.wait(timeout=5)
     for stream in (process.stdin,process.stdout,process.stderr):
      if stream and not stream.closed:stream.close()

if __name__=='__main__':main()
