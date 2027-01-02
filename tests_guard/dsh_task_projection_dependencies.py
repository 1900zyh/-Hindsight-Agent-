"""Observe calls to the actual task host before its factory binding is pinned."""
import json,sys
from pathlib import Path

async def create_tasks(storage,options,*,is_authorized):
 from tests_guard.dsh_task_factory_dependencies import create_tasks as create
 from memory_guard.task_worker_permissions import TaskWorkerBindings
 original=await create(storage,options,is_authorized=is_authorized)
 state=sys.modules['_task_factory75_state'];host=original.host
 path=Path(options['root'])/'projection-calls.json'
 calls=dict(receive=[],view=0,probe=0,environment=0)
 def save():path.write_text(json.dumps(calls,ensure_ascii=False),encoding='utf8')
 receive,view,probe,environment=host.receive,host.view,host.probe,host.environment
 def received(event):
  calls['receive'].append(dict(event.__dict__));save();return receive(event)
 def viewed():calls['view']+=1;save();return view()
 def observed(run):calls['probe']+=1;save();return probe(run)
 def live():calls['environment']+=1;save();return environment()
 host.receive,host.view,host.probe,host.environment=received,viewed,observed,live
 inspect=state.inspect
 state.inspect=lambda:dict(inspect(),projectionCalls=json.loads(path.read_text(encoding='utf8')))
 save()
 return TaskWorkerBindings(host)
