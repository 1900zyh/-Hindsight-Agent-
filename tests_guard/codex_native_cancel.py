"""Actual Windows exec native Ctrl+C, explicit CLI and temporary profile only.

The CLI consumes a synthetic correction while its loopback request waits.
Actual Node hooks persist preparation. Ctrl+C targets only the new hidden
console. Recovery must keep the abort notice in review and block beforeRead.
This revokes actual storage permission before recovery even when original consumption is confirmed. No model accuracy claim.
"""
from pathlib import Path
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from types import SimpleNamespace
import sys,subprocess,threading,json,shutil,asyncio,hashlib,os,argparse
ROOT=Path(__file__).parent;PROMPT='之前driver版本记错了，正确是7。'
entered,release=threading.Event(),threading.Event();requests=[]

def interruption_binding(rows,*,prompt):
 if type(rows)is not list or not rows or any(type(row)is not dict or type(row.get('ordinal'))is not int or row['ordinal']!=i for i,row in enumerate(rows)):
  raise ValueError('complete contiguous native log required')
 users=[r for r in rows if r.get('type')=='event_msg'and r.get('payload',{}).get('type')=='item_completed'and r['payload'].get('item',{}).get('type')=='UserMessage']
 aborts=[r for r in rows if r.get('type')=='event_msg'and r.get('payload',{}).get('type')=='turn_aborted']
 notices=[r for r in rows if r.get('type')=='response_item'and r.get('payload',{}).get('internal_chat_message_metadata_passthrough',{}).get('content_item_kinds')==['generic.turn_aborted']]
 if len(users)!=1 or len(aborts)!=1 or len(notices)!=1:raise ValueError('one native user notice and abort required')
 u,a,n=users[0],aborts[0],notices[0]
 if (u['payload']['item'].get('content')not in ([dict(type='text',text=prompt)],[dict(type='text',text=prompt,text_elements=[])])or
     a['payload'].get('reason')!='interrupted'or u['payload'].get('turn_id')!=a['payload'].get('turn_id')or
     a['payload'].get('root_turn_id')!=u['payload'].get('turn_id')or not u['ordinal']<n['ordinal']<a['ordinal']or
     any(r.get('payload',{}).get('type')=='task_complete'for r in rows)):raise ValueError('native interruption binding changed')
 return dict(turn_id=u['payload']['turn_id'],user_ordinal=u['ordinal'],notice_ordinal=n['ordinal'],abort_ordinal=a['ordinal'],native_interruption=dict(format='codex-native-interruption-v1',user=dict(ordinal=u['ordinal'],type=u['type'],payload_type=u['payload']['type'],item_type=u['payload']['item']['type'],turn_id=u['payload']['turn_id']),notice=dict(ordinal=n['ordinal'],type=n['type'],content_item_kinds=n['payload']['internal_chat_message_metadata_passthrough']['content_item_kinds']),abort=dict(ordinal=a['ordinal'],type=a['type'],payload_type=a['payload']['type'],turn_id=a['payload']['turn_id'],root_turn_id=a['payload']['root_turn_id'],reason=a['payload']['reason'])))

def validate_receipt(value):
 if type(value)is not dict:raise ValueError('receipt required')
 for flag in ['actualCLI','actualOfficialNodeHooks','actualPrivateIPC','actualLocalStores','nativeInterrupted','preparedBeforeInterrupt','beforeReadBlocked','signalAcknowledged']:
  if value.get(flag)is not True:raise ValueError('incomplete native chain')
 if(value.get('status')!='passed'or value.get('hostCancelCalled')is not False or type(value.get('cliExitCode'))is not int or value.get('cliExitCode')!=1 or
    any(type(value.get(key))is not int or value[key]!=0 for key in ['hostCancelCalls','qualifiedOriginals','engineCalls','realModelCalls'])or
    value.get('operations')!=['prepare','readTranscript','foldTranscript','qualify']or not(type(value.get('qualificationCalls'))is int and value['qualificationCalls']==1)or
    type(value.get('folds'))is not list or len(value['folds'])!=1 or
    value['folds'][0].get('state')!='consumed' or value['folds'][0].get('terminal_kind')!='turn_aborted' or value['folds'][0].get('terminal_reason')!='interrupted' or
    value.get('currentStoragePermissionRevoked')is not True or value.get('storageResults')!=[dict(operation='prepare',status='prepared',qualified=False),dict(operation='qualify',status='blocked',qualified=False)]or
    value.get('host',{}).get('recoverRejected')is not True or value.get('host',{}).get('readBlocked')is not True or
    value.get('ledger',{}).get('value')!='6'or value.get('ledger',{}).get('revision')!=1):raise ValueError('unsafe native receipt')
 orders=[value.get(k)for k in ['nativeUserOrdinal','nativeNoticeOrdinal','nativeAbortOrdinal']]
 if any(type(n)is not int or n<0 for n in orders)or not orders[0]<orders[1]<orders[2]:raise ValueError('native event order unavailable')
 binding=value.get('native_interruption',{});u=binding.get('user',{});n=binding.get('notice',{});a=binding.get('abort',{})
 if (binding.get('format')!='codex-native-interruption-v1' or [u.get('ordinal'),n.get('ordinal'),a.get('ordinal')]!=orders or
     u.get('type')!='event_msg' or u.get('payload_type')!='item_completed' or u.get('item_type')!='UserMessage' or
     n.get('type')!='response_item' or n.get('content_item_kinds')!=['generic.turn_aborted'] or
     a.get('type')!='event_msg' or a.get('payload_type')!='turn_aborted' or a.get('reason')!='interrupted' or
     not isinstance(u.get('turn_id'),str) or not u['turn_id'] or a.get('turn_id')!=u['turn_id'] or a.get('root_turn_id')!=u['turn_id']):raise ValueError('native persisted interruption binding changed')
 return True
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_POST(self):
  size=int(self.headers.get('Content-Length',0));assert self.path=='/v1/responses'and 0<size<=4*1024*1024
  assert not self.headers.get('Authorization')and not self.headers.get('Cookie')
  requests.append(dict(headers=list(self.headers.raw_items()),body=json.loads(self.rfile.read(size))));entered.set();release.wait(20)
  try:self.send_error(499)
  except OSError:pass
async def run_native_cancel(*,repository,cli,package,output_root,expected_cli_version,expected_cli_sha256,project_id='synthetic-native-cancel',preparation_only=False):
 if os.name!='nt':raise RuntimeError('explicit Windows console probe required')
 REPO,CLI,package,output_root=(Path(p).resolve(strict=True)for p in [repository,cli,package,output_root])
 sys.path.insert(0,str(REPO))
 from tests_guard import codex_wire as wire
 from memory_guard import Ledger,Scope,Claim
 from memory_guard.codex_storage import CodexHostStorage
 from memory_guard.codex_transcript_reader import CodexTranscriptReader
 from memory_guard.codex_recovery import fold_codex_original
 EXPECTED=wire.CLIIdentity(expected_cli_version,expected_cli_sha256)
 entered.clear();release.clear();requests.clear()
 root=output_root/'native-cancel';root.mkdir();work=root/'work';work.mkdir();(root/'codex').mkdir()
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
 identity=None;storage=None;host=None;task=None;reader=None;cli=None;active=False
 server_closed=False
 def close_server():
  nonlocal server_closed
  if not server_closed:
   server_closed=True;release.set();server.shutdown();thread.join();server.server_close()
 try:
  node=Path(shutil.which('node')).resolve();env=wire.isolated_env(root,node);env.setdefault('PATHEXT','.COM;.EXE;.BAT;.CMD')
  wire.configure(root,work,env,node,package,server.server_port)
  (work/'offline.mjs').write_text('import {Socket}from"node:net";const connect=Socket.prototype.connect;globalThis.fetch=()=>process.exit(89);Socket.prototype.connect=function(...args){const value=Array.isArray(args[0])?args[0][0]:args[0],path=typeof value==="string"?value:value?.path;if(path!==process.env.MEMORY_GUARD_CODEX_PIPE)process.exit(89);return Reflect.apply(connect,this,args)}',encoding='utf8')
  scope=Scope('codex',project_id);ledger=Ledger(root/'guard',scope,create=True)
  ledger.record(Claim('driver','version'),event_id='seed',source='initial',kind='world',value='6')
  sources=SimpleNamespace(scope=scope,bank=scope.project,engine=None,request=None)
  stamp=hashlib.sha256(str(work).encode()).hexdigest();active=True;reviewed=[]
  storage=CodexHostStorage(ledger,sources,bank_id=scope.project,scope_identity=stamp,cwd=work,is_authorized=lambda admission:active,
   review_correction=lambda *args:reviewed.append(1))
  config=dict(repository=str(REPO),package=str(package),work=str(work),home=str(root),prompt=PROMPT,
   preparationOnly=preparation_only,binding=dict(client='codex',project=scope.project,bank=scope.project,cwd=str(work),scopeStamp=stamp))
  path=root/'config.json';path.write_text(json.dumps(config),encoding='utf8')
  identity=wire.verify_cli(CLI,work,env,EXPECTED)
  host=await asyncio.create_subprocess_exec(node,ROOT/'codex_native_cancel_host.mjs',path,cwd=work,env=env,
   stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,limit=8388608,creationflags=subprocess.CREATE_NO_WINDOW)
  trace=[];folds=[];storage_results=[];ready=asyncio.get_running_loop().create_future();done=asyncio.get_running_loop().create_future();reader=None;cli=None
  async def service():
   nonlocal reader
   while raw:=await host.stdout.readline():
    value=json.loads(raw)
    if value['type']=='ready':ready.set_result(value['env']);continue
    if value['type']=='failure':
     if not done.done():done.set_exception(AssertionError(value['message']))
     return
    if value['type']=='done':done.set_result(value['receipt']);continue
    assert value['type']=='operation';op=value['operation'];payload=value['payload'];trace.append(op)
    try:
     if op=='readTranscript':
      reader=CodexTranscriptReader(root/'codex/sessions',work);token=reader.register(payload['sessionId'],payload['path']);result=reader.read(token)
     elif op=='foldTranscript':result=fold_codex_original(payload['rows'],**payload['expected']);folds.append(result)
     else:
      result=await storage.dispatch(op,payload,recheck=lambda:active)
      storage_results.append(dict(operation=op,status=result.get('status'),qualified=result.get('qualified')is True))
      assert storage.check_delivery(op,payload,result,recheck=lambda:active)
      assert (op=='prepare'and result['status']=='prepared')or(op=='qualify'and result['status']=='blocked')
     response=dict(id=value['id'],result=result)
    except Exception as error:response=dict(id=value['id'],failed=True);(root/'parent-error.txt').write_text(repr(error))
    host.stdin.write((json.dumps(response,ensure_ascii=False)+chr(10)).encode());await host.stdin.drain()
   if not done.done():done.set_exception(AssertionError('host EOF before receipt'))
  task=asyncio.create_task(service())
  hook_env=await asyncio.wait_for(ready,10)
  startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=0
  cli=subprocess.Popen([CLI,'exec','--skip-git-repo-check','--json','--dangerously-bypass-hook-trust',PROMPT],cwd=work,env={**env,**hook_env},
   stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,startupinfo=startup,creationflags=subprocess.CREATE_NEW_CONSOLE)
  assert await asyncio.to_thread(entered.wait,15),'model request absent'
  deadline=asyncio.get_running_loop().time()+5
  while True:
   paths=list((root/'codex/sessions').rglob('*.jsonl'))
   try:before=[json.loads(line)for line in paths[0].read_bytes().splitlines()]if len(paths)==1 else[]
   except (OSError,ValueError):before=[]
   native=[row for row in before if row.get('payload',{}).get('item',{}).get('type')=='UserMessage']
   if len(native)==1:break
   if asyncio.get_running_loop().time()>=deadline:raise AssertionError('native consumer not durable before interrupt')
   await asyncio.sleep(.01)
  assert native[0]['payload']['item']['content'][0]['text']==PROMPT
  assert trace==['prepare'];assert not reviewed
  (root/'native-before-interrupt.json').write_text(json.dumps(before,ensure_ascii=False,indent=2),encoding='utf8')
  # Attach only to the newly created owned PID console, kept hidden above.
  # Attachment failure sends no event. No shared interactive console is used.
  assert cli.poll()is None
  helper='import ctypes,sys,time,os;k=ctypes.WinDLL("kernel32",use_last_error=True);k.FreeConsole();pid=int(sys.argv[1]);a=k.AttachConsole(pid);k.SetConsoleCtrlHandler(None,True);p=(ctypes.c_ulong*8)();n=k.GetConsoleProcessList(p,8)if a else 0;owned=n==2 and set(p[:n])=={pid,os.getpid()};r=k.GenerateConsoleCtrlEvent(0,0)if a and owned else 0;print(a,r);time.sleep(.3);k.FreeConsole()'
  signal=await asyncio.to_thread(subprocess.run,[sys.executable,'-I','-B','-c',helper,str(cli.pid)],env=env,cwd=work,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,creationflags=subprocess.CREATE_NO_WINDOW,timeout=5)
  (root/'signal.log').write_bytes(signal.stdout);assert signal.returncode==0 and signal.stdout.strip()==b'1 1'
  output,error=await asyncio.to_thread(cli.communicate,timeout=8)
  (root/'cli-stdout.jsonl').write_bytes(output);(root/'cli-stderr.log').write_bytes(error);assert cli.returncode==1
  after=[json.loads(line)for line in paths[0].read_bytes().splitlines()]
  aborted=[row for row in after if row.get('payload',{}).get('type')=='turn_aborted'];assert len(aborted)==1
  assert aborted[0]['payload']['reason']=='interrupted'
  assert native[0]['payload']['turn_id']==aborted[0]['payload']['turn_id']
  assert native[0]['ordinal']<aborted[0]['ordinal']
  orders=interruption_binding(after,prompt=PROMPT)
  if not preparation_only:active=False
  host.stdin.write(b'{"type":"finish"}\n');await host.stdin.drain();receipt=await asyncio.wait_for(done,10)
  await asyncio.wait_for(host.wait(),10);await task
  host_error=(await host.stderr.read()).decode('utf8',errors='replace');assert host.returncode==0,host_error
  assert trace==(['prepare'] if preparation_only else ['prepare','readTranscript','foldTranscript','qualify'])and not reviewed
  assert folds==[] if preparation_only else len(folds)==1 and folds[0]['state']=='consumed' and folds[0]['terminal_kind']=='turn_aborted'
  result=dict(status='passed',actualCLI=True,actualOfficialNodeHooks=True,actualPrivateIPC=True,actualLocalStores=True,
   nativeInterrupted=True,native_interruption=orders['native_interruption'],nativeUserOrdinal=orders['user_ordinal'],nativeNoticeOrdinal=orders['notice_ordinal'],nativeAbortOrdinal=orders['abort_ordinal'],preparedBeforeInterrupt=True,
   hostCancelCalled=False,hostCancelCalls=receipt['hostCancelCalls'],operations=trace,cliExitCode=cli.returncode,signalAcknowledged=True,
   beforeReadBlocked=receipt['readBlocked'],qualificationCalls=trace.count('qualify'),qualifiedOriginals=0,engineCalls=0,realModelCalls=0,
   ledger=ledger.resolve(Claim('driver','version')),folds=folds,storageResults=storage_results,host=receipt,cli=wire.identity_receipt(identity,EXPECTED),
   automaticRecoveryEstablished=False,formalDeployment=False,
   limitation=('Preparation-only capture awaits separately authorized new host.' if preparation_only else 'Actual storage permission revoked before recovery. Existing value6 is not delivered. No engine or model used.'),currentStoragePermissionRevoked=not preparation_only,preparationOnly=preparation_only,binding=config['binding'])
  if not preparation_only:validate_receipt(result)
  (root/'receipt.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
  return result
 finally:
  active=False;release.set()
  if cli and cli.poll()is None:
   cli.kill();await asyncio.to_thread(cli.communicate,timeout=5)
  # This task exclusively owns stdout. Join it before collecting process pipes.
  if task is not None and not task.done():task.cancel()
  if task is not None:await asyncio.gather(task,return_exceptions=True)
  if host is not None:
   if host.returncode is None:host.kill()
   await asyncio.wait_for(host.wait(),10)
   await host.stderr.read()
  if reader:reader.close()
  if storage:storage.close()
  close_server()
  if identity is not None:wire.verify_cli_unchanged(CLI,identity)
if __name__=='__main__':
 parser=argparse.ArgumentParser(description=__doc__)
 for name in ['repository','codex-cli','package','output-root']:parser.add_argument('--'+name,required=True,type=Path)
 parser.add_argument('--expected-cli-version',required=True);parser.add_argument('--expected-cli-sha256',required=True)
 args=parser.parse_args()
 result=asyncio.run(run_native_cancel(repository=args.repository,cli=args.codex_cli,package=args.package,output_root=args.output_root,
  expected_cli_version=args.expected_cli_version,expected_cli_sha256=args.expected_cli_sha256))
 print(json.dumps(result,ensure_ascii=False))
