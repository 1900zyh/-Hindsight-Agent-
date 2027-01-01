"""Fresh Node supervisors recover actual native CLI originals using fresh grants."""
import argparse
import asyncio
import hashlib
from http.server import HTTPServer
from io import BytesIO
import json
from pathlib import Path
import shutil
import sys
import threading

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--pg-bin',required=True,type=Path)
parser.add_argument('--codex-cli',required=True,type=Path)
parser.add_argument('--package',required=True,type=Path)
parser.add_argument('--expected-cli-version',required=True)
parser.add_argument('--expected-cli-sha256',required=True)
parser.add_argument('--repository',required=True,type=Path)
parser.add_argument('--output-root',required=True,type=Path)
args=parser.parse_args()
ROOT=Path(__file__).resolve().parents[1]
REPO=args.repository.resolve(strict=True)
sys.path.insert(0,str(REPO))
from memory_guard import Claim,Ledger,Scope
from memory_guard.codex_storage import CodexHostStorage
from memory_guard.codex_recovery import fold_codex_original
from memory_guard.codex_transcript_reader import CodexTranscriptReader
from memory_guard.dsh_storage import UserRevision
from memory_guard.hindsight import HindsightSources
from memory_guard.host_reader import VerifiedHostReader
from tests_guard import codex_wire as wire
from tests_guard.pg_reprocess import Reprocess
from tests_guard.pg_fixture import run_isolated
import unittest

class Responses(wire.Responses):
    def do_POST(self):
        try:
            size=int(self.headers.get('Content-Length',0));assert 0<size<=1048576
            body=self.server.boundary(json.loads(self.rfile.read(size)),list(self.headers.raw_items()))
            data=json.dumps(body).encode();self.rfile=BytesIO(data);self.headers.replace_header('Content-Length',str(len(data)))
        except Exception:
            self.send_error(400);return
        return super().do_POST()

class CodexRestart(Reprocess):
    client='codex'
    async def test_M017_M020_new_process_rechecks_native_pending_and_avoids_duplicate_extract(self):
        await self.exercise()
    async def test_M020_committed_engine_result_lost_is_reconciled_without_extract_retry(self):
        await self.exercise(lose_committed_receipt=True)
    async def exercise(self,lose_committed_receipt=False):
        root=args.output_root.resolve(strict=True)/('restart-run-'+self.bank)
        root.mkdir();work=root/'work';work.mkdir();(root/'codex').mkdir()
        node=Path(shutil.which('node')).resolve()
        env=wire.isolated_env(root,node);env.setdefault('PATHEXT','.COM;.EXE;.BAT;.CMD')
        server=HTTPServer(('127.0.0.1',0),Responses);server.requests=[];server.limit=2
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        wire.configure(root,work,env,node,args.package.resolve(strict=True),server.server_port)
        (work/'offline.mjs').write_text("""import {Socket} from 'node:net';const connect=Socket.prototype.connect;
globalThis.fetch=()=>process.exit(89);Socket.prototype.connect=function(...args){
const value=Array.isArray(args[0])?args[0][0]:args[0],path=typeof value==='string'?value:value?.path;
if(typeof path!=='string'||path!==process.env.MEMORY_GUARD_CODEX_PIPE)process.exit(89);
return Reflect.apply(connect,this,args)};""",encoding='utf8')
        cli=args.codex_cli.resolve(strict=True);expected=wire.CLIIdentity(args.expected_cli_version,args.expected_cli_sha256)
        identity=wire.verify_cli(cli,work,env,expected)
        scope=Scope('codex',self.bank);ledger=Ledger(root/'guard',scope,create=True)
        ledger.record(Claim('driver','version'),event_id='initial',source='explicit-seed',kind='world',value='6')
        sources=HindsightSources(self.engine,self.request,scope,self.bank)
        self.script.lines=['之前driver版本记错了，正确是7。']
        stamp=hashlib.sha256(('codex\0'+self.bank+'\0'+str(work)).encode()).hexdigest()
        receipts=[];trusted=None;loop=asyncio.get_running_loop()
        try:
            for phase in ('prepare','denied','withheld','recover','duplicate'):
                allowed=phase!='denied'
                def review(turn,admission):
                    return UserRevision(Claim('driver','version'),'7','correct',1) if turn.text==self.script.lines[0] else None
                # Reopen actual protected storage and rollout reader per new
                # supervisor. No old Node token/nonce or read handle survives.
                storage=CodexHostStorage(ledger,sources,bank_id=self.bank,scope_identity=stamp,cwd=work,
                    is_authorized=lambda admission:allowed and phase!='withheld',review_correction=review)
                if lose_committed_receipt and phase=='recover':
                    actual_retain=storage.writer.retain
                    async def committed_receipt_lost(turn,*,recheck):
                        result=await actual_retain(turn,recheck=recheck)
                        assert result['status']=='retained'
                        raise RuntimeError('Explicit synthetic loss after actual engine commit')
                    storage.writer.retain=committed_receipt_lost
                reader=CodexTranscriptReader(root/'codex/sessions',work) if trusted else None
                registered=reader.register(trusted['session_id'],trusted['transcript_path']) if trusted else None
                config=dict(cli=str(cli),cliSha256=identity.sha256,env=env,repository=str(REPO),phase=phase,allowed=allowed,
                    loseCommittedReceipt=lose_committed_receipt,
                    trustedSession=trusted,package=str(args.package.resolve(strict=True)),home=str(root),work=str(work),
                    binding=dict(client='codex',project=self.bank,bank=self.bank,scopeStamp=stamp,cwd=str(work)))
                config_path=root/(phase+'.json');config_path.write_text(json.dumps(config),encoding='utf8')
                child=await asyncio.create_subprocess_exec(str(node),str(ROOT/'tests_guard/codex_restart_cli.mjs'),str(config_path),
                    cwd=work,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,limit=8388608)
                stderr=asyncio.create_task(child.stderr.read());futures={};serial=0;folds=[];ops=[];receipt=None
                async def boundary(body,headers):
                    nonlocal serial
                    serial+=1;identifier=serial;future=loop.create_future();futures[identifier]=future
                    child.stdin.write((json.dumps(dict(type='boundary',id=identifier,request=body,headers=headers))+'\n').encode());await child.stdin.drain()
                    try:return await asyncio.wait_for(future,20)
                    finally:futures.pop(identifier,None)
                server.boundary=lambda body,headers:asyncio.run_coroutine_threadsafe(boundary(body,headers),loop).result(25)
                try:
                    while line:=await asyncio.wait_for(child.stdout.readline(),60):
                        frame=json.loads(line)
                        if frame['type']=='done':receipt=frame['receipt'];break
                        if frame['type']=='boundary-result':
                            future=futures[frame['id']]
                            if frame.get('failed'):future.set_exception(RuntimeError('Boundary rejected'))
                            else:future.set_result(frame['result'])
                            continue
                        op,payload=frame['operation'],frame['payload'];ops.append(op)
                        try:
                            if op=='readTranscript':
                                assert trusted and payload['sessionId']==trusted['session_id']
                                result=reader.read(registered)
                            elif op=='foldTranscript':result=fold_codex_original(payload['rows'],**payload['expected']);folds.append(result)
                            elif op=='current':result=ledger.resolve(Claim('driver','version'))
                            elif op=='evidence':
                                verified=VerifiedHostReader(ledger,sources,[])
                                result=await verified.request('codex',self.bank,'context',payload['query'],'')
                                assert (await verified.request('codex',self.bank,'revision','',''))['revision']==result['revision']
                            else:
                                result=await storage.dispatch(op,payload,recheck=lambda:allowed)
                                assert storage.check_delivery(op,payload,result,recheck=lambda:allowed)
                            response=dict(id=frame['id'],result=result)
                        except Exception as error:
                            response=dict(id=frame['id'],failed=True);(root/(phase+'-error.txt')).write_text(repr(error),encoding='utf8')
                        child.stdin.write((json.dumps(response,ensure_ascii=False)+'\n').encode());await child.stdin.drain()
                    await asyncio.wait_for(child.wait(),20)
                    self.assertEqual(child.returncode,0,(receipt,(await stderr).decode(errors='replace')))
                    self.assertEqual(receipt['status'],'passed')
                    receipt['parent_operations']=ops;receipt['parent_folds']=folds
                    receipt['extraction_calls_after']=len(self.script.calls)
                    receipts.append(receipt)
                    if phase=='prepare':
                        trusted=receipt['trustedSession'];self.assertEqual(ledger.revision,1);self.assertEqual(self.script.calls,[])
                    elif phase=='denied':self.assertEqual(ops,[]);self.assertEqual(self.script.calls,[])
                    elif phase=='withheld':
                        self.assertEqual(ops,['pending']);self.assertEqual(self.script.calls,[])
                        self.assertTrue(receipt['readPermissionCannotHideUnapprovedOriginal'])
                    else:
                        self.assertEqual(ledger.revision,2);self.assertEqual(len(self.script.calls),1)
                        if lose_committed_receipt and phase=='recover':
                            self.assertTrue(receipt['committedButUnacknowledgedRecoveryBlocked'])
                            self.assertEqual(storage.outbox.status()['review'],1)
                        else:self.assertEqual(receipt['recovered'][0]['status'],'retained' if phase=='recover' else 'duplicate')
                finally:
                    if child.returncode is None:child.kill();await child.communicate()
                    if reader:reader.close()
                    storage.close()
            self.assertEqual(len({row['pid'] for row in receipts}),5)
            self.assertEqual(len(server.requests),2)
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
            docs=await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1',self.bank)
            units=await self.db.fetch('SELECT document_id,text FROM memory_units WHERE bank_id=$1',self.bank)
            self.assertEqual([row['original_text'] for row in docs],self.script.lines)
            self.assertEqual(len(units),1);self.assertEqual(units[0]['document_id'],docs[0]['id'])
            result=dict(stage='codex-native-supervisor-process-restart',scenario='M017',synthetic=True,real_model_calls=0,
                committed_receipt_lost=lose_committed_receipt,
                cli=wire.identity_receipt(identity,expected),receipts=receipts,sql_documents=[dict(row) for row in docs],sql_facts=[dict(row) for row in units],
                extraction_calls=self.script.calls,ledger=ledger.resolve(Claim('driver','version')),python_worker_restarted=False,
                formal_deployment=False,native_cli_abort_tested=False)
            (root/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');self.evidence.append(result)
        finally:
            server.shutdown();thread.join();server.server_close();wire.verify_cli_unchanged(cli,identity)

def load_tests(loader,tests,pattern):
    return unittest.TestSuite([CodexRestart('test_M017_M020_new_process_rechecks_native_pending_and_avoids_duplicate_extract'),
        CodexRestart('test_M020_committed_engine_result_lost_is_reconciled_without_extract_retry')])

if __name__=='__main__':
    sys.argv=[sys.argv[0],'--pg-bin',str(args.pg_bin)]
    run_isolated(CodexRestart,__doc__,metadata=True)
