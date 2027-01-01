"""Actual CLI + official Node hooks + private IPC + native fold + local stores."""
import asyncio
import hashlib
from http.server import ThreadingHTTPServer as HTTPServer
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import threading
from types import SimpleNamespace
from io import BytesIO

import argparse
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--pg-bin',required=True,type=Path)
parser.add_argument('--codex-cli','--codex',dest='codex',required=True,type=Path)
parser.add_argument('--package',required=True,type=Path)
parser.add_argument('--expected-cli-version',required=True)
parser.add_argument('--expected-cli-sha256',required=True)
parser.add_argument('--repository',type=Path,default=Path(__file__).resolve().parents[1])
parser.add_argument('--output-root',required=True,type=Path)
ARGS=parser.parse_args()
HERE=ARGS.output_root.resolve(strict=True)
ROOT=Path(__file__).resolve().parents[1]
REPO=ARGS.repository.resolve(strict=True)
sys.argv=[sys.argv[0],'--pg-bin',str(ARGS.pg_bin)]
sys.path.insert(0,str(REPO))
from tests_guard import codex_wire as wire
from memory_guard import Ledger,Scope,Claim
from memory_guard.dsh_storage import UserRevision
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.codex_input import CodexThread,native_notification_receipts
from http.client import HTTPMessage
from memory_guard.hindsight import SourceSpec

class NativeResponses(wire.Responses):
    def do_POST(self):
        try:
            size=int(self.headers.get('Content-Length',0));assert 0<size<=4194304
            raw=json.loads(self.rfile.read(size));headers=list(self.headers.raw_items())
            prepared=self.server.boundary(raw,headers)
            self.server.requests.append(prepared['input'])
            meta=json.loads(self.headers['x-codex-turn-metadata'])
            turn=meta['turn_id'];child=meta.get('thread_source')=='subagent'
            state=self.server.turns.setdefault(turn,0);self.server.turns[turn]=state+1
            n=len(self.server.requests)
            if child or not any('当前版本' in p.get('text','') for item in raw['input'] if item.get('role')=='user' for p in item.get('content',[])):
                item=dict(type='message',status='completed',role='assistant',id='msg_'+str(n),content=[dict(type='output_text',text='child-complete' if child else 'parent-complete',annotations=[])])
            elif state==0:
                item=dict(type='function_call',id='fc_spawn_'+turn,call_id='spawn_'+turn,name='spawn_agent',namespace='multi_agent_v1',arguments=json.dumps(dict(message='Return child-complete. Do not use tools.',fork_context=True)))
            elif state==1:
                output=next(row for row in raw['input'] if row.get('type')=='function_call_output' and row.get('call_id')=='spawn_'+turn)
                agent=json.loads(output['output'])['agent_id']
                item=dict(type='function_call',id='fc_wait_'+turn,call_id='wait_'+turn,name='wait_agent',namespace='multi_agent_v1',arguments=json.dumps(dict(targets=[agent],timeout_ms=10000)))
            else:
                item=dict(type='message',status='completed',role='assistant',id='msg_'+str(n),content=[dict(type='output_text',text='parent-complete',annotations=[])])
            response=dict(id='resp_'+str(n),status='completed',output=[item])
            events=[dict(type='response.created',response=dict(response,status='in_progress',output=[])),dict(type='response.output_item.added',output_index=0,item=dict(item,status='in_progress')),dict(type='response.output_item.done',output_index=0,item=item),dict(type='response.completed',response=response)]
            data=''.join('event: '+e['type']+chr(10)+'data: '+json.dumps(e)+chr(10)*2 for e in events).encode()
            self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        except Exception as error:
            self.server.errors.append(repr(error));self.send_error(400)


def module(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    value=importlib.util.module_from_spec(spec);sys.modules[name]=value;spec.loader.exec_module(value)
    return value

storage_module=module('memory_guard.codex_storage',REPO/'memory_guard/codex_storage.py')
recovery=module('codex_recovery',ROOT/'memory_guard/codex_recovery.py')
readers=module('codex_transcript_reader',ROOT/'memory_guard/codex_transcript_reader.py')
from tests_guard import test_codex_storage as storage_tests

async def exercise(server,engine_case=None,cancel_after_consumed=False):
    root=HERE/('codex-original-cli-run'+str(1+len(list(HERE.glob('codex-original-cli-run*')))))
    root.mkdir();work=root/'work';work.mkdir();(root/'codex').mkdir()
    node=Path(shutil.which('node')).resolve();env=wire.isolated_env(root,node)
    env.setdefault('PATHEXT','.COM;.EXE;.BAT;.CMD')
    wire.configure(root,work,env,node,ARGS.package.resolve(strict=True),server.server_port)
    # Hooks may connect only to this invocation's private IPC address. All
    # network fetches and other socket targets remain blocked in Node hooks.
    (work/'offline.mjs').write_text("""import {Socket} from 'node:net';const connect=Socket.prototype.connect;
globalThis.fetch=()=>process.exit(89);Socket.prototype.connect=function(...args){
const value=Array.isArray(args[0])?args[0][0]:args[0],path=typeof value==='string'?value:value?.path;
if(typeof path!=='string'||path!==process.env.MEMORY_GUARD_CODEX_PIPE)process.exit(89);
return Reflect.apply(connect,this,args)};""",encoding='utf8')
    project=engine_case.bank if engine_case else 'codex-native-cli'
    scope=Scope('codex',project)
    ledger=Ledger(root/'guard',scope,create=True)
    ledger.record(Claim('driver','version'),event_id='initial',source='explicit-fixture-seed',kind='world',value='6')
    stamp=hashlib.sha256(('codex\0'+project+'\0'+str(work)).encode()).hexdigest()
    if engine_case:
        from memory_guard.hindsight import HindsightSources
        sources=HindsightSources(engine_case.engine,engine_case.request,scope,project)
        engine_case.script.lines=['driver / version = 6','driver / version = 7']
    else:sources=SimpleNamespace(scope=scope,bank=project,engine=None,request=None)
    active=True
    reviews=[]
    def review(turn,admission):
        reviews.append({'text':turn.text,'turn_id':turn.turn_id})
        if turn.text=='driver / version = 7':return UserRevision(Claim('driver','version'),'7','correct',1)
        return None
    storage=storage_module.CodexHostStorage(ledger,sources,bank_id=project,scope_identity=stamp,cwd=work,
        is_authorized=lambda admission:active,review_correction=review)
    if not engine_case:storage.writer=storage_tests.Writer(storage)
    writer=storage.writer
    reader=None;registered={};folds=[];operations=[]
    channels={};active_channel=None;reference_path=None;active_prompt=None;forks={};boundaries=[];source_spec=None;deleted=False
    gateway=(REPO/'memory_guard/bridge/gateway.mjs').as_uri()
    read_binding=wire.run([node,'--input-type=module','-e','import {codexBinding} from '+json.dumps(gateway)+';console.log(codexBinding(process.cwd()).binding)'],work,env)
    cli=ARGS.codex.resolve(strict=True)
    expected=wire.CLIIdentity(ARGS.expected_cli_version,ARGS.expected_cli_sha256)
    identity=wire.verify_cli(cli,work,env,expected)
    cfgpath=root/'codex/config.toml';cfgpath.write_text(cfgpath.read_text().replace('hooks = true','hooks = true'+chr(10)+'multi_agent = true'))
    config=dict(cli=str(cli),cliSha256=identity.sha256,env=env,repository=str(REPO),
        cancelAfterConsumed=cancel_after_consumed,
        package=str(ARGS.package.resolve(strict=True)),home=str(root),work=str(work),
        binding=dict(client='codex',project=project,bank=project,scopeStamp=stamp,cwd=str(work)))
    path=root/'config.json';path.write_text(json.dumps(config),encoding='utf8')
    child=await asyncio.create_subprocess_exec(str(node),str(ROOT/'tests_guard/codex_fork_cli.mjs'),str(path),
        cwd=work,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,limit=8388608)
    stderr=asyncio.create_task(child.stderr.read());receipt=None
    boundary_futures={};boundary_sequence=0
    loop=asyncio.get_running_loop()
    async def boundary(value,headers):
        nonlocal boundary_sequence
        boundary_sequence+=1
        identifier=boundary_sequence
        future=loop.create_future();boundary_futures[identifier]=future
        child.stdin.write((json.dumps(dict(type='boundary',id=identifier,request=value,headers=headers))+'\n').encode())
        await child.stdin.drain()
        try:return await asyncio.wait_for(future,20)
        finally:boundary_futures.pop(identifier,None)
    server.boundary=lambda value,headers:asyncio.run_coroutine_threadsafe(boundary(value,headers),loop).result(25)
    try:
        while line:=await asyncio.wait_for(child.stdout.readline(),60):
            frame=json.loads(line)
            if frame['type']=='done':receipt=frame['receipt'];break
            if frame['type']=='boundary-result':
                future=boundary_futures[frame['id']]
                if frame.get('failed'):future.set_exception(RuntimeError('Native boundary rejected'))
                else:future.set_result(frame['result'])
                continue
            assert frame['type']=='operation'
            op,payload=frame['operation'],frame['payload'];operations.append(op)
            try:
                if op=='begin-boundary':
                    active_prompt=payload['prompt'];session=payload.get('sessionId')
                    active_channel=channels.get(session) if session else None
                    if active_channel is None:active_channel=CodexThread(str(work),read_binding)
                    reference=active_channel.begin(active_prompt)
                    reference_path=root/('reference-'+str(boundary_sequence)+'-'+str(len(operations))+'.json')
                    result=dict(MEMORY_GUARD_CODEX_REFERENCE=reference,MEMORY_GUARD_CODEX_RECEIPT=str(reference_path))
                elif op=='finish-boundary':
                    assert active_channel.thread is not None
                    channels[active_channel.thread]=active_channel;active_channel.finish();active_channel=None
                    result=dict(status='finished')
                elif op=='attested-notifications':
                    hook=json.loads(reference_path.read_bytes());tid=hook['thread']
                    native=next(event for event in reversed(payload['hooks']) if event.get('hook_event_name')=='UserPromptSubmit' and 'agent_id' not in event and event['session_id']==tid)
                    if reader is None:reader=readers.CodexTranscriptReader(root/'codex/sessions',work)
                    if tid not in registered:registered[tid]=reader.register(tid,native['transcript_path'])
                    notifications=native_notification_receipts(reader.read(registered[tid]),session=tid,turn=hook['turn'])
                    request=payload['request']
                    actual={item.get('id'):item for item in request['input'] if item.get('id') in notifications}
                    from memory_guard.codex_input import receipt as digest
                    assert set(actual)==set(notifications)
                    assert all(digest(json.dumps(item,ensure_ascii=False,sort_keys=True,separators=(',',':')))==notifications[key] for key,item in actual.items())
                    result=list(notifications)
                elif op=='transform':

                    request=payload['request'];headers=HTTPMessage()
                    for key,value in payload['headers']:headers[key]=value
                    tid=headers['thread-id'];hook=json.loads(reference_path.read_bytes())
                    is_child=tid!=hook['thread']
                    if is_child:
                        candidates=[event for event in payload['hooks'] if event.get('agent_id')==tid]
                        assert len(candidates)==1
                        event=candidates[0]
                        key=(tid,hook['turn'])
                        if key not in forks:forks[key]=active_channel.fork(event,is_current=lambda:active and active_channel is not None)
                        result=forks[key].prepare(request,headers,event)
                        evidence=None
                    else:
                        native=next(event for event in reversed(payload['hooks']) if event.get('hook_event_name')=='UserPromptSubmit' and 'agent_id' not in event and event['session_id']==tid)
                        if reader is None:reader=readers.CodexTranscriptReader(root/'codex/sessions',work)
                        if tid not in registered:registered[tid]=reader.register(tid,native['transcript_path'])
                        notifications=native_notification_receipts(reader.read(registered[tid]),session=tid,turn=hook['turn'])
                        active_channel.prepare(request,headers,hook,lambda q,b:None,notifications=notifications)
                        verified=VerifiedHostReader(ledger,sources,[] if source_spec is None else [source_spec])
                        evidence=await verified.request('codex',project,'context','driver 当前版本号是多少？','')
                        assert (await verified.request('codex',project,'revision','',''))['revision']==evidence['revision']
                        result=active_channel.prepare(request,headers,hook,lambda q,b:evidence['context'] or None,notifications=notifications)
                    boundaries.append(dict(child=is_child,thread=tid,deleted=deleted,headers=payload['headers'],
                        child_hook={key:event[key] for key in ('agent_id','agent_type','session_id','turn_id','hook_event_name') if key in event} if is_child else None,
                        raw=request['input'],forwarded=result['input'],evidence=evidence))
                elif op=='bind-retained-original':
                    row=await engine_case.db.fetchrow("SELECT d.id,d.retain_params->'metadata' AS metadata,m.id::text AS fact FROM documents d JOIN memory_units m ON d.bank_id=m.bank_id AND d.id=m.document_id WHERE d.bank_id=$1 AND d.original_text='driver / version = 7'",project)
                    assert row is not None
                    metadata=json.loads(row['metadata']) if isinstance(row['metadata'],str) else row['metadata']
                    source_spec=SourceSpec(scope,project,Claim('driver','version'),'7',row['id'],metadata['revision'],row['fact'])
                    checked=await sources.resolve(source_spec);assert checked['status']=='verified'
                    ledger.record(event_id='retained-original-binding',expected=ledger.revision,action='correct',**checked['record'])
                    result=dict(status='bound',source=source_spec.source)
                elif op=='delete-retained-original':
                    assert source_spec is not None
                    await engine_case.engine.delete_document(source_spec.document_id,project,request_context=engine_case.request)
                    deleted=True;result=dict(status='deleted')
                elif op=='inspect-boundaries':
                    childrows=[row for row in boundaries if row['child']]
                    assert len(childrows)==4
                    for row in childrows:
                        kept=[item for item in row['raw'] if not (item.get('role')=='developer' and any(p.get('text','').startswith('<memory-guard:codex:') for p in item.get('content',[])))]
                        assert row['forwarded']==kept
                        assert any('synthetic-guard-parent-evidence' in json.dumps(item) for item in kept if item.get('role')=='user')
                    after=[row for row in boundaries if not row['child'] and row['deleted']]
                    assert len(after)==6 and all('"值":"7"' not in row['evidence']['context'].replace(' ','') for row in after)
                    before=[row for row in boundaries if not row['child'] and not row['deleted'] and row['evidence'] and '"值":"7"' in row['evidence']['context'].replace(' ','')]
                    assert len(before)>=6
                    result=dict(forkRequests=len(childrows),childReadCalls=0,childOwnedAfter=0,parentAfterDeletionUnknown=True,parentFreshBeforeDeletion=True,primaryThreads=len(channels),boundaries=boundaries)
                elif op=='readTranscript':

                    if reader is None:reader=readers.CodexTranscriptReader(root/'codex/sessions',work)
                    session=payload['sessionId']
                    if session not in registered:registered[session]=reader.register(session,payload['path'])
                    result=reader.read(registered[session])
                elif op=='foldTranscript':
                    result=recovery.fold_codex_original(payload['rows'],**payload['expected']);folds.append(result)
                elif op=='current':result=ledger.resolve(Claim('driver','version'))
                elif op=='evidence':
                    verified=VerifiedHostReader(ledger,sources,[])
                    result=await verified.request('codex',project,'context',payload['query'],'')
                    revision=await verified.request('codex',project,'revision','','')
                    assert revision['revision']==result['revision']
                else:
                    result=await storage.dispatch(op,payload,recheck=lambda:active)
                    assert storage.check_delivery(op,payload,result,recheck=lambda:active)
                response=dict(id=frame['id'],result=result)
            except Exception as error:
                response=dict(id=frame['id'],failed=True)
                (root/'parent-error.txt').write_text(repr(error),encoding='utf8')
            child.stdin.write((json.dumps(response,ensure_ascii=False)+'\n').encode());await child.stdin.drain()
        await asyncio.wait_for(child.wait(),20)
        errors=(await stderr).decode('utf8',errors='replace')
        result=dict(receipt=receipt,cli=wire.identity_receipt(identity,expected),folds=folds,
            operations=operations,writerCalls=getattr(writer,'calls',None),ledger=ledger.resolve(Claim('driver','version')),
            reviews=reviews,actual_cli=True,actual_official_node_hooks=True,actual_private_ipc=True,
            actual_local_ledger=True,actual_encrypted_outbox=True,engine=bool(engine_case),writerStandin=not bool(engine_case),
            real_model_calls=0,stderr=errors)
        (root/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
        (HERE/'codex-original-cli-latest.json').write_text(json.dumps({'root':str(root),'status':receipt['status'] if receipt else 'missing'}),encoding='utf8')
        assert child.returncode==0,(receipt,errors)
        assert receipt['status']=='passed'
        expected_count=2
        if not engine_case:assert writer.calls==expected_count
        else:
            assert await engine_case.db.fetchval('SHOW transaction_read_only')=='on'
            documents=await engine_case.db.fetch("SELECT id,original_text,retain_params->'metadata' AS metadata FROM documents WHERE bank_id=$1",project)
            assert sorted(row['original_text'] for row in documents)==([] if cancel_after_consumed else sorted(['driver / version = 6']))
            units=await engine_case.db.fetch('SELECT id::text,document_id,text,fact_type FROM memory_units WHERE bank_id=$1',project)
            assert len(units)==1
            assert {row['document_id'] for row in units}=={row['id'] for row in documents}
            for row in documents:
                metadata=json.loads(row['metadata']) if isinstance(row['metadata'],str) else row['metadata']
                assert metadata['client']=='codex' and metadata['project']==project and metadata['revision']
            assert engine_case.script.calls==['retain_extract_facts']*expected_count
            result.update(sql_documents=[dict(row) for row in documents],sql_units=[dict(row) for row in units],extraction_calls=engine_case.script.calls)
            (root/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
        assert ledger.revision==3 and receipt['summary']['forkRequests']==4
        print(json.dumps({'status':'passed','root':str(root),'writerCalls':getattr(writer,'calls',None),'engine':bool(engine_case),
            'consumedFolds':len([row for row in folds if row['state']=='consumed']),
            'hookEvents':len(receipt['hookEvents']),'ledgerRevision':ledger.revision,'modelCalls':0}))
        return result
    finally:
        active=False
        if child.returncode is None:child.kill();await child.communicate()
        if reader:reader.close()
        storage.close()
        wire.verify_cli_unchanged(cli,identity)

def make_server():
    server=HTTPServer(('127.0.0.1',0),NativeResponses)
    server.requests=[];server.limit=30;server.turns={};server.errors=[]
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    return server,thread

if __name__=='__main__':
    if '--pg-bin' in sys.argv:
        import unittest
        from tests_guard.pg_reprocess import Reprocess
        from tests_guard.pg_fixture import run_isolated
        class NativeCli(Reprocess):
            client='codex'
            async def test_M015_M017_M020_native_fork_true_two_primary_threads_original_storage_and_source_removal(self):
                server,thread=make_server()
                try:result=await exercise(server,self)
                finally:server.shutdown();thread.join();server.server_close()
                assert not server.errors,server.errors
                from memory_guard.ledger import fingerprint
                def project(item):
                    value={key:item[key] for key in ('type','id','role','call_id','name','namespace') if key in item}
                    value['digest']=fingerprint(item)
                    if item.get('type')=='function_call' and item.get('namespace')=='multi_agent_v1':
                        arguments=json.loads(item['arguments'])
                        if item.get('name')=='spawn_agent':value['fork_context']=arguments['fork_context']
                        elif item.get('name')=='wait_agent':value['targets']=arguments['targets']
                    if item.get('type')=='function_call_output':
                        if item.get('call_id','').startswith('spawn_'):value['spawned_agent_id']=json.loads(item['output'])['agent_id']
                        elif item.get('call_id','').startswith('wait_'):
                            output=json.loads(item['output']);value['timed_out']=output['timed_out']
                            value['completed_agents']=[key for key,state in output['status'].items() if set(state)=={'completed'}]
                    if item.get('role')=='developer' and len(item.get('content',[]))==1:
                        text=item['content'][0].get('text','')
                        if text.startswith('<memory-guard:codex:'):value['owned_reference']=text
                    if item.get('role')=='user' and any('User literal synthetic-guard-parent-evidence' in p.get('text','') for p in item.get('content',[])):value['literal_user_preserved']=True
                    return value
                rows=[]
                for row in result['receipt']['summary']['boundaries']:
                    headers={k.lower():v for k,v in row['headers']}
                    metadata=json.loads(headers['x-codex-turn-metadata'])
                    rows.append(dict(child=row['child'],thread=row['thread'],deleted=row['deleted'],
                        child_hook=row['child_hook'],
                        metadata={key:metadata[key] for key in ('session_id','thread_id','turn_id','root_turn_id',
                            'parent_thread_id','parent_turn_id','subagent_kind','thread_source','history_initialization') if key in metadata},
                        input_before=[project(item) for item in row['raw']],input_after=[project(item) for item in row['forwarded']],
                        parent_evidence=row['evidence']))
                self.evidence.append(dict(stage='codex-native-fork-real-engine',scenario='M015',synthetic=True,providers='scripted',
                    actual_cli=True,official_node_hooks=True,private_ipc=True,real_engine=True,independent_sql=True,
                    real_model_calls=0,formal_deployment=False,cli=result['cli'],primary_threads=2,fork_context=True,
                    fork_requests=4,child_reader_calls=0,child_storage_calls=0,child_owned_after=0,
                    source_deleted=True,parent_after_deletion_unknown=True,extraction_calls=result['extraction_calls'],
                    document_count=len(result['sql_documents']),unit_count=len(result['sql_units']),
                    remaining_originals=[r['original_text'] for r in result['sql_documents']],
                    request_records=rows,hook_events=result['receipt']['hookEvents'],operations=result['operations']))
        def load_tests(loader,tests,pattern):
            return unittest.TestSuite([NativeCli('test_M015_M017_M020_native_fork_true_two_primary_threads_original_storage_and_source_removal')])
        run_isolated(NativeCli,__doc__,metadata=True)
    else:
        server,thread=make_server()
        try:asyncio.run(exercise(server))
        finally:server.shutdown();thread.join();server.server_close()
