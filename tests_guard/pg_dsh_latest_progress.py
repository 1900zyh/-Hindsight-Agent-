"""Actual SDK factory composition, scripted language and temporary PostgreSQL."""
import argparse,asyncio,hashlib,json,os,sqlite3,subprocess,sys,unittest
from contextlib import closing
from pathlib import Path
from .pg_reprocess import Reprocess

class LatestProgressPG(Reprocess):
 client='dsh'
 evidence=[]
 async def test_M017_M020_latest_progress_readonly_current_claim_and_private_head(self):
  root=self.database[0].parent/'intent-factory-sdk';root.mkdir();repository=Path(__file__).resolve().parents[1]
  config=root/'worker.json';config.write_text(json.dumps(dict(pythonExecutable=sys.executable,workerFile=str(repository/('tests_guard/bounded_worker.py' if os.environ.get('MEMORY_GUARD_TEST_SOCKETPAIR') == 'bounded-v1' else 'memory_guard/dsh_worker.py')),
   bootstrap=str(repository/'tests_guard/dsh_latest_progress_bootstrap.py'),repository=str(repository),label='isolated-intent-factory-scripted-language',options=dict(settings=self.database[1]))),encoding='utf8')
  env={k:v for k,v in os.environ.items()if k.upper()in{'PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
  child=await asyncio.create_subprocess_exec('node',str(repository/'tests_guard/dsh_latest_progress_sdk.mjs'),str(root),str(self.package),str(self.sdk),str(repository),self.bank,self.bank,str(config),
   cwd=repository,env=env,stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,limit=8388608,
   creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
  error_task=asyncio.create_task(child.stderr.read());done=None;withdrawals=[]
  async def snapshot():
   local={}
   for path in (root/'actual-worker').rglob('*.sqlite3'):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True))as db:
     tables=[n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
     content={n:db.execute('SELECT * FROM "'+n.replace('"','""')+'" ORDER BY rowid').fetchall()for n in tables}
    local[path.relative_to(root/'actual-worker').as_posix()]=hashlib.sha256(repr(content).encode()).hexdigest()
   sql={}
   async with self.db.transaction(isolation='repeatable_read',readonly=True):
    tables=await self.db.fetch("SELECT schemaname,tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
    for table in tables:
     name=table['tablename'];identifier='"'+name.replace('"','""')+'"'
     rows=await self.db.fetch('SELECT row_to_json(t)::text AS row FROM '+identifier+' t ORDER BY row_to_json(t)::text')
     sql[name]=hashlib.sha256(repr([x['row']for x in rows]).encode()).hexdigest()
   countfile=root/'actual-worker/intent-model-count.txt'
   return dict(local=local,sql=sql,intent_model_count=int(countfile.read_text())if countfile.exists()else 0)
  try:
   while line:=await asyncio.wait_for(child.stdout.readline(),150):
    if not line.startswith(b'{'):continue
    frame=json.loads(line)
    if frame.get('type')=='done':done=frame['receipt'];break
    self.assertEqual((frame['type'],frame['slot']),('storage','fixture'))
    if frame['operation']=='snapshot-progress74':
     result=await snapshot()
     child.stdin.write((json.dumps(dict(type='storage-result',id=frame['id'],result=result))+'\n').encode());await child.stdin.drain();continue
    self.assertEqual(frame['operation'],'withdraw-original73')
    # Trusted fixture directly withdraws this known consumed correction in the
    # existing privacy database, without a product command or authorization API.
    from memory_guard.privacy import PrivacyStore
    from memory_guard.turns import turn_key
    files=list((root/'actual-worker/guard').rglob('privacy.sqlite3'));self.assertEqual(len(files),1)
    with PrivacyStore(files[0],'dsh')as policy:policy.block(turn_key(self.bank,frame['payload']['turnId']))
    withdrawals.append(frame['payload']['turnId']);self.assertEqual(len(withdrawals),1)
    child.stdin.write((json.dumps(dict(type='storage-result',id=frame['id'],result={'blocked':True}))+'\n').encode());await child.stdin.drain()
   await asyncio.wait_for(child.wait(),30);error=await error_task
   self.assertEqual(child.returncode,0,error.decode('utf8',errors='replace')[-9000:]+str(done)[-2000:]);self.assertIsNotNone(done);self.assertEqual(done['status'],'passed')
  finally:
   if child.returncode is None:child.kill();await child.wait()
   if not error_task.done():error_task.cancel()
  self.assertEqual(done['currentInputValues'],['6','7']);self.assertEqual(done['realModelCalls'],0);self.assertEqual(done['networkAttempts'],0)
  self.assertTrue(done['withdrawalReadbackUnknown']);self.assertTrue(done['revokedOwnerNoNewRpc']);self.assertTrue(done['workerClosed'])
  self.assertEqual(done['sharedProjectWorkers'],1);self.assertEqual(done['pendingReadPairs'],0)
  values={z['requestId']:z['value']for z in done['inputChecks']}
  self.assertEqual(values['query655'],'6');self.assertEqual(values['query755'],'7');self.assertEqual(values['sibling-current755'],'7');self.assertEqual(values['after-withdraw73'],'unknown');self.assertEqual(values['after-revoke73'],'revoked')
  engine=json.loads((root/'actual-worker/engine-result.json').read_text());self.assertEqual(engine['engine_type'],'MemoryEngine');self.assertEqual(engine['initial_revision'],0);self.assertEqual(engine['ledger_revision'],4)
  self.assertEqual([e['action']for e in engine['events']],['fact','fact','correct','correct']);self.assertTrue(all(json.loads(e['payload'])['kind']=='user'for e in engine['events']))
  self.assertNotEqual(engine['current'].get('status'),'verified');self.assertNotIn('value',engine['current'])
  self.assertEqual(engine['factory_binding']['claim'],dict(subject='driver',attribute='version'));self.assertTrue(engine['factory_close']['closed'])
  self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
  docs=await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1',self.bank);self.assertEqual(len(docs),4)
  self.assertCountEqual([d['original_text']for d in docs],['driver / version = 6','driver / version = 6','之前driver版本记错了，正确是7。','之前driver版本记错了，正确是8。'])
  units=await self.db.fetch('SELECT id::text,document_id,text FROM memory_units WHERE bank_id=$1',self.bank);self.assertEqual(len(units),4)
  self.assertEqual({u['document_id']for u in units},{d['id']for d in docs});self.assertEqual(engine['extraction_calls'],['retain_extract_facts']*4)
  progress=done['latestProgressReads'];self.assertEqual(len(progress),3)
  self.assertEqual([x['result']['status']for x in progress],['ok','ok','unknown'])
  for read in progress:
   self.assertEqual(read['before'],read['after']);self.assertEqual(read['sdkModelBefore'],read['sdkModelAfter'])
   self.assertEqual(len(read['before']['local']),5);self.assertGreater(len(read['before']['sql']),10)
  self.assertEqual(len(engine['events']),4)
  self.evidence.append(dict(stage='latest-correction-progress-sdk',scenario='M017',actual_sdk=True,actual_private_worker=True,actual_pg=True,initial_revision=0,final_revision=4,
   corrected_same_session='7',corrected_sibling_session='7',withdrawal_readback='unknown',revoked_owner_new_rpc=False,sql_documents=len(docs),sql_units=len(units),
   receipt=done,engine=engine,providers='scripted',real_model_calls=0,production_installed=False,model_accuracy_established=False))

def load_tests(loader,tests,pattern):return unittest.TestSuite(LatestProgressPG(n)for n in vars(LatestProgressPG)if n.startswith('test_'))
if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__)
 for n in ['pg-bin','package','dsh-sdk-root']:p.add_argument('--'+n,required=True,type=Path)
 a=p.parse_args();LatestProgressPG.package=a.package.resolve(strict=True);LatestProgressPG.sdk=a.dsh_sdk_root.resolve(strict=True);sys.argv=[sys.argv[0],'--pg-bin',str(a.pg_bin)]
 from .pg_fixture import run_isolated
 run_isolated(LatestProgressPG,__doc__,metadata=True)
