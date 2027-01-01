"""Actual CLI + official Node hooks + private IPC + native fold + local stores."""
import asyncio
import hashlib
from http.server import HTTPServer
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

class NativeResponses(wire.Responses):
    def do_POST(self):
        try:
            size=int(self.headers.get('Content-Length',0))
            assert 0<size<=1048576
            original=json.loads(self.rfile.read(size))
            prepared=self.server.boundary(original,list(self.headers.raw_items()))
            data=json.dumps(prepared).encode()
            self.rfile=BytesIO(data)
            self.headers.replace_header('Content-Length',str(len(data)))
        except Exception:
            self.send_error(400);return
        return super().do_POST()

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
        engine_case.script.lines=['driver / version = 6','之前driver版本记错了，正确是7。']
    else:sources=SimpleNamespace(scope=scope,bank=project,engine=None,request=None)
    active=True
    reviews=[]
    def review(turn,admission):
        reviews.append({'text':turn.text,'turn_id':turn.turn_id})
        if turn.text=='之前driver版本记错了，正确是7。':return UserRevision(Claim('driver','version'),'7','correct',1)
        return None
    storage=storage_module.CodexHostStorage(ledger,sources,bank_id=project,scope_identity=stamp,cwd=work,
        is_authorized=lambda admission:active,review_correction=review)
    if not engine_case:storage.writer=storage_tests.Writer(storage)
    writer=storage.writer
    reader=None;registered={};folds=[];operations=[]
    cli=ARGS.codex.resolve(strict=True)
    expected=wire.CLIIdentity(ARGS.expected_cli_version,ARGS.expected_cli_sha256)
    identity=wire.verify_cli(cli,work,env,expected)
    config=dict(cli=str(cli),cliSha256=identity.sha256,env=env,repository=str(REPO),
        cancelAfterConsumed=cancel_after_consumed,
        package=str(ARGS.package.resolve(strict=True)),home=str(root),work=str(work),
        binding=dict(client='codex',project=project,bank=project,scopeStamp=stamp,cwd=str(work)))
    path=root/'config.json';path.write_text(json.dumps(config),encoding='utf8')
    child=await asyncio.create_subprocess_exec(str(node),str(ROOT/'tests_guard/codex_original_cli.mjs'),str(path),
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
                if op=='readTranscript':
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
        expected_count=0 if cancel_after_consumed else 2
        if not engine_case:assert writer.calls==expected_count
        else:
            assert await engine_case.db.fetchval('SHOW transaction_read_only')=='on'
            documents=await engine_case.db.fetch("SELECT id,original_text,retain_params->'metadata' AS metadata FROM documents WHERE bank_id=$1",project)
            assert sorted(row['original_text'] for row in documents)==([] if cancel_after_consumed else sorted(['driver / version = 6','之前driver版本记错了，正确是7。']))
            units=await engine_case.db.fetch('SELECT id::text,document_id,text,fact_type FROM memory_units WHERE bank_id=$1',project)
            assert len(units)==expected_count
            assert {row['document_id'] for row in units}=={row['id'] for row in documents}
            for row in documents:
                metadata=json.loads(row['metadata']) if isinstance(row['metadata'],str) else row['metadata']
                assert metadata['client']=='codex' and metadata['project']==project and metadata['revision']
            assert engine_case.script.calls==['retain_extract_facts']*expected_count
            result.update(sql_documents=[dict(row) for row in documents],sql_units=[dict(row) for row in units],extraction_calls=engine_case.script.calls)
            (root/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
        assert ledger.revision==(1 if cancel_after_consumed else 2) and result['ledger']['value']==('6' if cancel_after_consumed else '7')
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
    server.requests=[];server.limit=3
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    return server,thread

if __name__=='__main__':
    if '--pg-bin' in sys.argv:
        import unittest
        from tests_guard.pg_reprocess import Reprocess
        from tests_guard.pg_fixture import run_isolated
        class NativeCli(Reprocess):
            client='codex'
            async def test_M017_M020_native_cli_original_correction_and_next_question(self):
                server,thread=make_server()
                try:result=await exercise(server,self)
                finally:server.shutdown();thread.join();server.server_close()
                self.evidence.append(dict(stage='codex-native-original-cli-real-engine',scenario='M017',
                    synthetic=True,providers='scripted',**result))
            async def test_M020_native_consumed_then_cancelled_original_blocks_next_read(self):
                server,thread=make_server()
                try:result=await exercise(server,self,cancel_after_consumed=True)
                finally:server.shutdown();thread.join();server.server_close()
                self.evidence.append(dict(stage='codex-native-consumed-cancel-read-block',scenario='M020',
                    synthetic=True,providers='scripted',**result))
        def load_tests(loader,tests,pattern):
            return unittest.TestSuite([NativeCli('test_M017_M020_native_cli_original_correction_and_next_question'),
                NativeCli('test_M020_native_consumed_then_cancelled_original_blocks_next_read')])
        run_isolated(NativeCli,__doc__,metadata=True)
    else:
        server,thread=make_server()
        try:asyncio.run(exercise(server))
        finally:server.shutdown();thread.join();server.server_close()
