"""Actual local SDK tool/message flow, real owned process, synthetic interpretation."""
import json,os
from pathlib import Path
import subprocess,sys,tempfile
from memory_guard.tasks import TaskStore
from memory_guard.task_execution import TaskRunBinding,TaskExecutionHost
from memory_guard.task_selection import TaskSelectionHost,TaskUserInput
REPO=Path(__file__).resolve().parents[1]
CHILD="""
import sys,json
from pathlib import Path
with Path('starts.log').open('a') as f:f.write(sys.argv[1]+'\\n')
if sys.stdin.readline().strip()!='finish':sys.exit(9)
Path('result.json').write_text(json.dumps({'operation':sys.argv[1],'sum':42}))
"""
def main():
 sdk=Path(sys.argv[1]).resolve(strict=True)
 with tempfile.TemporaryDirectory(prefix='guard-selection-sdk-') as folder:
  root=Path(folder);store=TaskStore(root/'tasks.sqlite3','dsh','selection-fixture');live=dict(build='A',attempt=1)
  for tid,title in [('UI-4','界面校验'),('API-8','接口校验')]:store.checkpoint(tid,dict(title=title,goal=title,phase='准备',progress='待运行',next_step='计算',environment=live,allowed_actions=['compute'],constraints=['不得发布']),expected_revision=0,event_id='seed-'+tid)
  env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
  for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA'):env[k]=str(root)
  child_process=None;host=None;executions={};starts=[];forced=None;events=[];questions={}
  executable=getattr(sys,'_base_executable',sys.executable) if os.name=='nt' else sys.executable
  def factory(task,grant,session):
   binding=TaskRunBinding(task_id=task['task_id'],action='compute',version=grant['version'],revision=task['revision'],operation_id='owned-'+task['task_id'],session=session,environment=live,phase='运行',running_progress='运行中',passed_progress='通过',failed_progress='失败',next_phase='复核',next_step='读取报告',failure_next_step='核对失败')
   def submit(op):
    nonlocal child_process
    starts.append(op);child_process=subprocess.Popen([executable,'-I','-B','-X','utf8','-c',CHILD,op],cwd=root,env=env,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
   execution=TaskExecutionHost(store,binding,submit=submit,observe=probe,live_environment=lambda:dict(live));executions[task['task_id']]=execution;return execution
  def probe(run):
   if forced=='lost':return dict(run,status='lost')
   if child_process is None:return dict(run,status='unknown')
   if child_process.poll() is None:return dict(run,status='running')
   evidence=json.loads((root/'result.json').read_text());assert child_process.returncode==0 and evidence=={'operation':run['id'],'sum':42}
   return dict(run,status='passed',evidence='result.json')
  node=subprocess.Popen(['node',str(REPO/'tests_guard/task_selection_sdk.mjs'),str(root),str(sdk)],cwd=REPO,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf8',creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0));receipt=None
  try:
   for line in node.stdout:
    frame=json.loads(line)
    if frame['type']=='done':receipt=frame['receipt'];break
    try:
     op,payload=frame['operation'],frame['payload']
     if op=='ingress':
      payload=dict(payload)
      if payload.get('reply_to'):payload['reply_to']=questions.get(payload['reply_to'],'unregistered-question')
      event=TaskUserInput(**payload)
      if host is None:host=TaskSelectionHost(store,session=event.session,is_current=lambda _:True,environment=lambda:dict(live),action_for=lambda task:'compute',create_execution=factory,execution_for=executions.get,probe=probe)
      result=host.receive(event);events.append(event)
     elif op=='proposal':result=host.propose_selected(payload['question'])
     elif op=='bind-question':
      assert host.pending and host.pending['turn']==payload['old'] and payload['actual'] not in questions
      questions[payload['actual']]=payload['old'];result=dict(status='bound')
     elif op=='view':
      live_result,view=host._view('',live,task_id=host.selected)
      result=dict(status=live_result['status'],view=view,task_id=host.selected)
     elif op=='execute':result=host.request(payload['operation'],recheck=lambda:True)
     elif op=='test-state':
      forced=payload['status']
      if forced=='passed':_,err=child_process.communicate('finish\n',timeout=10);assert child_process.returncode==0,err
      result=dict(status='synthetic-state-ready')
     elif op=='inspect':
      result=dict(processStarts=len(starts),selectedTask=store.resume(task_id='UI-4')['task'],otherTask=store.resume(task_id='API-8')['task'],receipt=store.receipt('owned-UI-4'))
     else:raise ValueError('unknown fixture operation')
     response=dict(id=frame['id'],result=result)
    except Exception as e:response=dict(id=frame['id'],error=str(e))
    node.stdin.write(json.dumps(response,ensure_ascii=False)+'\n');node.stdin.flush()
   node.stdin.close();rc=node.wait(timeout=15);error=node.stderr.read();assert rc==0,(receipt,error)
   assert receipt['status']=='passed' and starts==['owned-UI-4']
   assert (root/'starts.log').read_text().splitlines()==starts
   assert store.receipt('owned-UI-4')['status']=='succeeded'
   receipt.update(realOwnedSubprocess=True,processExit=child_process.returncode,liveAuthorizationCollected=False,originalRunOnlyObserved=True)
   print(json.dumps(receipt,ensure_ascii=False))
  finally:
   if host:host.close()
   for child in (child_process,node):
    if child:
     if child.poll() is None:child.kill();child.wait(timeout=5)
     for stream in (child.stdin,child.stdout,child.stderr):
      if stream and not stream.closed:stream.close()
if __name__=='__main__':main()
