"""Actual dedicated maintenance RPC and SDK reads on disposable PostgreSQL."""
import argparse,asyncio,json,os,subprocess,sys,unittest
from dataclasses import asdict
from pathlib import Path
from uuid import uuid4
from .pg_reprocess import Reprocess
from memory_guard import Claim,Ledger,Scope
from memory_guard.hindsight import HindsightSources,SourceSpec
from memory_guard.pages import Pages
TEST_SOCKET_OPTIONS={k:v for k,v in os.environ.items() if k in ('MEMORY_GUARD_TEST_SOCKETPAIR','MEMORY_GUARD_TEST_SOCKETPAIR_HELPER')}

class MaintenancePG(Reprocess):
    client='dsh';evidence=[];package=sdk=None
    async def test_M017_M084_dedicated_maintenance_step_and_current_sdk_read(self):
        root=self.database[0].parent/'maintenance-sdk';root.mkdir()
        ledger_home=root/'ledger-home';ledger_home.mkdir()
        ledger=Ledger(ledger_home,self.scope,create=True);pages=Pages(ledger)
        claim=Claim('driver','version');self.script.lines.extend(['driver / version = 6','driver / version = 7'])
        async def retain(value,document,revision):
            line='driver / version = '+value
            [[fact]]=await self.engine.retain_batch_async(self.bank,[dict(content=line,document_id=document,
                metadata=dict(client='dsh',project=self.bank,revision=revision))],request_context=self.request)
            spec=SourceSpec(self.scope,self.bank,claim,value,document,revision,fact)
            result=await self.sources.resolve(spec);self.assertEqual(result['status'],'verified')
            return spec,result
        old,old_checked=await retain('6','maintenance-original6','r1')
        ledger.record(event_id='initial6',**old_checked['record'])
        page=str(uuid4());pages.register(page,[claim])
        await self.engine.create_mental_model(self.bank,'版本进度','driver version','driver / version = 6',
            mental_model_id=page,max_tokens=8,request_context=self.request)
        current,current_checked=await retain('7','maintenance-correction7','r2')
        ledger.record(event_id='correction7',action='correct',expected=ledger.revision,**current_checked['record'])
        self.assertEqual(ledger.resolve(claim)['value'],'7');self.assertFalse(pages.progress('correction7')['pages_verified'])
        settings=root/'settings.json';settings.write_text(json.dumps(self.database[1]),encoding='utf8')
        manifest=root/'pages.json';manifest.write_text(json.dumps([dict(page_id=page,name='版本进度',sources=[asdict(current)])],ensure_ascii=False),encoding='utf8')
        config=root/'startup.json';config.write_text(json.dumps(dict(python=sys.executable,settings_file=str(settings),
            ledger_home=str(ledger_home),manifest_file=str(manifest),progress_event='correction7',page_id=page),ensure_ascii=False),encoding='utf8')
        repo=Path(__file__).resolve().parents[1]
        env={k:v for k,v in os.environ.items()if k.upper()in('PATH','PATHEXT','SYSTEMROOT','WINDIR','COMSPEC','TEMP','TMP','MEMORY_GUARD_TEST_SOCKETPAIR','MEMORY_GUARD_TEST_SOCKETPAIR_HELPER')}
        env.update(TEST_SOCKET_OPTIONS)
        command=['node',str(repo/'tests_guard/dsh_maintenance_sdk.mjs'),str(root),str(self.package),str(self.sdk),str(repo),self.bank,str(config)]
        child=await asyncio.create_subprocess_exec(*command,cwd=repo,env=env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:out,error=await asyncio.wait_for(child.communicate(),180)
        finally:
            if child.returncode is None:child.kill();await child.wait()
        (root/'node-out.log').write_bytes(out);(root/'node-error.log').write_bytes(error)
        if child.returncode:
            debug=[str(p.relative_to(root))+'\n'+p.read_text(encoding='utf8') for name in ('startup-error.txt','worker-trace.txt') for p in root.rglob(name)]
            if (root/'receipt.json').is_file():
                failed=json.loads((root/'receipt.json').read_text(encoding='utf8'))
                debug.append(json.dumps(dict(contexts=[dict(requestId=r['requestId'],context=r['currentContext'],messages=r['messages'])for r in failed['inputs']],step=failed.get('step')),ensure_ascii=False))
            self.assertEqual(child.returncode,0,error.decode(errors='replace')[-6000:]+out.decode(errors='replace')[-3000:]+'\n'.join(debug))
        result=json.loads((root/'receipt.json').read_text(encoding='utf8'));self.assertEqual(result['status'],'passed')
        model=await self.engine.get_mental_model(self.bank,page,detail='full',request_context=self.request)
        self.assertEqual(model['content'].strip(),'driver / version = 7')
        saved=await self.db.fetch('SELECT id,name,content FROM mental_models WHERE bank_id=$1',self.bank)
        self.assertEqual(len(saved),1);self.assertEqual(str(saved[0]['id']),page)
        self.assertEqual(saved[0]['content'].strip(),'driver / version = 7')
        self.assertEqual(saved[0]['name'],'版本进度')
        ordinary=await self.db.fetch('SELECT id,original_text FROM documents WHERE bank_id=$1 AND original_text=$2',self.bank,'driver / version = 6')
        self.assertEqual(len(ordinary),3)
        self.assertTrue(any(row['id']!='maintenance-original6' for row in ordinary))
        self.assertTrue(pages.progress('correction7')['pages_verified'])
        with ledger.connect()as db:
            usage=[dict(row)for row in db.execute('SELECT day,job,tokens,settled FROM usage ORDER BY day,job')]
            self.assertEqual(len(usage),1);self.assertEqual(usage[0]['tokens'],5);self.assertEqual(usage[0]['settled'],1)
        self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'),'on')
        self.evidence.append(dict(stage='dedicated-maintenance-sdk',scenario='M084',actual_sdk=True,actual_private_worker=True,
            actual_pg=True,independent_read_engine=True,independent_sql=True,provider='scripted',real_model_calls=0,
            source_setup='trusted synthetic original6 and correction7, real retain and source resolve',receipt=result,usage=usage,formal_desktop=False))

def load_tests(loader,tests,pattern):
    return unittest.TestSuite([MaintenancePG('test_M017_M084_dedicated_maintenance_step_and_current_sdk_read')])
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in('pg-bin','package','dsh-sdk-root'):p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args();MaintenancePG.package=a.package.resolve(strict=True);MaintenancePG.sdk=a.dsh_sdk_root.resolve(strict=True)
    sys.argv=[sys.argv[0],'--pg-bin',str(a.pg_bin)]
    from .pg_fixture import run_isolated
    run_isolated(MaintenancePG,__doc__,metadata=True)
