"""Real SDK -> project worker -> explicit factory -> temporary real engine."""
import argparse,asyncio,json,os
from pathlib import Path
import sys,unittest
from .pg_reprocess import Reprocess


class IsolatedFactoryPG(Reprocess):
    sdk=package=None
    client='dsh'
    evidence=[]
    automatic=False

    async def _exercise_factory(self):
        root=self.database[0].parent/('factory-sdk-auto' if self.automatic else 'factory-sdk-static');root.mkdir()
        repo=Path(__file__).resolve().parents[1]
        config=root/'startup.json'
        config.write_text(json.dumps(dict(pythonExecutable=sys.executable,
            workerFile=str(repo/('tests_guard/bounded_worker.py' if os.environ.get('MEMORY_GUARD_TEST_SOCKETPAIR') == 'bounded-v1' else 'memory_guard/dsh_worker.py')),
            bootstrap=str(repo/'tests_guard/dsh_isolated_factory_bootstrap.py'),
            engineFactory=str(repo/'tests_guard/dsh_isolated_engine_fixture.py'),
            autoReview=self.automatic,reviewFactory=str(repo/'tests_guard/dsh_source_review_fixture.py'),
            options=dict(settings=self.database[1]),label='isolated-scripted-engine')),encoding='utf8')
        env={k:v for k,v in os.environ.items()if k.upper()in('PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
        child=await asyncio.create_subprocess_exec('node',str(repo/'tests_guard/dsh_isolated_factory_sdk.mjs'),
            str(root),str(self.package),str(self.sdk),str(repo),self.bank,self.bank,str(config),cwd=repo,env=env,
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(__import__('subprocess'),'CREATE_NO_WINDOW',0))
        async def errors():return await child.stderr.read()
        stderr=asyncio.create_task(errors());done=None
        try:
            while line:=await asyncio.wait_for(child.stdout.readline(),160):
                if not line.startswith(b'{'):continue
                frame=json.loads(line)
                if frame.get('type')=='done':done=frame['receipt'];break
                self.assertEqual(frame['type'],'storage')
                self.assertEqual(frame['operation'],'delete-current')
                docs=await self.db.fetch('SELECT id FROM documents WHERE bank_id=$1 AND original_text=$2',
                    self.bank,'之前driver版本记错了，正确是7。')
                self.assertEqual(len(docs),1)
                await self.engine.delete_document(docs[0]['id'],self.bank,request_context=self.request)
                child.stdin.write((json.dumps(dict(type='storage-result',id=frame['id'],result={'deleted':True}))+'\n').encode())
                await child.stdin.drain()
            await asyncio.wait_for(child.wait(),25)
            error=(await stderr).decode('utf8',errors='replace')
            self.assertEqual(child.returncode,0,(done or{},error[-6000:]))
            self.assertEqual(done['status'],'passed',done.get('error'))
            self.assertEqual(done['factoryValues'],['6','7','7'])
            self.assertTrue(done['deletedSourceUnknown']and done['revokedNoRpc'])
            closed=done['closedFactory'];self.assertTrue(closed['closed'])
            self.assertEqual(closed['revision'],2)
            self.assertFalse(closed['production_installed'])
            self.assertEqual(await self.db.fetchval('SELECT count(*) FROM documents WHERE bank_id=$1',self.bank),1)
            self.assertEqual(await self.db.fetchval('SELECT count(*) FROM memory_units WHERE bank_id=$1',self.bank),1)
            self.evidence.append(dict(stage='explicit-isolated-dsh-factory',scenario='M017',
                sdk=True,project_worker=True,real_engine=True,trusted_mapping='host-fixed-claim-model-reviewed-fact' if self.automatic else 'host-explicit-finite-list',
                source_review=closed['source_review'],values=done['factoryValues'],source_deleted_unknown=True,revoked_no_rpc=True,
                factory_closed=True,production_installed=False,providers='scripted',real_model_calls=0))
        finally:
            if child.returncode is None:child.kill();await child.communicate()

    async def test_M017_M020_explicit_factory_real_sdk_source_mapping_and_removal(self):
        self.automatic=False
        await self._exercise_factory()
    async def test_M017_M020_automatic_review_real_sdk_source_mapping_and_removal(self):
        self.automatic=True
        await self._exercise_factory()


def load_tests(loader,tests,pattern):
    return unittest.TestSuite(IsolatedFactoryPG(name)for name in vars(IsolatedFactoryPG)if name.startswith('test_'))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in('pg-bin','package','dsh-sdk-root'):parser.add_argument('--'+name,type=Path,required=True)
    args=parser.parse_args();IsolatedFactoryPG.package=args.package;IsolatedFactoryPG.sdk=args.dsh_sdk_root
    sys.argv=[sys.argv[0],'--pg-bin',str(args.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(IsolatedFactoryPG,__doc__,metadata=True)
