"""Actual SDK task projection into scripted provider input on temporary PG."""
import argparse,asyncio,json,os,subprocess,sys,unittest
from pathlib import Path
from .pg_reprocess import Reprocess

class TaskProjectionPG(Reprocess):
 client='dsh';evidence=[]
 async def test_M009_M010_task_projection_actual_owner_and_new_session(self):
  repo=Path(__file__).resolve().parents[1];root=self.database[0].parent/'task-projection-sdk';root.mkdir()
  settings=root/'settings.json';settings.write_text(json.dumps(self.database[1]))
  env={k:v for k,v in os.environ.items()if k.upper()in('PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
  child=await asyncio.create_subprocess_exec('node',str(repo/'tests_guard/dsh_task_projection_sdk.mjs'),str(root),str(self.package),str(self.sdk),str(repo),sys.executable,str(settings),cwd=repo,env=env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
  try:out,error=await asyncio.wait_for(child.communicate(),150)
  finally:
   if child.returncode is None:child.kill();await child.wait()
  if child.returncode and (root/'receipt.json').exists():
   print('# guard-task-projection-failed-receipt '+(root/'receipt.json').read_text(),flush=True)
  self.assertEqual(child.returncode,0,error.decode(errors='replace')[-9000:]+out.decode(errors='replace')[-9000:])
  row=json.loads((root/'receipt.json').read_text());self.assertEqual(row['status'],'passed')
  self.assertEqual(row['realModelCalls'],0);self.assertEqual(row['networkAttempts'],0)
  self.assertEqual(row['beforeOrdinary']['projectionCalls'],row['afterOrdinary']['projectionCalls'])
  self.assertEqual(row['fresh']['processStarts'],0);self.assertEqual(row['final']['processStarts'],1)
  self.assertEqual(row['final']['otherTask']['revision'],1);self.assertEqual(row['final']['operationReceipt']['status'],'succeeded')
  for phase in row['phases']:
   closed=json.loads((Path(phase['workerRoot'])/'composition-closed.json').read_text())
   self.assertEqual(closed['memory_revision'],0);self.assertTrue(closed['task_closed']);self.assertTrue(closed['factory_close']['closed'])
  self.assertEqual(len(row['inputs']),12)
  self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
  self.evidence.append(dict(stage='isolated-dsh-task-projection-sdk',scenario='M009',actual_sdk=True,actual_pg=True,
   actual_provider_messages=True,actual_new_session_owner_prompt=True,read_only_projection=True,real_model_calls=0,
   receipt=row,formal_deployment=False,model_accuracy_established=False))

def load_tests(loader,tests,pattern):return unittest.TestSuite(TaskProjectionPG(n)for n in vars(TaskProjectionPG)if n.startswith('test_'))
if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__)
 for n in ['pg-bin','package','dsh-sdk-root']:p.add_argument('--'+n,type=Path,required=True)
 a=p.parse_args();TaskProjectionPG.sdk=a.dsh_sdk_root.resolve(strict=True);TaskProjectionPG.package=a.package.resolve(strict=True);sys.argv=[sys.argv[0],'--pg-bin',str(a.pg_bin)]
 from .pg_fixture import run_isolated
 run_isolated(TaskProjectionPG,__doc__,metadata=True)
