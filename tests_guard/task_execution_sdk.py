"""Run actual local SDK tool events against a fixed task execution host."""
import json,os
from pathlib import Path
import subprocess,sys,tempfile
from memory_guard import Ledger,Scope
from memory_guard.task_execution import TaskExecutionHost,TaskRunBinding
from memory_guard.tasks import TaskStore
from memory_guard.task_resume import TaskResumeRequest,read_task
from memory_guard.reader import _state

REPO=Path(__file__).resolve().parents[1]
CHILD="""
import json,sys
from pathlib import Path
code=int(sys.argv[2])
with Path('starts.log').open('a') as f:f.write(sys.argv[1]+'\\n')
if sys.stdin.readline().strip()!='finish':sys.exit(9)
Path('result.json').write_text(json.dumps({'operation':sys.argv[1],'sum':42,'code':code}))
sys.exit(code)
"""

def main():
 sdk=Path(sys.argv[1]).resolve(strict=True);package=Path(sys.argv[2]).resolve(strict=True)
 code=3 if len(sys.argv)>3 and sys.argv[3]=='failure' else 0
 with tempfile.TemporaryDirectory(prefix='guard-sdk-task-') as folder:
  root=Path(folder)
  scope=Scope('dsh','synthetic-task');ledger=Ledger(root/'guard',scope,create=True)
  store=TaskStore(ledger.directory/'tasks.sqlite3',scope.client,scope.project)
  live={'build':'fixture-build','attempt':1}
  store.checkpoint('verify',dict(title='临时计算校验',phase='执行校验',progress='待执行',next_step='执行计算',
   constraints=['仅临时计算，不发布'],allowed_actions=['run'],environment=live,evidence=['task-origin']),
   expected_revision=0,event_id='initial',session='owner')
  proposal=store.propose('verify','run',session='owner',turn='question',expected_revision=1)
  approved=store.confirm('verify','run',session='owner',turn='question',version=proposal['version'],
   reply='确认',source='synthetic-current-owner-reply',origin='live_user')
  assert approved['status']=='approved'
  binding=TaskRunBinding(task_id='verify',action='run',version=proposal['version'],revision=1,
   operation_id='sdk-owned-operation',session='owner',environment=live,phase='执行校验',running_progress='正在运行',
   passed_progress='计算通过',failed_progress='计算失败',next_phase='复核结果',next_step='读取计算报告',failure_next_step='核对失败报告')
  env={k:v for k,v in os.environ.items() if k.upper() in ('PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
  for key in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP','TMPDIR'):env[key]=str(root)
  owned={};starts=[];operations=[]
  executable=getattr(sys,'_base_executable',sys.executable) if os.name=='nt' else sys.executable
  def submit(op):
   starts.append(op)
   owned['child']=subprocess.Popen([executable,'-I','-B','-X','utf8','-c',CHILD,op,str(code)],cwd=root,env=env,
    stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,
    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
  def observe(run):
   child=owned['child']
   if child.poll() is None:return dict(run,status='running')
   proof=json.loads((root/'result.json').read_text())
   assert proof=={'operation':run['id'],'sum':42,'code':code} and child.returncode==code
   return dict(run,status='passed' if code==0 else 'failed',evidence='result.json')
  host=TaskExecutionHost(store,binding,submit=submit,observe=observe,live_environment=lambda:dict(live))
  node=subprocess.Popen(['node',str(REPO/'tests_guard/task_execution_sdk.mjs'),str(root),str(sdk),str(package),'failure' if code else 'success'],
   cwd=REPO,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf8',
   creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
  receipt=None
  try:
   for line in node.stdout:
    frame=json.loads(line)
    if frame['type']=='done':receipt=frame['receipt'];break
    try:
     op,payload=frame['operation'],frame['payload'];operations.append(op)
     if op=='read':
      assert payload['scope']['client']=='dsh' and payload['scope']['project']==scope.project
      result=({'revision':_state(ledger),'context':''} if payload['operation']=='revision' else
       read_task(ledger,'',lambda _:TaskResumeRequest(scope=scope,task_id='verify',session='current',environment=live),payload['query']))
      if payload['operation']=='context':result.update(answer='',method='context')
     elif op=='start':
      result=host.start()
      assert result['checkpoint']['status']=='saved'
      child=owned['child'];_,err=child.communicate('finish\n',timeout=10)
      assert child.returncode==code,err
     elif op=='continue':result=host.continue_task()
     else:raise ValueError('unknown fixed test operation')
     answer={'id':frame['id'],'result':result}
    except Exception as error:answer={'id':frame['id'],'error':str(error)}
    node.stdin.write(json.dumps(answer,ensure_ascii=False)+'\n');node.stdin.flush()
   node.stdin.close();node_code=node.wait(timeout=15);errors=node.stderr.read()
   assert node_code==0,errors+str(receipt)
   assert receipt and receipt['status']=='passed',receipt
   assert store.receipt(binding.operation_id)['status']==('succeeded' if code==0 else 'failed')
   assert starts==['sdk-owned-operation'] and (root/'starts.log').read_text().splitlines()==starts
   terminal=store.resume(task_id='verify')['task'];assert terminal['revision']==3 and terminal['progress']==('计算通过' if code==0 else '计算失败')
   receipt.update(processStarts=len(starts),processExit=owned['child'].returncode,scenario='failure' if code else 'success',
    operationTrace=operations,taskFinal=terminal,operationReceipt=store.receipt(binding.operation_id),
    actualSdkToolEvents=True,realTaskStore=True,actualOwnedSubprocess=True,
    parentAttestedAuthorization=True,liveUserAuthorizationCollected=False,formalDesktopLoaded=False)
   print(json.dumps(receipt,ensure_ascii=False))
  finally:
   if node.poll() is None:node.kill();node.wait(timeout=5)
   for stream in (node.stdin,node.stdout,node.stderr):
    if stream and not stream.closed:stream.close()
   child=owned.get('child')
   if child:
    if child.poll() is None:child.kill();child.wait(timeout=5)
    for stream in (child.stdin,child.stderr):
     if stream and not stream.closed:stream.close()
if __name__=='__main__':main()
