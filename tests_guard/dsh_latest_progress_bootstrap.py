"""Test startup calls the actual optional factory, with no ledger seed."""
import json,os,sys
from pathlib import Path
from types import SimpleNamespace
async def create_worker(runtime):
 repository=Path(runtime.options['repository']).resolve(strict=True)
 sys.path.insert(0,str(repository))
 os.environ.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei',HINDSIGHT_API_RERANKER_PROVIDER='rrf',
  HINDSIGHT_API_MIGRATION_CONCURRENCY='1',HINDSIGHT_API_MIGRATION_ISOLATION='false',HINDSIGHT_API_ENABLE_AUTO_CONSOLIDATION='false',
  HINDSIGHT_API_LLM_MAX_RETRIES='0',HINDSIGHT_API_ENABLE_TEMPORAL_RETRIEVAL='false',HINDSIGHT_API_ENABLE_GRAPH_RETRIEVAL='false',
  HINDSIGHT_API_LLM_TRACE_DETAIL='metadata',PYTHON_DOTENV_DISABLED='1',HF_HUB_OFFLINE='1',TRANSFORMERS_OFFLINE='1')
 from memory_guard.isolated_dsh_intent_factory import create_worker as compose
 from memory_guard.ledger import Claim
 from memory_guard_worker import WorkerBindings
 repository=Path(runtime.options['repository']).resolve(strict=True)
 dependency=repository/'tests_guard/dsh_latest_progress_dependencies.py'
 owned=SimpleNamespace(binding=runtime.binding,permissions=runtime.permissions,options=dict(
  root=runtime.options['root'],gateway_home=runtime.options['gateway_home'],engine_factory=str(dependency),
  engine_options={'settings':runtime.options['settings']},intent_factory=str(dependency),intent_options={'diagnostic_count_file':str(Path(runtime.options['root'])/'intent-model-count.txt')},
  claim=dict(subject='driver',attribute='version'),reviewer_version='scripted-factory1',rules_version='scripted-factory-rules1',branch='',progress_query='查看当前更正进度'))
 bindings=await compose(owned)
 ledger=bindings.storage.ledger
 if ledger.revision!=0:raise AssertionError('factory must not seed the ledger')
 from memory_guard.pages import Pages
 Pages(ledger).register('fixed-local-page',[Claim('driver','version')])
 state=sys.modules['_intent_factory_fixture_state'];trace=[];dispatch=bindings.storage.dispatch
 async def traced(operation,payload,*,recheck):
  if operation=='status':await state.engine._llm_recorder.flush()
  result=await dispatch(operation,payload,recheck=recheck)
  trace.append(dict(operation=operation,status=result.get('status'),document_id=result.get('document_id'),trace_mode=result.get('trace_mode')))
  return result
 bindings.storage.dispatch=traced
 async def close():
  root=Path(runtime.options['root']);current=ledger.resolve(Claim('driver','version'))
  with ledger.connect()as db:events=[dict(row)for row in db.execute('SELECT * FROM events ORDER BY rev')]
  await bindings.close()
  result=dict(pid=os.getpid(),parent_pid=os.getppid(),engine_type=type(state.engine).__name__,initial_revision=0,
   ledger_revision=ledger.revision,current=current,reviews=state.reviews,events=events,storage_trace=trace,
   extraction_calls=state.script.calls,providers='scripted',real_model_calls=0,factory_binding=json.loads((root/'intent-factory-binding.json').read_text()),
   factory_close=json.loads((root/'intent-factory-close.json').read_text()))
  (root/'engine-result.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf8');(root/'worker-closed').write_text('closed')
 return WorkerBindings(bindings.storage,create_reads=bindings.create_reads,close=close)
