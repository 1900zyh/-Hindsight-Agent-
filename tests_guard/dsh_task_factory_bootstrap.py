"""Actual product intent factory with optional trusted task composition."""
import asyncio,json,os,sys
from pathlib import Path
from types import SimpleNamespace
async def create_worker(runtime):
 repository=Path(runtime.options['repository']).resolve(strict=True);sys.path.insert(0,str(repository))
 os.environ.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei',HINDSIGHT_API_RERANKER_PROVIDER='rrf',
  HINDSIGHT_API_MIGRATION_CONCURRENCY='1',HINDSIGHT_API_MIGRATION_ISOLATION='false',HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false',
  HINDSIGHT_API_LLM_MAX_RETRIES='0',HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false',HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
  HINDSIGHT_API_LLM_TRACE_DETAIL='metadata',PYTHON_DOTENV_DISABLED='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
 from memory_guard.isolated_dsh_intent_factory import create_worker as compose
 from memory_guard_worker import WorkerBindings
 root=Path(runtime.options['root']);home=root/'gateway';home.mkdir(exist_ok=True)
 settings=json.loads(Path(runtime.options['settings_file']).read_text())
 options=dict(root=str(root),gateway_home=str(home),engine_factory=str(repository/'tests_guard/dsh_intent_factory_dependencies.py'),
  engine_options={'settings':settings},intent_factory=str(repository/'tests_guard/dsh_intent_factory_dependencies.py'),intent_options={},
  claim=dict(subject='driver',attribute='version'),reviewer_version='task-factory-intent1',rules_version='task-factory-rules1',branch='',
  task_factory=str(repository/('tests_guard/dsh_task_projection_dependencies.py'if runtime.options.get('projection_audit')else'tests_guard/dsh_task_factory_dependencies.py')),task_options=dict(root=str(root),store=runtime.options.get('task_store',str(root/'tasks.sqlite3')),session=runtime.options['session'],**({'observe_root':runtime.options['observe_root']}if 'observe_root'in runtime.options else{})))
 bindings=await compose(SimpleNamespace(binding=runtime.binding,permissions=runtime.permissions,options=options))
 state=sys.modules['_task_factory75_state'];dispatch=bindings.storage.dispatch
 async def diagnostics(operation,payload,*,recheck):
  if operation=='status'and set(payload)=={'diagnostic'}and payload['diagnostic']in('inspect','release-child'):
   async with runtime.task_serial:
    if payload['diagnostic']=='release-child':
     child=state.child();assert child is not None
     _,error=await asyncio.to_thread(child.communicate,'finish\n',timeout=5);assert child.returncode==0,error
    value=await asyncio.to_thread(state.inspect);await asyncio.to_thread(state.save);return value
  return await dispatch(operation,payload,recheck=recheck)
 bindings.storage.dispatch=diagnostics
 async def close():
  await bindings.close()
  (root/'composition-closed.json').write_text(json.dumps(dict(engine_closed=True,task_closed=state.host.closed,memory_revision=bindings.storage.ledger.revision,
   factory_close=json.loads((root/'intent-factory-close.json').read_text()),factory_binding=json.loads((root/'intent-factory-binding.json').read_text()))))
 return WorkerBindings(bindings.storage,create_reads=bindings.create_reads,close=close,tasks=bindings.tasks)
