"""Actual SDK and private worker display a fixed event's read-only progress."""
import asyncio,argparse,hashlib,json,os,sqlite3,sys,unittest
from contextlib import closing
from pathlib import Path
from .pg_reprocess import Reprocess


class ProgressEntryPG(Reprocess):
    package=sdk=None
    client='dsh'
    evidence=[]
    async def test_M017_M020_readonly_chinese_progress_uses_real_sdk_pair(self):
        root=self.database[0].parent/'progress-sdk';root.mkdir()
        repo=Path(__file__).resolve().parents[1];config=root/'startup.json'
        config.write_text(json.dumps(dict(pythonExecutable=sys.executable,
            workerFile=str(repo/('tests_guard/bounded_worker.py' if os.environ.get('MEMORY_GUARD_TEST_SOCKETPAIR') == 'bounded-v1' else 'memory_guard/dsh_worker.py')),bootstrap=str(repo/'tests_guard/dsh_progress_bootstrap.py'),
            engineFactory=str(repo/'tests_guard/dsh_isolated_engine_fixture.py'),progress=True,autoReview=False,
            options=dict(settings=self.database[1]),label='progress-scripted-engine')),encoding='utf8')
        env={k:v for k,v in os.environ.items()if k.upper()in('PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
        child=await asyncio.create_subprocess_exec('node',str(repo/'tests_guard/dsh_progress_sdk.mjs'),
            str(root),str(self.package),str(self.sdk),str(repo),self.bank,self.bank,str(config),cwd=repo,env=env,
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(__import__('subprocess'),'CREATE_NO_WINDOW',0))
        stderr=asyncio.create_task(child.stderr.read());done=None;displays=[]
        async def snapshot():
            local={}
            for p in (root/'actual-worker').rglob('*.sqlite3'):
                with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True))as db:
                    tables=[row[0]for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
                    value={name:[list(row)for row in db.execute('SELECT * FROM "'+name.replace('"','""')+'" ORDER BY rowid')]
                           for name in tables}
                # Compare logical contents. Hash the representation so encrypted blobs remain local.
                local[p.relative_to(root/'actual-worker').as_posix()]=hashlib.sha256(repr(value).encode()).hexdigest()
            documents=await self.db.fetch('SELECT id,original_text,retain_params FROM documents WHERE bank_id=$1 ORDER BY id',self.bank)
            units=await self.db.fetch('SELECT id::text,document_id,text FROM memory_units WHERE bank_id=$1 ORDER BY id',self.bank)
            return dict(local=local,documents=hashlib.sha256(repr(documents).encode()).hexdigest(),
                        units=hashlib.sha256(repr(units).encode()).hexdigest())
        try:
            while line:=await asyncio.wait_for(child.stdout.readline(),160):
                if not line.startswith(b'{'):continue
                frame=json.loads(line)
                if frame.get('type')=='progress-display':displays.append(frame['text']);continue
                if frame.get('type')=='done':done=frame['receipt'];break
                self.assertEqual(frame['type'],'storage');op=frame['operation']
                if op=='snapshot-local':result=await snapshot()
                else:
                    self.assertEqual(op,'delete-current')
                    documents=await self.db.fetch('SELECT id FROM documents WHERE bank_id=$1 AND original_text=$2',self.bank,'之前driver版本记错了，正确是7。')
                    self.assertEqual(len(documents),1)
                    await self.engine.delete_document(documents[0]['id'],self.bank,request_context=self.request)
                    result=dict(deleted=True)
                child.stdin.write((json.dumps(dict(type='storage-result',id=frame['id'],result=result))+'\n').encode());await child.stdin.drain()
            await asyncio.wait_for(child.wait(),25);error=(await stderr).decode('utf8',errors='replace')
            self.assertEqual(child.returncode,0,(done or{},error[-5000:]))
            entry=done['progressEntry'];self.assertEqual(done['status'],'passed')
            self.assertEqual(displays,[entry['text']]);self.assertEqual(entry['status'],'ok')
            self.assertEqual(entry['queryModelCalls'],0);self.assertTrue(entry['queryStorageUnchanged'])
            self.assertFalse(entry['progress']['允许执行'])
            self.evidence.append(dict(stage='readonly-correction-progress-entry',scenario='M017',
                actual_sdk=True,private_project_worker=True,actual_pg=True,display=entry['text'],
                progress=entry['progress'],query_model_calls=entry['queryModelCalls'],query_storage_unchanged=True,
                sdk_model_count_before=entry['sdkModelCountBefore'],sdk_model_count_after=entry['sdkModelCountAfter'],
                storage_before=entry['storageBefore'],storage_after=entry['storageAfter'],
                entry_scope='fixed current owner project and correction event, local canonical receipts only',
                automatic_maintenance=False,providers='scripted',real_model_calls=0,production_installed=False))
        finally:
            if child.returncode is None:child.kill();await child.communicate()


def load_tests(loader,tests,pattern):
    return unittest.TestSuite(ProgressEntryPG(name)for name in vars(ProgressEntryPG)if name.startswith('test_'))
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for n in('pg-bin','package','dsh-sdk-root'):p.add_argument('--'+n,type=Path,required=True)
    a=p.parse_args();ProgressEntryPG.package=a.package;ProgressEntryPG.sdk=a.dsh_sdk_root
    sys.argv=[sys.argv[0],'--pg-bin',str(a.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(ProgressEntryPG,__doc__,metadata=True)
