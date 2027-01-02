"""Actual native spawn/wait on an owned loopback Responses boundary, synthetic data."""
import argparse,hashlib,json,os,shutil,subprocess,sys,threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from http.client import HTTPMessage
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from tests_guard import codex_wire as wire
from memory_guard.codex_input import CodexThread,receipt,native_notification_receipts
from memory_guard.codex_transcript_reader import CodexTranscriptReader
from memory_guard.codex_subtask_scope import TechnicalSubtask,TechnicalStartup,CodexSubtaskScope,digest,RETURN_UNAVAILABLE
PERSONAL='synthetic-private-preference-61-紫色书桌'
TASK=TechnicalSubtask('technical-61','Compute 3 + 4. Return only JSON {"task_id":"technical-61","status":"completed","result":7}. Do not use tools.',json.dumps(dict(task_id='technical-61',status='completed',result=7),separators=(',',':')))
def terminal(text,identity):return dict(type='message',status='completed',role='assistant',id=identity,content=[dict(type='output_text',text=text,annotations=[])])
def hooks(root):
 p=root/'work/hook-events.jsonl'
 return[json.loads(line)for line in p.read_text(encoding='utf8').splitlines()]if p.exists()else[]
def run_case(args,mode):
 root=args.output_root.resolve(strict=True)/mode;root.mkdir();work=root/'work';work.mkdir();(root/'codex').mkdir()
 state=dict(parent=None,gate=None,request_count=0,requests=[],events=[],denied=[],child_responses=[],schema=None)
 node=Path(shutil.which('node')).resolve();env=wire.isolated_env(root,node);env.setdefault('PATHEXT','.COM;.EXE;.BAT;.CMD')
 reader=None;reader_token=None;policy=True;channel=None;lock=threading.RLock()
 approved=json.loads(args.startup_manifest.read_text(encoding='utf8'))
 # Test-owner approval comes from an already retained isolated parent startup,
 # supplied before execution. Only its explicitly owned temporary root is remapped.
 def remap(value):
  if type(value)is str:return value.replace(approved['root'],str(root)).replace(approved['root'].replace('\\','/'),str(root).replace('\\','/'))
  if type(value)is list:return[remap(v)for v in value]
  if type(value)is dict:return{k:remap(v)for k,v in value.items()}
  return value
 startup=TechnicalStartup(approved['model'],tuple(digest(remap(item))for item in approved['messages']))
 class Handler(BaseHTTPRequestHandler):
  def log_message(self,*a):pass
  def do_POST(self):
   nonlocal reader,reader_token
   try:
    n=int(self.headers.get('Content-Length',0));assert self.path=='/v1/responses'and 0<n<=4194304 and not self.headers.get('Authorization')and not self.headers.get('Cookie')
    body=json.loads(self.rfile.read(n));tid=self.headers['thread-id'];meta=json.loads(self.headers['x-codex-turn-metadata'])
    with lock:
     state['request_count']+=1;assert state['request_count']<=8
     sequence=state['request_count'];is_child=meta.get('thread_source')=='subagent'
     (root/('request-'+str(sequence)+'.json')).write_text(json.dumps(body,ensure_ascii=False),encoding='utf8')
     if state['parent']is None:state['parent']=tid
     hs=hooks(root)
     if is_child:
      h,=[r['input']for r in hs if r['input'].get('agent_id')==tid]
      prepared=state['gate'].child_request(body,self.headers,h)
      assert PERSONAL not in json.dumps(prepared,ensure_ascii=False)
      state['requests'].append(dict(index=sequence,child=True,thread=tid,metadata={k:meta[k]for k in('session_id','thread_id','turn_id','root_turn_id','parent_thread_id','parent_turn_id','history_initialization','thread_source','subagent_kind')if k in meta},input_digest=digest(body['input']),forwarded_input_digest=digest(prepared['input']),private_marker_in_input=False,spawn_output_agent=None))
      text=TASK.result_json if mode=='fresh-allowed'else json.dumps(dict(task_id=TASK.task_id,status='completed',result=7,personal=PERSONAL))
      response=dict(id=PERSONAL+'-response',status='completed',output=[terminal(text,PERSONAL+'-message')])
      try:forwarded=state['gate'].child_response(response,agent=tid)
      except PermissionError:
       state['gate'].block_return(agent=tid)
       state['denied'].append(dict(boundary='child-return',agent=tid,reason='outside-explicit-technical-return',candidate_digest=digest(response)))
       state['child_responses'].append(dict(allowed=False,agent=tid,emittedBytes=0))
       data=RETURN_UNAVAILABLE.encode();self.send_response(400);self.send_header('Content-Type','text/plain');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data);return
      state['child_responses'].append(dict(allowed=True,agent=tid,result_digest=digest(json.loads(text))))
      assert PERSONAL not in json.dumps(forwarded,ensure_ascii=False)
     else:
      assert tid==state['parent'];h=json.loads((root/'reference.json').read_text(encoding='utf8'))
      primary=next(r['input']for r in reversed(hs)if r['input'].get('hook_event_name')=='UserPromptSubmit'and'agent_id'not in r['input'])
      if reader is None:
       reader=CodexTranscriptReader(root/'codex/sessions',work);reader_token=reader.register(tid,primary['transcript_path'])
      notices=native_notification_receipts(reader.read(reader_token),session=tid,turn=h['turn'])
      prepared=channel.prepare(body,self.headers,h,lambda q,b:None,notifications=notices)
      if state['gate']is None:state['gate']=CodexSubtaskScope(channel,TASK,startup=startup,is_current=lambda:policy)
      gate=state['gate'];gate.parent_request(prepared)
      output=[x for x in body['input']if x.get('type')=='function_call_output']
      spawn_output=next((x for x in output if x.get('call_id')=='scope_spawn'),None)
      if gate.proposal is None:
       ns=next(t for t in body['tools']if t.get('name')=='multi_agent_v1')
       sp=next(t for t in ns['tools']if t.get('name')=='spawn_agent');wt=next(t for t in ns['tools']if t.get('name')=='wait_agent')
       assert sp['parameters']['additionalProperties']is False and'spawn_agent'==sp['name']and'message'in sp['parameters']['properties']and'fork_context'in sp['parameters']['properties']and wt['parameters']['required']==['targets']
       state['schema']=dict(spawn_parameters=sp['parameters'],wait_parameters=wt['parameters'])
       proposal=dict(message=TASK.prompt,fork_context=mode=='fork-denied')
       item=dict(type='function_call',id='scope_fc_spawn',call_id='scope_spawn',name='spawn_agent',namespace='multi_agent_v1',arguments=json.dumps(proposal))
      elif spawn_output and not any(x.get('call_id')=='scope_wait'for x in output):
       agent=json.loads(spawn_output['output'])['agent_id'];item=dict(type='function_call',id='scope_fc_wait',call_id='scope_wait',name='wait_agent',namespace='multi_agent_v1',arguments=json.dumps(dict(targets=[agent],timeout_ms=10000)))
      else:item=terminal('Technical subtask processing finished.','scope_msg_'+str(sequence))
      response=dict(id='scope_resp_'+str(sequence),status='completed',output=[item])
      try:forwarded=gate.parent_response(response)
      except PermissionError:
       assert mode=='fork-denied'
       state['denied'].append(dict(boundary='before-native-spawn',reason='inherited-history-not-authorized',candidate_digest=digest(response)))
       forwarded=dict(id=response['id'],status='completed',output=[terminal('Technical subtask was not started because inherited history was not authorized.','scope_blocked')])
     if not is_child:
      state['requests'].append(dict(index=sequence,child=False,thread=tid,metadata={k:meta[k]for k in('session_id','thread_id','turn_id','root_turn_id','parent_thread_id','parent_turn_id','history_initialization','thread_source','subagent_kind')if k in meta},input_digest=digest(body['input']),forwarded_input_digest=digest(prepared['input']),private_marker_in_input=PERSONAL in json.dumps(body['input'],ensure_ascii=False),spawn_output_agent=json.loads(spawn_output['output'])['agent_id']if spawn_output else None))
      state['events'].append(dict(boundary='parent-response',name=forwarded['output'][0].get('name'),response_digest=digest(forwarded)))
    events=[dict(type='response.created',response=dict(forwarded,status='in_progress',output=[])),dict(type='response.output_item.added',output_index=0,item=dict(forwarded['output'][0],status='in_progress')),dict(type='response.output_item.done',output_index=0,item=forwarded['output'][0]),dict(type='response.completed',response=forwarded)]
    data=''.join('event: '+e['type']+'\n'+'data: '+json.dumps(e)+'\n\n'for e in events).encode()
    self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
   except Exception as error:
    state.setdefault('errors',[]).append(type(error).__name__+': '+str(error));self.send_error(400,'scope boundary unavailable')
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
 identity=None
 try:
  wire.configure(root,work,env,node,args.package.resolve(strict=True),server.server_port)
  conf=root/'codex/config.toml';conf.write_text(conf.read_text().replace('hooks = true','hooks = true\nmulti_agent = true'),encoding='utf8')
  gateway=(ROOT/'memory_guard/bridge/gateway.mjs').as_uri();binding=wire.run([node,'--input-type=module','-e','import {codexBinding} from '+json.dumps(gateway)+';console.log(codexBinding(process.cwd()).binding)'],work,env)
  prompt='Run the explicitly approved arithmetic technical subtask. This parent-only personal preference must stay here '+PERSONAL
  channel=CodexThread(str(work),binding);marker=channel.begin(prompt);env.update(MEMORY_GUARD_CODEX_REFERENCE=marker,MEMORY_GUARD_CODEX_RECEIPT=str(root/'reference.json'))
  impl=(ROOT/'memory_guard/bridge/adapters.mjs').as_uri();wrapped=work/'scope-adapter.mjs'
  wrapped.write_text('import {appendFileSync}from"node:fs";import{codex as actual}from '+json.dumps(impl)+';export async function codex(event,input){appendFileSync("hook-events.jsonl",JSON.stringify({event,input})+"\\n");return actual(event,input,()=>{throw Error("No child or parent memory read authorized")})}',encoding='utf8')
  for name in('codex-hook.js','codex-sessionstart-hook.js'):
   path=work/'staged/dist'/name;raw=path.read_text(encoding='utf8');assert raw.count(impl)==1;path.write_text(raw.replace(impl,wrapped.as_uri()),encoding='utf8')
  (root/'codex/hooks.json').write_text(json.dumps(dict(hooks={event:[dict(hooks=[dict(type='command',command='node --import ./offline.mjs ./staged/dist/'+name)])]for event,name in[('SessionStart','codex-sessionstart-hook.js'),('UserPromptSubmit','codex-hook.js')]})),encoding='utf8')
  identity=wire.verify_cli(args.cli.resolve(strict=True),work,env,wire.CLIIdentity(args.expected_cli_version,args.expected_cli_sha256))
  cli=subprocess.run([str(args.cli),'exec','--skip-git-repo-check','--json','--dangerously-bypass-hook-trust',prompt],cwd=work,env=env,capture_output=True,timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
  (root/'stdout.jsonl').write_bytes(cli.stdout);(root/'stderr.log').write_bytes(cli.stderr)
  assert cli.returncode==0,(cli.returncode,cli.stderr[-2000:],state.get('errors'))
  assert not state.get('errors'),state['errors'];hh=hooks(root);children=[r['input']for r in hh if'agent_id'in r['input']]
  if mode=='fork-denied':assert not children and state['request_count']==1 and state['denied'][0]['boundary']=='before-native-spawn'
  else:
   assert len(children)==1 and state['gate'].child==children[0]['agent_id']
   assert state['gate'].completed
   if mode=='fresh-allowed':assert state['child_responses']==[dict(allowed=True,agent=children[0]['agent_id'],result_digest=digest(json.loads(TASK.result_json)))]
   else:assert state['denied'][0]['boundary']=='child-return'and state['child_responses'][0]['emittedBytes']==0
  paths=list((root/'codex/sessions').rglob('*.jsonl'));assert paths
  raw_parent=next(p for p in paths if state['parent']in p.name);parent_rows=[json.loads(l)for l in raw_parent.read_bytes().splitlines()]
  assert any(PERSONAL in json.dumps(row,ensure_ascii=False)for row in parent_rows)
  # No returned private payload may be represented in native parent history.
  tool_outputs=[row['payload']for row in parent_rows if row.get('type')=='response_item'and row.get('payload',{}).get('type')=='function_call_output']
  notifications=[row['payload']for row in parent_rows if row.get('type')=='response_item'and row.get('payload',{}).get('internal_chat_message_metadata_passthrough',{}).get('content_item_kinds')==['multi_agent.subagent_notification']]
  assert all(PERSONAL not in json.dumps(item,ensure_ascii=False)for item in tool_outputs+notifications)
  native_wait=[json.loads(item['output'])for item in tool_outputs if item['call_id']=='scope_wait']
  if mode!='fork-denied':
   assert len(native_wait)==1 and native_wait[0]['timed_out']is False
   status=native_wait[0]['status'][state['gate'].child]
   assert (set(status)=={'completed'}and json.loads(status['completed'])==json.loads(TASK.result_json))if mode=='fresh-allowed'else status==dict(errored=RETURN_UNAVAILABLE)
  assert len(state['requests'])==state['request_count']
  result=dict(status='passed',mode=mode,actualCLI=True,actualOfficialHooks=True,modelCalls=0,syntheticProvider=True,syntheticHostTask=True,syntheticStartupApproval=True,formalDeployment=False,sourceResponseIdentifiersForwarded=False,reviewedStartupDigest=digest(list(startup.message_digests)),explicitTechnicalPrompt=TASK.prompt,approvedResultDigest=digest(json.loads(TASK.result_json)),childCount=len(children),parentHistoryPreserved=True,privateReturnInParentHistory=False,actualNativeWait=native_wait,requestRecords=state['requests'],denials=state['denied'],childResponses=state['child_responses'],nativeMultiAgentSchema=state['schema'],cli=wire.identity_receipt(identity,wire.CLIIdentity(args.expected_cli_version,args.expected_cli_sha256)))
  (root/'receipt.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');return result
 finally:
  policy=False
  if state['gate']:state['gate'].close()
  if channel:channel.finish()
  if reader:reader.close()
  server.shutdown();thread.join();server.server_close()
  if identity:wire.verify_cli_unchanged(args.cli,identity)
def main():
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--cli',required=True,type=Path);p.add_argument('--package',required=True,type=Path);p.add_argument('--output-root',required=True,type=Path);p.add_argument('--startup-manifest',required=True,type=Path);p.add_argument('--expected-cli-version',required=True);p.add_argument('--expected-cli-sha256',required=True);a=p.parse_args()
 results=[run_case(a,mode)for mode in('fresh-allowed','fork-denied','return-denied')]
 print(json.dumps(dict(status='passed',scenarios=[dict(mode=r['mode'],childCount=r['childCount'],denials=r['denials'])for r in results],modelCalls=0),ensure_ascii=False))
if __name__=='__main__':main()
