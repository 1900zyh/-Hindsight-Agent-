from pathlib import Path
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
import json,sys,threading,subprocess,shutil,hashlib
import argparse
parser=argparse.ArgumentParser()
parser.add_argument("--repository",required=True,type=Path)
parser.add_argument("--cli",required=True,type=Path)
parser.add_argument("--package",required=True,type=Path)
parser.add_argument("--adapter",required=True,type=Path)
parser.add_argument("--output-root",required=True,type=Path)
parser.add_argument("--run-id",required=True)
parser.add_argument("--expected-cli-version",required=True)
parser.add_argument("--expected-cli-sha256",required=True)
args=parser.parse_args()
REPO=args.repository.resolve(strict=True)
sys.path.insert(0,str(REPO))
CLI=args.cli.resolve(strict=True)
from tests_guard import codex_wire as wire
import importlib.util
_spec=importlib.util.spec_from_file_location('codex_child_linkage',Path(__file__).with_name('codex_child_linkage.py'))
_linkage=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(_linkage)
EXPECTED=wire.CLIIdentity(args.expected_cli_version,args.expected_cli_sha256)
root=args.output_root.resolve(strict=True)/('native-child-run'+args.run_id)
root.mkdir();work=root/'work';work.mkdir();(root/'codex').mkdir()
requests=[];parent=None;lock=threading.Lock()
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_POST(self):
  global parent
  size=int(self.headers.get('Content-Length',0))
  if self.path!='/v1/responses' or not 0<size<4194304 or self.headers.get('Authorization') or self.headers.get('Cookie'):self.send_error(400);return
  body=json.loads(self.rfile.read(size));tid=self.headers.get('thread-id')
  with lock:
   if parent is None:parent=tid
   n=len(requests);requests.append(dict(headers=list(self.headers.raw_items()),body=body))
  if n>=10:self.send_error(429);return
  spawn=next((t for t in body.get('tools',[])if t.get('name')=='multi_agent_v1'),None)
  outputs=[x for x in body.get('input',[])if x.get('type')=='function_call_output']
  spawned=None
  for value in outputs:
   try:spawned=json.loads(value['output']).get('agent_id')or spawned
   except (ValueError,AttributeError):pass
  if n==0 and spawn:item=dict(type='function_call',id='fc_spawn',call_id='call_spawn',name='spawn_agent',namespace='multi_agent_v1',arguments=json.dumps(dict(message='Return child-complete. Do not use tools.')))
  elif tid==parent and spawned and not any(x.get('call_id')=='call_wait'for x in outputs):item=dict(type='function_call',id='fc_wait',call_id='call_wait',name='wait_agent',namespace='multi_agent_v1',arguments=json.dumps(dict(targets=[spawned],timeout_ms=10000)))
  else:item=dict(type='message',status='completed',role='assistant',id='msg_'+str(n),content=[dict(type='output_text',text='child-complete'if tid!=parent else'parent-complete',annotations=[])])
  response=dict(id='resp_'+str(n),status='completed',output=[item])
  events=[dict(type='response.created',response=dict(response,status='in_progress',output=[])),dict(type='response.output_item.added',output_index=0,item=dict(item,status='in_progress')),dict(type='response.output_item.done',output_index=0,item=item),dict(type='response.completed',response=response)]
  data=''.join('event: '+e['type']+chr(10)+'data: '+json.dumps(e)+chr(10)*2 for e in events).encode()
  self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
node=Path(shutil.which('node')).resolve();env=wire.isolated_env(root,node)
try:
 wire.configure(root,work,env,node,args.package.resolve(strict=True),server.server_port)
 path=root/'codex/config.toml';path.write_text(path.read_text().replace('hooks = true','hooks = true'+chr(10)+'multi_agent = true'))
 adapter=(REPO/'memory_guard/bridge/adapters.mjs').as_uri();wrapped=work/'instrumented-adapter.mjs'
 implementation=args.adapter.resolve(strict=True)
 implementation_hash=hashlib.sha256(implementation.read_bytes()).hexdigest()
 wrapped.write_text('import {appendFileSync} from "node:fs";import {codex as actual} from '+json.dumps(implementation.as_uri())+';export async function codex(event,input){appendFileSync("hook-events.jsonl",JSON.stringify({event,input})+String.fromCharCode(10));return actual(event,input,async(...args)=>{appendFileSync("read-calls.jsonl",JSON.stringify({event,input,args})+String.fromCharCode(10));return {context:"synthetic-guard-parent-evidence"}})}',encoding='utf8')
 for name in ['codex-hook.js','codex-sessionstart-hook.js']:
    path=work/'staged/dist'/name;raw=path.read_text(encoding='utf8');assert raw.count(adapter)==1;path.write_text(raw.replace(adapter,wrapped.as_uri()),encoding='utf8')
 hooks={event:[{'hooks':[{'type':'command','command':'node --import ./offline.mjs ./staged/dist/'+name}]}]for event,name in [('SessionStart','codex-sessionstart-hook.js'),('UserPromptSubmit','codex-hook.js')]}
 (root/'codex/hooks.json').write_text(json.dumps({'hooks':hooks}))
 identity=wire.verify_cli(CLI,work,env,EXPECTED)
 result=subprocess.run([str(CLI),'exec','--skip-git-repo-check','--json','--dangerously-bypass-hook-trust','Use spawn_agent once to request a child reply. Finish after the tool returns.'],cwd=work,env=env,capture_output=True,timeout=70,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
 (root/'stdout.jsonl').write_bytes(result.stdout);(root/'stderr.log').write_bytes(result.stderr);wire.verify_cli_unchanged(CLI,identity)
 def records(name):
  p=work/name
  return [json.loads(line)for line in p.read_text(encoding='utf8').splitlines()]if p.exists()else[]
 rows=records('hook-events.jsonl');reads=records('read-calls.jsonl')
 assert hashlib.sha256(implementation.read_bytes()).hexdigest()==implementation_hash
 child_requests=[r for r in requests if dict((k.lower(),v)for k,v in r['headers']).get('thread-id')!=parent]
 children=[row['input'] for row in rows if 'agent_id' in row['input']]
 assert result.returncode==0 and len(requests)==4 and len(child_requests)==1 and len(children)==1
 child_id=children[0]['agent_id']
 assert children[0]['session_id']==parent
 assert dict((k.lower(),v)for k,v in child_requests[0]['headers'])['thread-id']==child_id
 assert children[0]['agent_type']=='default' and children[0]['hook_event_name']=='UserPromptSubmit'
 assert len([row for row in rows if 'agent_id'not in row['input']])==2
 receipt=dict(exit_code=result.returncode,request_count=len(requests),tool_names=[t.get('name',t.get('function',{}).get('name'))for t in requests[0]['body'].get('tools',[])]if requests else[],hook_events=rows,read_calls=reads,real_model_calls=0,actual_cli=True,actual_child_established=bool(child_requests),cli=wire.identity_receipt(identity,EXPECTED),implementation_sha256=implementation_hash,
  child_read_calls=sum('agent_id'in r['input']for r in reads),parent_read_calls=sum('agent_id'not in r['input']for r in reads),
  child_model_marker_count=sum(json.dumps(r['body']['input']).count('synthetic-guard-parent-evidence')for r in child_requests))
 receipt['native_linkage']=_linkage.build_linkage(rows,reads,requests)
 _linkage.verify_linkage(receipt['native_linkage'],expected_child_reads=1 if args.run_id=='baseline' else 0)
 (root/'requests.json').write_text(json.dumps(requests,ensure_ascii=False),encoding='utf8');(root/'receipt.json').write_text(json.dumps(receipt,ensure_ascii=False,indent=2),encoding='utf8')
 print(json.dumps({k:v for k,v in receipt.items()if k not in('hook_events','read_calls')},ensure_ascii=False))
 print(json.dumps({'hooks':[{k:v for k,v in r['input'].items()if k in('hook_event_name','session_id','agent_id','agent_type','source')}for r in rows],'read_count':len(reads)},ensure_ascii=False))
finally:server.shutdown();thread.join();server.server_close()

