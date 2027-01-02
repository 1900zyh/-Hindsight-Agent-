"""Explicit synthetic engine and intent factories for the isolated SDK fixture."""
import asyncio,json,os,re,sys
from types import SimpleNamespace

async def create_engine(options):
 from tests_guard.pg_fixture import restrict_network
 from tests_guard.pg_reprocess import FixtureReplies,FixtureVectors
 from hindsight_api.engine.cross_encoder import RRFPassthroughCrossEncoder
 from hindsight_api.engine.memory_engine import MemoryEngine
 from hindsight_api.engine.task_backend import SyncTaskBackend
 settings=options['settings'];restrict_network(settings['port'])
 engine=MemoryEngine(db_url='postgresql://{user}:{password}@{host}:{port}/{database}'.format(**settings),
  memory_llm_provider='none',skip_llm_verification=True,cross_encoder=RRFPassthroughCrossEncoder(),embeddings=FixtureVectors(),
  task_backend=SyncTaskBackend(),query_analyzer=SimpleNamespace(load=lambda:None),pool_min_size=1,pool_max_size=3)
 script=FixtureReplies();script.lines=['driver / version = 6','之前driver版本记错了，正确是7。','之前driver版本记错了，正确是8。']
 engine._llm_config=engine._retain_llm_config=engine._consolidation_llm_config=script
 try:await engine.initialize()
 except BaseException:await engine.close();raise
 sys.modules['_intent_factory_fixture_state']=SimpleNamespace(engine=engine,script=script,reviews=[])
 return engine

async def create_reviewer(ledger,claim,options,*,reviewer_version,rules_version,is_authorized):
 from memory_guard.correction_intent import CorrectionIntentReviewer
 state=sys.modules['_intent_factory_fixture_state']
 async def model(request):
  state.reviews.append(dict(original=request['original'],claim=request['claim']))
  value=re.search(r'(?:正确是|version = )([0-9]+)',request['original'])
  if value is None:raise ValueError('synthetic utterance unavailable')
  await asyncio.sleep(0)
  from pathlib import Path
  Path(options['diagnostic_count_file']).write_text(str(len(state.reviews)),encoding='utf8')
  return dict(intent='correction'if'记错'in request['original']else'assertion',currentness='current',value_quote=value.group(1))
 return CorrectionIntentReviewer(ledger,claim,model,reviewer_version=reviewer_version,rules_version=rules_version,is_authorized=is_authorized)
