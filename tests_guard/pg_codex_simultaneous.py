"""Actual simultaneous two-owner CLI fork experiment, scripted provider only."""
import argparse,asyncio,hashlib,importlib.util,json,sys,threading,time,unittest
from collections import Counter
from pathlib import Path
C=Path(__file__).resolve().parents[1];sys.path.insert(0,str(C))
p=argparse.ArgumentParser();p.add_argument('--pg-bin',required=True);p.add_argument('--codex-cli',required=True);p.add_argument('--package',required=True);p.add_argument('--output-root',required=True);p.add_argument('--expected-cli-version',required=True);p.add_argument('--expected-cli-sha256',required=True);p.add_argument('--repository',type=Path,default=C);a=p.parse_args();assert a.repository.resolve(strict=True)==C;OUT=Path(a.output_root);OUT.mkdir(exist_ok=True);assert not any(OUT.iterdir()),'new empty output directory required'
from tests_guard.pg_reprocess import Reprocess
from tests_guard.pg_fixture import run_isolated
from memory_guard.ledger import fingerprint

def save(path,data):
 with Path(path).open('x',encoding='utf8')as f:json.dump(data,f,ensure_ascii=False,indent=2)
def sha(p):return hashlib.sha256(Path(p).read_bytes()).hexdigest()
current={p.relative_to(C).as_posix():sha(p)for folder in('memory_guard','tests_guard')for p in(C/folder).rglob('*')if p.is_file()and p.suffix in('.py','.mjs','.json')and '__pycache__'not in p.parts}
save(OUT/'plan.json',dict(actual_sources=current,runner_sha256=sha(__file__),owners=['a','b'],values={'a':'7','b':'17'},primary_threads=2,native_children=4,barrier_phases=['before-delete','after-delete'],barrier_artificial_hold_seconds=0.05,synthetic=True,real_model_calls=0,formal_deployment=False,clock='shared Python time.monotonic_ns across server threads and IPC process events',scope='Two independently owned supervisors and banks share one real engine pool and its unique safe recorder. Separate readonly SQL connections.'))
mods={};argv=sys.argv[:]
for owner in('a','b'):
 root=OUT/owner;root.mkdir()
 sys.argv=[str(C/'tests_guard/codex_simultaneous_owner.py'),'--pg-bin',a.pg_bin,'--codex-cli',a.codex_cli,'--package',a.package,'--expected-cli-version',a.expected_cli_version,'--expected-cli-sha256',a.expected_cli_sha256,'--repository',str(C),'--output-root',str(root),'--owner',owner]
 spec=importlib.util.spec_from_file_location('tests_guard.simultaneous_'+owner,C/'tests_guard/codex_simultaneous_owner.py');m=importlib.util.module_from_spec(spec);sys.modules[spec.name]=m;spec.loader.exec_module(m);mods[owner]=m
sys.argv=[argv[0],'--pg-bin',a.pg_bin]
def project_item(item,marker):
 value={key:item[key]for key in('type','id','role','call_id','name','namespace')if key in item}
 value['digest']=fingerprint(item)
 if item.get('type')=='function_call'and item.get('namespace')=='multi_agent_v1':
  args=json.loads(item['arguments'])
  if item.get('name')=='spawn_agent':value['fork_context']=args['fork_context']
  elif item.get('name')=='wait_agent':value['targets']=args['targets']
 if item.get('type')=='function_call_output':
  if item.get('call_id','').startswith('spawn_'):value['spawned_agent_id']=json.loads(item['output'])['agent_id']
  elif item.get('call_id','').startswith('wait_'):
   out=json.loads(item['output']);value['timed_out']=out['timed_out']
   value['completed_agents']=[key for key,state in out['status'].items()if set(state)=={'completed'}]
 if item.get('role')=='developer'and len(item.get('content',[]))==1:
  text=item['content'][0].get('text','')
  if text.startswith('<memory-guard:codex:'):value['owned_reference']=text
 if item.get('role')=='user'and any(marker in part.get('text','')for part in item.get('content',[])):
  value['literal_user_preserved']=True
 return value


def project_boundary(row,marker):
 headers={k.lower():v for k,v in row['headers']};metadata=json.loads(headers['x-codex-turn-metadata'])
 return dict(child=row['child'],thread=row['thread'],deleted=row['deleted'],child_hook=row['child_hook'],
  metadata={key:metadata[key]for key in('session_id','thread_id','turn_id','root_turn_id','parent_thread_id',
   'parent_turn_id','subagent_kind','thread_source','history_initialization')if key in metadata},
  input_before=[project_item(item,marker)for item in row['raw']],
  input_after=[project_item(item,marker)for item in row['forwarded']],parent_evidence=row['evidence'])


class Simultaneous(Reprocess):
 evidence=[]
 async def test_M015_M017_M020_two_primary_processes_overlap_while_each_forks_twice(self):
  self.sides={'a':self}
  import asyncpg
  from types import SimpleNamespace
  from uuid import uuid4
  other_db=await asyncpg.connect(**self.database[1],server_settings={'default_transaction_read_only':'on'});self.addAsyncCleanup(other_db.close)
  self.assertEqual(await other_db.fetchval('SHOW transaction_read_only'),'on')
  self.assertEqual(await other_db.fetchval('SELECT current_database()'),await self.db.fetchval('SELECT current_database()'))
  other=SimpleNamespace(bank=str(uuid4()),engine=self.engine,db=other_db,script=self.script,request=self.request)
  self.sides['b']=other
  save(OUT/'engine-bindings.json',dict(engine_object_ids={o:id(s.engine)for o,s in self.sides.items()},bank_ids={o:s.bank for o,s in self.sides.items()},readonly_connections={o:dict(backend_pid=await s.db.fetchval('SELECT pg_backend_pid()'),readonly=await s.db.fetchval('SHOW transaction_read_only'),database=await s.db.fetchval('SELECT current_database()'))for o,s in self.sides.items()},provider_lines=['driver / version = 6','driver / version = 7','driver / version = 16','driver / version = 17']))
  barriers={phase:threading.Barrier(2)for phase in('before-delete','after-delete')};events=[];servers={}
  for owner,m in mods.items():
   server,thread=m.make_server();server.owner=owner;server.barriers=barriers;server.overlap_events=events;server.deleted_phase=False;servers[owner]=(server,thread)
  try:
   result=await asyncio.gather(*(mods[o].exercise(servers[o][0],self.sides[o])for o in('a','b')),return_exceptions=True)
  finally:
   for server,thread in servers.values():server.shutdown();thread.join();server.server_close()
  save(OUT/'overlap-events.json',events)
  failures=[dict(owner=o,type=type(r).__name__,detail=str(r))for o,r in zip(('a','b'),result)if isinstance(r,BaseException)]
  save(OUT/'execution-result.json',dict(failures=failures,server_errors={o:s.errors for o,(s,t)in servers.items()},barrier_broken={k:v.broken for k,v in barriers.items()}))
  self.assertEqual(failures,[]);self.assertTrue(all(not s.errors for s,t in servers.values()))
  primary=[];allchildren=[];owner_receipts=[]
  for owner,r in zip(('a','b'),result):
   rows=r['receipt']['summary']['boundaries'];children=[v for v in rows if v['child']];parents=[v for v in rows if not v['child']]
   ids={v['thread']for v in parents};self.assertEqual(len(ids),1);primary.extend(ids);self.assertEqual(len(children),2);allchildren.extend(v['thread']for v in children)
   expected='7'if owner=='a'else'17';foreign='17'if owner=='a'else'7';marker='owner-'+owner+'-private-marker';foreign_marker='owner-'+('b'if owner=='a'else'a')+'-private-marker'
   for row in rows:
    self.assertNotIn(foreign_marker,json.dumps(row['forwarded'],ensure_ascii=False))
    if row['child']:
     kept=[item for item in row['raw']if not(item.get('role')=='developer'and any(p.get('text','').startswith('<memory-guard:codex:')for p in item.get('content',[])))]
     self.assertEqual(kept,row['forwarded']);self.assertIsNone(row['evidence']);self.assertIn(marker,json.dumps(kept))
    else:
     facts=[json.loads(line)for line in row['evidence']['context'].splitlines()if line.startswith('{')];facts=[f for f in facts if f.get('对象')=='driver / version'];self.assertEqual(len(facts),1)
     if row['deleted']:self.assertEqual(facts[0]['状态'],'待核验');self.assertNotIn('值',facts[0])
     else:
      query_seen=any(marker in part.get('text','')for item in row['raw']if item.get('role')=='user'for part in item.get('content',[]))
      if query_seen:self.assertEqual(facts[0]['值'],expected)
      else:self.assertIn(facts[0]['值'],['6','7']if owner=='a'else['16','17'])
   save(OUT/(owner+'-chain.json'),dict(bank=self.sides[owner].bank,cli=r['cli'],boundaries=rows,hook_events=r['receipt']['hookEvents'],cli_events=r['receipt']['cliEvents'],sql_documents=r['sql_documents'],sql_units=r['sql_units'],operations=r['operations'],extraction_calls=r['extraction_calls']))
   snapshots=r['source_snapshots'];self.assertEqual([x['phase']for x in snapshots],['bound-current','deleted-current'])
   self.assertEqual([len(x['documents'])for x in snapshots],[2,1]);self.assertEqual([len(x['units'])for x in snapshots],[2,1])
   self.assertEqual(snapshots[0]['source_status'],'verified')
   self.assertEqual([x['bank']for x in snapshots],[self.sides[owner].bank]*2)
   self.assertNotIn(snapshots[0]['document'],[x['id']for x in snapshots[1]['documents']])
   self.assertNotIn(snapshots[0]['fact'],[x['id']for x in snapshots[1]['units']])
   for snap in snapshots:
    for doc in snap['documents']:
     metadata=json.loads(doc['metadata'])if isinstance(doc['metadata'],str)else doc['metadata']
     self.assertEqual(metadata['client'],'codex');self.assertEqual(metadata['project'],self.sides[owner].bank)
     self.assertTrue(metadata['revision'])
    self.assertEqual({x['document_id']for x in snap['units']},{x['id']for x in snap['documents']})
   counts=Counter(r['operations'])
   for op,count in(('begin-boundary',4),('finish-boundary',4),('process-start',4),('process-end',4),
    ('prepare',2),('qualify',2),('observe',2),('excluded',2),('transform',10),
    ('bind-retained-original',1),('delete-retained-original',1)):
    self.assertEqual(counts[op],count)
   receipt=r['receipt'];self.assertTrue(receipt['officialNodeEntries'])
   self.assertEqual(receipt['host']['pending'],0);self.assertTrue(receipt['host']['closed'])
   self.assertFalse(receipt['host']['recoveryRequired']);self.assertTrue(receipt['supervisor']['closed'])
   self.assertEqual([receipt['supervisor'][key]for key in('invocations','pending','connections')],[0,0,0])
   self.assertEqual(Counter(x['state']for x in receipt['host']['submissions']),Counter(stored=2,excluded=2))
   self.assertTrue(all(x['sessionId']in ids for x in receipt['host']['submissions']))
   self.assertEqual(Counter(x['operation']for x in receipt['rpc']),Counter(prepare=2,qualify=2,observe=2,excluded=2))
   self.assertTrue(all(not any(token in op.lower()for token in('preference','prefs'))for op in r['operations']))
   owner_receipts.append(dict(owner=owner,bank=self.sides[owner].bank,old='6'if owner=='a'else'16',current=expected,
    cli=r['cli'],ledger_revision=3,sql_snapshots=snapshots,
    operation_counts=dict(Counter(r['operations'])),storage_rpc=receipt['rpc'],
    host=receipt['host'],supervisor=receipt['supervisor'],official_node_entries=receipt['officialNodeEntries'],
    hook_events=[dict(event={k:v for k,v in h['event'].items()if k in('hook_event_name','session_id','turn_id','agent_id','agent_type','source')},
      status=h['result'].get('status'))for h in receipt['hookEvents']],
    request_records=[project_boundary(row,marker)for row in rows]))
  self.assertEqual(len(set(primary)),2);self.assertEqual(len(set(allchildren)),4)
  self.assertEqual(self.script.calls,['retain_extract_facts']*4)
  overlaps=[]
  for phase in barriers:
   enter=[e for e in events if e['event']=='http-barrier-enter'and e['phase']==phase];release=[e for e in events if e['event']=='http-barrier-release'and e['phase']==phase]
   self.assertEqual({e['owner']for e in enter},{'a','b'});self.assertEqual(len(enter),2);self.assertEqual(len(release),2)
   self.assertLess(max(e['at_ns']for e in enter),min(e['at_ns']for e in release));overlaps.append(dict(phase=phase,both_entered_before_either_released=True,shared_wait_overlap_ns=min(e['at_ns']for e in release)-max(e['at_ns']for e in enter),owners=[dict(owner=e['owner'],thread=e['thread'],turn=e['turn'])for e in enter]))
  for name,h in current.items():self.assertEqual(sha(C/name),h)
  save(OUT/'summary.json',dict(status='passed',primary_threads=primary,native_children=allchildren,overlaps=overlaps,actual_cli=True,actual_official_hooks=True,independent_sql=True,child_reads=0,child_storage_calls=0,banks=[s.bank for s in self.sides.values()],all_nonowned_child_messages_preserved=True,foreign_markers_in_forwarded=False,real_model_calls=0,formal_deployment=False))
  sql_bindings=[dict(owner=o,bank=side.bank,backend_pid=await side.db.fetchval('SELECT pg_backend_pid()'),
    readonly=await side.db.fetchval('SHOW transaction_read_only'))for o,side in self.sides.items()]
  self.assertEqual(len({row['backend_pid']for row in sql_bindings}),2)
  self.evidence.append(dict(stage='codex-simultaneous-real-engine',scenario='M015',synthetic=True,
   providers='scripted',real_model_calls=0,formal_deployment=False,actual_cli=True,
   official_node_hooks=True,private_ipc=True,real_engine=True,shared_engine=True,independent_sql=True,
   primary_threads=primary,native_children=allchildren,banks=[side.bank for side in self.sides.values()],
   sql_bindings=sql_bindings,owner_receipts=owner_receipts,overlap_events=events,overlaps=overlaps,
   extraction_calls=list(self.script.calls),child_reader_calls=0,child_storage_calls=0,
   preference_operations_observed=0,preference_policy='isolated fixture permits only fixed project submissions',
   all_nonowned_preserved=True,foreign_markers_in_forwarded=False,barrier_artificial_hold_seconds=0.05,
   source_files=current,source_digest=fingerprint(current),
   limitations=['Two owned supervisors share one engine pool. Independent services are not tested.',
    'Provider responses, extraction, vectors and owner permission are scripted.',
    'An explicit 50ms barrier hold establishes request overlap and provides no performance claim.']))

def load_tests(loader,tests,pattern):return unittest.TestSuite([Simultaneous('test_M015_M017_M020_two_primary_processes_overlap_while_each_forks_twice')])
if __name__=='__main__':run_isolated(Simultaneous,__doc__,metadata=True)
