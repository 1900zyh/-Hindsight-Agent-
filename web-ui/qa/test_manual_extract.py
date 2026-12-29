"""Manual extraction web patch with synthetic clients and private backends."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import manual_extract as fix

WORKER='''import importlib
class OperationError(Exception):pass
def _mutate(prefs,action,data):raise OperationError('invalid')
def process(owner,prefs,activity,data):
    if not isinstance(data,dict) or owner not in ('codex','dsh'):raise OperationError('invalid')
    action=data.get('action')
    if action in ('summary', 'list', 'sync'):
        if set(data)!={'action'}:raise OperationError('invalid')
    else:
        _mutate(prefs,action,data)
    if action in ('save', 'remove', 'sync') and prefs.pending_count():
        prefs.sync()
    result={'ok':True,'owner':owner}
    result['summary'] = activity.snapshot()
    return result
'''
API='''const pythonErrors={internal: 500,};
const readActions=new Set(['summary','list']);
function fields(body,...keys){return Object.keys(body).length===keys.length&&keys.every(k=>Object.hasOwn(body,k));}
function validBody(body){
 if (readActions.has(body.action) || body.action === 'sync') return fields(body, 'action');
 return false;
}
function handle(body,owner){
 const deny=(status,error)=>({status,error});
 if (!validBody(body)) return deny(400, 'invalid');
 return {status:200,mutating:!readActions.has(body.action)};
}
'''


class ManualPatchTests(unittest.TestCase):
    def test_api_accepts_only_exact_action_and_remains_a_mutation(self):
        data=fix.render_api(API.encode())
        js=data+b'''
if(!validBody({action:'extract'}))throw Error('action not accepted');
if(validBody({action:'extract',model:'another-model'}))throw Error('extra parameter');
if(handle({action:'extract'},'dsh').status!==400)throw Error('other owner');
if(handle({action:'extract'},'codex').mutating!==true)throw Error('not a mutation');
if(handle({action:'summary'},'codex').mutating!==false)throw Error('read changed');
'''
        subprocess.run(['node','-'],input=js,check=True,capture_output=True)
        self.assertEqual(fix.render_api(data),data)

    def test_worker_extract_action_and_summary_are_codex_only(self):
        namespace={}
        source=fix.render_worker(WORKER.encode())
        exec(source,namespace)
        manual=SimpleNamespace(request=Mock(),status=Mock(return_value={'state':'idle'}))
        namespace['importlib']=SimpleNamespace(import_module=Mock(return_value=manual))
        prefs=SimpleNamespace(__package__='synthetic',pending_count=lambda:0)
        activity=SimpleNamespace(snapshot=lambda:{'active':6})
        result=namespace['process']('codex',prefs,activity,{'action':'extract'})
        manual.request.assert_called_once_with()
        self.assertEqual(result['summary']['extraction'],{'state':'idle'})
        namespace['importlib'].import_module.reset_mock()
        namespace['process']('dsh',prefs,activity,{'action':'summary'})
        namespace['importlib'].import_module.assert_not_called()
        with self.assertRaises(namespace['OperationError']):
            namespace['process']('dsh',prefs,activity,{'action':'extract'})
        with self.assertRaises(namespace['OperationError']):
            namespace['process']('codex',prefs,activity,{'action':'extract','payload':'untrusted'})
        self.assertEqual(fix.render_worker(source),source)

    def test_worker_reports_paused_without_enabling_learning(self):
        namespace={};exec(fix.render_worker(WORKER.encode()),namespace)
        module=SimpleNamespace(request=Mock(side_effect=ValueError('paused')),status=Mock())
        namespace['importlib']=SimpleNamespace(import_module=lambda _:module)
        with self.assertRaisesRegex(namespace['OperationError'],'extraction_paused'):
            namespace['process']('codex',SimpleNamespace(__package__='fixture'),None,{'action':'extract'})

    def test_client_controls_are_mounted_in_both_views(self):
        base=fix.preference_events.OLD+'\nconst hsErrors = {};\nfunction hsValidSummary(raw){return true;}\n'
        anchors=["jsx('button',{className:'dsh-action',type:'button',onClick:refresh,children:'刷新状态'}),",
                 "button('refresh',busy==='list'?'刷新中…':'刷新',()=>request({action:'list'}),'','refresh',!!busy),"]
        for index,key in enumerate(fix.ASSETS):
            # The extra comma belongs to an enclosing JSX argument list.
            source=(base+'const ui=['+anchors[index]+'];').encode()
            result=fix.render_client(source,key)
            self.assertIn('开始提取',result.decode())
            self.assertIn('extraction_paused',result.decode())
            self.assertEqual(fix.render_client(result,key),result)

    def test_unknown_patch_anchors_fail_before_publication(self):
        for fn in (fix.render_api,fix.render_worker):
            with self.assertRaises(ValueError):fn(b'unknown content')


class ManualInstallTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state={'version':'1.4.1','scripts':{},'zh_ui':{'outputs':{}},'refresh_all':{'keep':True},'memory_dates':{'keep':True}}
        anchors=["jsx('button',{className:'dsh-action',type:'button',onClick:refresh,children:'刷新状态'}),",
                 "button('refresh',busy==='list'?'刷新中…':'刷新',()=>request({action:'list'}),'','refresh',!!busy),"]
        for i,key in enumerate(fix.ASSETS):
            data=(fix.preference_events.OLD+'\nconst hsErrors = {};\nfunction hsValidSummary(raw){return true;}\nconst ui=['+anchors[i]+'];').encode()
            digest=fix.sha(data);rel=fix.CHUNKS/(digest[:13]+'.js');self.put(rel,data)
            self.state['scripts'][key]={'file':rel.name,'sha256':digest}
            self.state['zh_ui']['outputs'][rel.as_posix()]=digest
            ref=fix.PACKAGE/'standalone/.next/server/app'/('ref'+str(i)+'.rsc')
            self.put(ref,rel.name.encode());self.state['zh_ui']['outputs'][ref.as_posix()]=fix.sha(rel.name.encode())
        host=fix.PACKAGE/'standalone/node_modules/next/dist/server/lib/start-server.js'
        self.put(host,b'fixture API mount')
        self.inventory={'owner':'hindsight-local-preferences-v3','host':fix.sha(b'fixture API mount'),'files':{}}
        for name,data in [('worker.py',WORKER.encode()),('local-api.cjs',API.encode()),('private-config.json',b'{"fixture":"opaque configuration"}')]:
            self.put(fix.PRIVATE/name,data);self.inventory['files'][name]=fix.sha(data)
        self.put(fix.PRIVATE/'install.json',(json.dumps(self.inventory,sort_keys=True,indent=2)+'\n').encode())
        self.put(fix.STATE,json.dumps(self.state).encode())

    def put(self,rel,data):
        path=self.root/rel;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)

    def test_apply_is_atomic_idempotent_and_preserves_other_patches_and_config(self):
        before=(self.root/fix.PRIVATE/'private-config.json').read_bytes()
        fix.install(self.root,fix.plan(self.root))
        self.assertEqual(fix.plan(self.root),{})
        self.assertEqual((self.root/fix.PRIVATE/'private-config.json').read_bytes(),before)
        state=json.loads((self.root/fix.STATE).read_bytes())
        self.assertEqual(state['refresh_all'],self.state['refresh_all'])
        self.assertEqual(state['memory_dates'],self.state['memory_dates'])
        for rel,digest in state['zh_ui']['outputs'].items():self.assertEqual(fix.sha((self.root/rel).read_bytes()),digest)
        inventory=json.loads((self.root/fix.PRIVATE/'install.json').read_bytes())
        for name,digest in inventory['files'].items():self.assertEqual(fix.sha((self.root/fix.PRIVATE/name).read_bytes()),digest)

    def test_concurrent_private_modification_is_preserved(self):
        changes=fix.plan(self.root)
        rel=fix.PRIVATE/'worker.py';self.put(rel,b'concurrent user changes')
        with self.assertRaises(ValueError):fix.install(self.root,changes)
        self.assertEqual((self.root/rel).read_bytes(),b'concurrent user changes')

    def test_updated_helper_replaces_existing_copy_and_cached_references(self):
        fix.install(self.root,fix.plan(self.root))
        state=json.loads((self.root/fix.STATE).read_bytes())
        old=state['scripts'][fix.ASSETS[0]]['file']
        rel=fix.PACKAGE/'standalone/.next/server/route-cache/home.html'
        self.put(rel,old.encode())
        # Simulate the installed v1 helper and retain its otherwise customized bundle.
        helper=(fix.ROOT/'manual_extract.js').read_text('utf8')
        from unittest.mock import patch
        original=Path.read_text
        def updated(path,*args,**kwargs):
            if path==fix.ROOT/'manual_extract.js':return helper.replace('等待任务重试','等待测试任务重试')
            return original(path,*args,**kwargs)
        with patch.object(Path,'read_text',updated):
            changes=fix.plan(self.root)
            self.assertIn(rel,changes)
            fix.install(self.root,changes)
            self.assertEqual(fix.plan(self.root),{})
        new=json.loads((self.root/fix.STATE).read_bytes())['scripts'][fix.ASSETS[0]]['file']
        self.assertNotEqual(old,new)
        self.assertEqual((self.root/rel).read_bytes(),new.encode())


if __name__=='__main__':unittest.main()
