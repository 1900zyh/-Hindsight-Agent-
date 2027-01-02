"""Actual SDK optional task factory on a disposable PostgreSQL engine."""
import argparse,asyncio,json,os,subprocess,sys,unittest
from pathlib import Path
from .pg_reprocess import Reprocess
class TaskFactoryPG(Reprocess):
 client='dsh';evidence=[]
 async def test_M009_M010_optional_factory_real_sdk_selection_tasks_and_revocation(self):
  repo=Path(__file__).resolve().parents[1];root=self.database[0].parent/'task-factory-sdk';root.mkdir();settings=root/'settings.json';settings.write_text(json.dumps(self.database[1]))
  scenarios=[]
  for mode in ['revoke-final','invalidate-final','allowed']:
   folder=root/mode;folder.mkdir();env={k:v for k,v in os.environ.items()if k.upper()in('PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
   child=await asyncio.create_subprocess_exec('node',str(repo/'tests_guard/dsh_task_factory_sdk.mjs'),str(folder),str(self.sdk),str(repo),sys.executable,str(repo/'tests_guard/dsh_task_factory_bootstrap.py'),mode,str(settings),cwd=repo,env=env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
   try:out,error=await asyncio.wait_for(child.communicate(),100)
   finally:
    if child.returncode is None:child.kill();await child.wait()
   self.assertEqual(child.returncode,0,error.decode()[-6000:]+out.decode()[-6000:])
   row=json.loads((folder/'receipt.json').read_text());state=json.loads((folder/'actual-worker/worker-task-state.json').read_text());closed=json.loads((folder/'actual-worker/composition-closed.json').read_text())
   self.assertEqual(row['status'],'passed');self.assertEqual(row['ambiguous']['status'],'choose');self.assertFalse(row['ambiguous']['execute']);self.assertEqual({x['task_id']for x in row['ambiguous']['view']['检查点']},{'UI-4','API-8'})
   self.assertEqual(state['otherTask']['progress'],'待运行');self.assertEqual(state['otherTask']['revision'],1);self.assertEqual(state['processStarts'],int(mode=='allowed'));self.assertEqual(closed['memory_revision'],0);self.assertTrue(closed['task_closed']);self.assertTrue(closed['factory_close']['closed'])
   self.assertEqual(state['operationReceipt']['status'],'succeeded'if mode=='allowed'else'unknown');self.assertEqual(row['realModelCalls'],0);self.assertEqual(row['networkAttempts'],0)
   self.assertEqual([x['source']['rpcId']for x in row['userEvents']if x['source']['kind']=='user'],['ambiguous-task','select-task','execute-task'])
   if mode=='allowed':
    restored=row['restoredTask'];self.assertNotEqual(restored['newSession'],restored['originalSession'])
    self.assertIn('direct trusted synthetic',restored['inputProvenance']);self.assertEqual(restored['state']['processStarts'],0)
    self.assertEqual(restored['selected']['status'],'track');self.assertEqual(restored['tracked']['status'],'track');self.assertFalse(restored['tracked']['executed']);self.assertEqual(restored['continued']['status'],'track');self.assertFalse(restored['continued']['executed'])
    self.assertEqual(row['restoredWorkerExit'],dict(code=0,signal=None))
   scenarios.append(dict(mode=mode,receipt=row,actual_task_state=state,composition_close=closed))
  self.evidence.append(dict(stage='isolated-dsh-task-factory-sdk',scenario='M009',actual_sdk=True,actual_pg=True,actual_private_worker=True,scenarios=scenarios,real_model_calls=0,formal_deployment=False,model_accuracy_established=False))
def load_tests(loader,tests,pattern):return unittest.TestSuite(TaskFactoryPG(n)for n in vars(TaskFactoryPG)if n.startswith('test_'))
if __name__=='__main__':
 p=argparse.ArgumentParser()
 for n in ['pg-bin','package','dsh-sdk-root']:p.add_argument('--'+n,type=Path,required=True)
 a=p.parse_args();TaskFactoryPG.sdk=a.dsh_sdk_root.resolve(strict=True);TaskFactoryPG.package=a.package.resolve(strict=True);sys.argv=[sys.argv[0],'--pg-bin',str(a.pg_bin)]
 from .pg_fixture import run_isolated
 run_isolated(TaskFactoryPG,__doc__,metadata=True)
