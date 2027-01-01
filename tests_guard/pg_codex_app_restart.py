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
import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from uuid import uuid4

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--pg-bin',required=True,type=Path)
parser.add_argument('--codex-cli',required=True,type=Path)
parser.add_argument('--package',required=True,type=Path)
parser.add_argument('--expected-cli-version',required=True)
parser.add_argument('--expected-cli-sha256',required=True)
parser.add_argument('--repository',required=True,type=Path)
parser.add_argument('--output-root',required=True,type=Path)
parser.add_argument('--abrupt-prepare',action='store_true',help='terminate owned actual worker after durable prepare')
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

class CodexAppRestart(Reprocess):
    client='codex'
    async def asyncSetUp(self):
        import asyncpg
        self.bank=str(uuid4())
        self.script=SimpleNamespace(lines=[])
        self.db=await asyncpg.connect(**self.database[1],server_settings={'default_transaction_read_only':'on'})
        self.addAsyncCleanup(self.db.close)
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
    async def test_M017_M020_new_process_rechecks_native_pending_and_avoids_duplicate_extract(self):
        await self.exercise()
    async def test_M020_committed_engine_result_lost_is_reconciled_without_extract_retry(self):
        await self.exercise(lose_committed_receipt=True)
    async def exercise(self,lose_committed_receipt=False):
        root=args.output_root.resolve(strict=True)/('app-restart-run-'+self.bank)
        root.mkdir();work=root/'work';work.mkdir();(root/'codex').mkdir()
        node=Path(shutil.which('node')).resolve()
        env=wire.isolated_env(root,node);env.setdefault('PATHEXT','.COM;.EXE;.BAT;.CMD')
        server=HTTPServer(('127.0.0.1',0),Responses);server.requests=[];server.limit=2
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        server_closed=False
        def close_server():
            nonlocal server_closed
            if server_closed:return
            server_closed=True
            server.shutdown();thread.join();server.server_close()
        self.addCleanup(close_server)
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
        python_apps=[];application_receipts=[];previous_python=None
        self.script.lines=['之前driver版本记错了，正确是7。']
        stamp=hashlib.sha256(('codex\0'+self.bank+'\0'+str(work)).encode()).hexdigest()
        receipts=[];trusted=None;loop=asyncio.get_running_loop()
        try:
            for phase in ('prepare','denied','withheld','recover','duplicate'):
                allowed=phase!='denied'
                config=dict(cli=str(cli),cliSha256=identity.sha256,env=env,repository=str(REPO),phase=phase,allowed=allowed,
                    loseCommittedReceipt=lose_committed_receipt,
                    trustedSession=trusted,package=str(args.package.resolve(strict=True)),home=str(root),work=str(work),
                    binding=dict(client='codex',project=self.bank,bank=self.bank,scopeStamp=stamp,cwd=str(work)))
                config_path=root/(phase+'.json');config_path.write_text(json.dumps(config),encoding='utf8')
                worker_config=dict(config,settings=self.database[1])
                worker_path=root/(phase+'-worker.json');worker_path.write_text(json.dumps(worker_config),encoding='utf8')
                worker_env={key:value for key,value in env.items() if key not in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY')}
                app=await asyncio.create_subprocess_exec(sys.executable,'-I','-B','-X','utf8',str(ROOT/'tests_guard/codex_app_worker.py'),str(worker_path),
                    cwd=work,env=worker_env,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,limit=8388608)
                app_stderr=asyncio.create_task(app.stderr.read())
                app_handle=None;app_cleanup=None
                async def cleanup_application():
                    nonlocal app_handle
                    try:
                        if app.stdin and not app.stdin.is_closing():
                            app.stdin.close()
                        try:await asyncio.wait_for(app.wait(),15)
                        except TimeoutError:
                            if app_handle:kernel.TerminateProcess(app_handle,91)
                            if app.returncode is None:app.kill()
                            await asyncio.wait_for(app.wait(),10)
                        if app_handle:
                            if kernel.WaitForSingleObject(app_handle,10000)!=0:
                                kernel.TerminateProcess(app_handle,92)
                                if kernel.WaitForSingleObject(app_handle,5000)!=0:raise RuntimeError('Actual application process did not terminate')
                        if not app_stderr.done():await asyncio.wait_for(asyncio.shield(app_stderr),5)
                        return True
                    finally:
                        if app_handle:kernel.CloseHandle(app_handle);app_handle=None
                async def close_application():
                    nonlocal app_cleanup
                    if app_cleanup is None:app_cleanup=asyncio.create_task(cleanup_application())
                    return await asyncio.shield(app_cleanup)
                self.addAsyncCleanup(close_application)
                ready=json.loads(await asyncio.wait_for(app.stdout.readline(),40))
                self.assertEqual(ready['type'],'ready');self.assertTrue(ready['initialized'])
                kernel=ctypes.WinDLL('kernel32',use_last_error=True)
                kernel.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];kernel.OpenProcess.restype=wintypes.HANDLE
                kernel.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD];kernel.WaitForSingleObject.restype=wintypes.DWORD
                kernel.CloseHandle.argtypes=[wintypes.HANDLE];kernel.CloseHandle.restype=wintypes.BOOL
                kernel.TerminateProcess.argtypes=[wintypes.HANDLE,wintypes.UINT];kernel.TerminateProcess.restype=wintypes.BOOL
                kernel.GetExitCodeProcess.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)];kernel.GetExitCodeProcess.restype=wintypes.BOOL
                app_handle=kernel.OpenProcess(0x100000|0x1000|1,False,ready['pid'])
                assert app_handle and kernel.WaitForSingleObject(app_handle,0)==258
                python_apps.append(ready['pid']);app_serial=0
                async def app_request(op,payload):
                    nonlocal app_serial
                    app_serial+=1
                    app.stdin.write((json.dumps(dict(id=app_serial,operation=op,payload=payload),ensure_ascii=False)+'\n').encode());await app.stdin.drain()
                    answer=json.loads(await asyncio.wait_for(app.stdout.readline(),30))
                    assert answer['id']==app_serial
                    if answer.get('failed'):raise RuntimeError('Application worker rejected '+op)
                    return answer['result']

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
                            result=await app_request(op,payload)
                            if op=='foldTranscript':folds.append(result)
                            response=dict(id=frame['id'],result=result)
                        except Exception as error:
                            response=dict(id=frame['id'],failed=True);(root/(phase+'-error.txt')).write_text(repr(error),encoding='utf8')
                        child.stdin.write((json.dumps(response,ensure_ascii=False)+'\n').encode());await child.stdin.drain()
                    await asyncio.wait_for(child.wait(),20)
                    self.assertEqual(child.returncode,0,(receipt,(await stderr).decode(errors='replace')))
                    self.assertEqual(receipt['status'],'passed')
                    receipt['parent_operations']=ops;receipt['parent_folds']=folds
                    receipt['pythonAppPid']=ready['pid']
                    receipts.append(receipt)
                    if phase=='prepare':trusted=receipt['trustedSession']
                    elif phase=='denied':self.assertEqual(ops,[])
                    elif phase=='withheld':self.assertEqual(ops,['pending']);self.assertTrue(receipt['readPermissionCannotHideUnapprovedOriginal'])
                    elif lose_committed_receipt and phase=='recover':self.assertTrue(receipt['committedButUnacknowledgedRecoveryBlocked'])
                    else:self.assertEqual(receipt['recovered'][0]['status'],'retained' if phase=='recover' else 'duplicate')
                finally:
                    if child.returncode is None:child.kill();await asyncio.wait_for(child.wait(),10)
                    if not stderr.done():await asyncio.wait_for(asyncio.shield(stderr),5)
                    if args.abrupt_prepare and phase=='prepare':
                        self.assertIsNotNone(receipt)
                        self.assertEqual(ops,['pending','prepare','evidence','current'])
                        self.assertEqual(receipt['current']['value'],'6')
                        self.assertFalse((root/(phase+'-worker-result.json')).exists())
                        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1',self.bank),0)
                        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM memory_units WHERE bank_id=$1',self.bank),0)
                        self.assertEqual(kernel.WaitForSingleObject(app_handle,0),258)
                        self.assertTrue(kernel.TerminateProcess(app_handle,93))
                        self.assertEqual(kernel.WaitForSingleObject(app_handle,10000),0)
                        actual_exit=wintypes.DWORD()
                        self.assertTrue(kernel.GetExitCodeProcess(app_handle,ctypes.byref(actual_exit)))
                        self.assertEqual(actual_exit.value,93)
                        await asyncio.wait_for(app.wait(),10)
                        self.assertNotEqual(app.returncode,0)
                        self.assertEqual(await asyncio.wait_for(app.stdout.read(),5),b'')
                        self.assertFalse((root/(phase+'-worker-result.json')).exists())
                        self.assertEqual(ledger.resolve(Claim('driver','version'))['value'],'6')
                        state=dict(pid=ready['pid'],phase=phase,engineClosed=False,workerFinalReceiptAvailable=False,
                            actualWorkerTerminated=True,terminationCode=actual_exit.value,terminationHandleWaitConfirmed=True,
                            noGracefulShutdownRequested=True,extractionZeroFromNoDispatchAndSql=True,
                            extraction_calls=[],ledger=ledger.resolve(Claim('driver','version')))
                        app_terminated=await close_application()
                    else:
                        app_terminated=await close_application()
                        closed=json.loads(await asyncio.wait_for(app.stdout.readline(),5));assert closed==dict(type='closed',pid=ready['pid'],engineClosed=True)
                        self.assertEqual(app.returncode,0,(await app_stderr).decode('utf8',errors='replace'))
                        state=json.loads((root/(phase+'-worker-result.json')).read_text(encoding='utf8'))
                        self.assertTrue(state['engineClosed'])
                    application_receipts.append(state)
                    self.assertTrue(app_terminated)
                    state['actualWorkerProcessExited']=app_terminated;state['launcherExitCode']=app.returncode
                    self.assertEqual(state['pid'],ready['pid'])
                    cumulative=sum(len(item['extraction_calls']) for item in application_receipts)
                    receipt['extraction_calls_after']=cumulative
                    self.assertEqual(cumulative,0 if phase in ('prepare','denied','withheld') else 1)
                    self.assertEqual(state['ledger']['value'],'6' if phase in ('prepare','denied','withheld') else '7')
                    if lose_committed_receipt and phase=='recover':self.assertEqual(state['outbox']['review'],1)
            self.assertEqual(len({row['pid'] for row in receipts}),5)
            self.assertEqual(len(server.requests),2)
            self.assertEqual(len(set(python_apps)),5)
            self.assertTrue(set(python_apps).isdisjoint({row['pid'] for row in receipts}))
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
            docs=await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1',self.bank)
            units=await self.db.fetch('SELECT document_id,text FROM memory_units WHERE bank_id=$1',self.bank)
            self.assertEqual([row['original_text'] for row in docs],self.script.lines)
            self.assertEqual(len(units),1);self.assertEqual(units[0]['document_id'],docs[0]['id'])
            result=dict(stage='codex-native-full-application-abrupt-restart' if args.abrupt_prepare else 'codex-native-full-application-restart',scenario='M017',synthetic=True,real_model_calls=0,
                actual_worker_termination_tested=args.abrupt_prepare,
                committed_receipt_lost=lose_committed_receipt,
                cli=wire.identity_receipt(identity,expected),receipts=receipts,sql_documents=[dict(row) for row in docs],sql_facts=[dict(row) for row in units],
                extraction_calls=[call for app in application_receipts for call in app['extraction_calls']],ledger=application_receipts[-1]['ledger'],python_worker_restarted=True,
                python_applications=application_receipts,postgresql_restarted=False,application_processes_per_case=10,
                formal_deployment=False,native_cli_abort_tested=False)
            (root/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');self.evidence.append(result)
        finally:
            close_server();wire.verify_cli_unchanged(cli,identity)

def load_tests(loader,tests,pattern):
    return unittest.TestSuite([CodexAppRestart('test_M017_M020_new_process_rechecks_native_pending_and_avoids_duplicate_extract'),
        CodexAppRestart('test_M020_committed_engine_result_lost_is_reconciled_without_extract_retry')])

if __name__=='__main__':
    sys.argv=[sys.argv[0],'--pg-bin',str(args.pg_bin)]
    run_isolated(CodexAppRestart,__doc__,metadata=True)
