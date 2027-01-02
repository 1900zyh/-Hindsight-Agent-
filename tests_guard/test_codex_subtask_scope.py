"""Explicit technical subtask boundaries, no CLI, service or model calls."""
from copy import deepcopy
from http.client import HTTPMessage
import json,unittest
from uuid import UUID
from memory_guard.codex_input import CodexThread,receipt
from memory_guard.codex_subtask_scope import CodexSubtaskScope,TechnicalSubtask,TechnicalStartup,RETURN_UNAVAILABLE,digest
from tests_guard.test_codex_input import message,headers_for

class TechnicalScopeTests(unittest.TestCase):
 def setUp(self):
  self.thread,self.turn,self.child,self.child_turn=[str(UUID(int=i))for i in(41,42,43,44)]
  self.allowed=True;self.parent=CodexThread('work',receipt('scope'));self.marker=self.parent.begin('parent personal source')
  self.parent_body=dict(store=False,input=[message('user','parent personal source',id='parent-user'),message('developer',self.marker)])
  self.parent.prepare(self.parent_body,headers_for(self.thread,self.turn),dict(thread=self.thread,turn=self.turn,binding=receipt('scope'),cwdDigest=receipt('work'),promptDigest=receipt('parent personal source')),lambda q,b:None)
  self.task=TechnicalSubtask('t','Explicit arithmetic task',json.dumps(dict(task_id='t',result=7)))
  self.startup_message=message('developer','trusted static harness')
  self.startup=TechnicalStartup('fixture',(digest(self.startup_message),))
  self.host=CodexSubtaskScope(self.parent,self.task,startup=self.startup,is_current=lambda:self.allowed)
  self.host.parent_request(self.parent_body)
  self.spawn=dict(id='response-spawn',status='completed',output=[dict(type='function_call',id='function-spawn',call_id='spawn',name='spawn_agent',namespace='multi_agent_v1',arguments=json.dumps(dict(message=self.task.prompt,fork_context=False)))])
  self.hook=dict(agent_id=self.child,agent_type='default',session_id=self.thread,turn_id=self.child_turn,hook_event_name='UserPromptSubmit',prompt=self.task.prompt)
  self.meta=dict(session_id=self.thread,thread_id=self.child,turn_id=self.child_turn,root_turn_id=self.turn,parent_thread_id=self.thread,parent_turn_id=self.turn,thread_source='subagent',subagent_kind='thread_spawn',history_initialization='new')
  self.body=dict(model='fixture',stream=True,store=False,input=[self.startup_message,message('user',self.task.prompt,id='child-task')])
 def headers(self):
  h=HTTPMessage();h['session-id']=self.thread;h['thread-id']=self.child;h['x-codex-turn-metadata']=json.dumps(self.meta);return h
 def bind(self):
  self.host.parent_response(self.spawn);self.host.child_request(self.body,self.headers(),self.hook)
 def result(self):return dict(id='response-result',status='completed',output=[dict(type='message',role='assistant',id='child-output',status='completed',content=[dict(type='output_text',text=self.task.result_json,annotations=[])])])
 def wait(self):return dict(id='response-wait',status='completed',output=[dict(type='function_call',id='function-wait',call_id='wait',name='wait_agent',namespace='multi_agent_v1',arguments=json.dumps(dict(targets=[self.child],timeout_ms=10000)))])
 def test_exact_fresh_subtask_and_bound_terminal_return_preserve_input(self):
  old=deepcopy(self.body);self.bind();self.assertEqual(self.body,old)
  result=self.result();forwarded=self.host.child_response(result,agent=self.child);self.assertEqual(json.loads(forwarded['output'][0]['content'][0]['text']),json.loads(self.task.result_json));self.assertNotEqual(forwarded['id'],result['id'])
  self.host.parent_response(self.wait())
  output=dict(type='function_call_output',call_id='wait',output=json.dumps(dict(status={self.child:dict(completed=self.task.result_json)},timed_out=False)))
  self.host.parent_request(dict(input=[output]));self.assertTrue(self.host.completed)
 def test_explicit_task_and_result_registration_are_required(self):
  for values in [('t','','{}'),('t','task','{"task_id":"other"}'),('t','task','{"task_id":"t","task_id":"t"}')]:
   with self.subTest(values=values),self.assertRaises((PermissionError,ValueError)):TechnicalSubtask(*values)
 def test_fork_unknown_structured_input_and_changed_prompt_are_refused_before_spawn(self):
  for args in (dict(message=self.task.prompt,fork_context=True),dict(message=self.task.prompt,fork_context=0),dict(message='other'),dict(message=self.task.prompt,model='other'),dict(items=[dict(type='text',text=self.task.prompt)])):
   value=deepcopy(self.spawn);value['output'][0]['arguments']=json.dumps(args)
   with self.subTest(args=args),self.assertRaises(PermissionError):self.host.parent_response(value)
  self.assertIsNone(self.host.proposal)
 def test_duplicate_arguments_extra_tool_fields_and_multi_output_are_refused(self):
  variants=[];v=deepcopy(self.spawn);v['output'][0]['arguments']='{"message":"x","message":"y"}';variants.append(v)
  v=deepcopy(self.spawn);v['output'][0]['personal']='private';variants.append(v)
  v=deepcopy(self.spawn);v['output'].append(deepcopy(v['output'][0]));variants.append(v)
  for v in variants:
   with self.assertRaises((PermissionError,ValueError)):self.host.parent_response(v)
 def test_only_one_current_spawn_is_allowed(self):
  self.host.parent_response(self.spawn)
  with self.assertRaises(PermissionError):self.host.parent_response(self.spawn)
 def test_child_lineage_header_duplicates_and_warm_fork_are_refused(self):
  self.host.parent_response(self.spawn)
  for key in self.meta:
   meta=deepcopy(self.meta);meta[key]='foreign';h=self.headers();h.replace_header('x-codex-turn-metadata',json.dumps(meta))
   with self.subTest(key=key),self.assertRaises(PermissionError):self.host.child_request(self.body,h,self.hook)
  for name in('session-id','thread-id','x-codex-turn-metadata'):
   h=self.headers();h[name]=h[name]
   with self.assertRaises(PermissionError):self.host.child_request(self.body,h,self.hook)
 def test_inherited_parent_user_and_tool_history_are_refused_without_deletion(self):
  self.host.parent_response(self.spawn)
  for item in(self.parent_body['input'][0],dict(type='function_call',name='exec_command',arguments='{}')):
   body=deepcopy(self.body);body['input'].insert(0,deepcopy(item));before=deepcopy(body)
   with self.assertRaises(PermissionError):self.host.child_request(body,self.headers(),self.hook)
   self.assertEqual(body,before)
 def test_extra_personal_field_changed_value_and_boolean_return_are_refused(self):
  self.bind()
  for result in(dict(task_id='t',result=7,personal='private'),dict(task_id='t',result=True),dict(task_id='t',result=6),dict(task_id='t',result=7.0)):
   response=self.result();response['output'][0]['content'][0]['text']=json.dumps(result)
   with self.subTest(result=result),self.assertRaises(PermissionError):self.host.child_response(response,agent=self.child)
  self.assertIsNone(self.host.result)
 def test_return_extra_envelopes_annotations_and_tool_output_are_refused(self):
  self.bind();variants=[]
  v=self.result();v['personal']='private';variants.append(v)
  v=self.result();v['output'][0]['personal']='private';variants.append(v)
  v=self.result();v['output'][0]['content'][0]['personal']='private';variants.append(v)
  v=self.result();v['output'][0]['content'][0]['annotations']=[dict(text='private')];variants.append(v)
  v=self.result();v['output'][0]['type']='function_call';variants.append(v)
  for v in variants:
   with self.assertRaises(PermissionError):self.host.child_response(v,agent=self.child)
 def test_wait_targets_timeouts_and_return_payloads_are_bound(self):
  self.bind();self.host.child_response(self.result(),agent=self.child)
  for args in(dict(targets=['other'],timeout_ms=10000),dict(targets=[self.child],timeout_ms=True),dict(targets=[self.child],timeout_ms=1)):
   v=self.wait();v['output'][0]['arguments']=json.dumps(args)
   with self.assertRaises(PermissionError):self.host.parent_response(v)
  self.host.parent_response(self.wait())
  for status in(dict(completed='{"task_id":"t","result":7,"personal":"private"}'),dict(errored='arbitrary failure')):
   with self.assertRaises(PermissionError):self.host.parent_request(dict(input=[dict(type='function_call_output',call_id='wait',output=json.dumps(dict(status={self.child:status},timed_out=False)))]))
 def test_transport_refusal_stays_owned_failure_and_cannot_approve_late_data(self):
  self.bind();self.host.block_return(agent=self.child)
  with self.assertRaises(PermissionError):self.host.child_response(self.result(),agent=self.child)
  self.host.parent_response(self.wait())
  self.host.parent_request(dict(input=[dict(type='function_call_output',call_id='wait',output=json.dumps(dict(status={self.child:dict(errored=RETURN_UNAVAILABLE)},timed_out=False)))]))
  self.assertTrue(self.host.completed);self.assertIsNone(self.host.result)
 def test_revocation_parent_end_and_same_scope_replacement_block_delivery(self):
  self.bind();self.allowed=False
  with self.assertRaises(PermissionError):self.host.child_response(self.result(),agent=self.child)
  self.allowed=True
  with self.assertRaises(PermissionError):self.host.child_response(self.result(),agent=self.child)
 def test_callback_mutation_of_response_is_rejected(self):
  self.bind();response=self.result()
  def policy():response['output'][0]['content'][0]['text']='changed';return True
  self.host.policy=policy
  with self.assertRaises((PermissionError,ValueError)):self.host.child_response(response,agent=self.child)
 def test_parent_finished_and_task_replaced_require_new_host(self):
  self.bind();self.parent.finish()
  with self.assertRaises(PermissionError):self.host.child_response(self.result(),agent=self.child)
 def test_extra_user_assistant_opaque_and_reidentified_parent_text_are_refused(self):
  self.host.parent_response(self.spawn)
  for item in(message('user','private',id='new'),message('assistant','private'),dict(type='opaque',payload='private'),message('user','parent personal source',id='renamed')):
   body=deepcopy(self.body);body['input'].insert(-1,item)
   with self.subTest(item=item),self.assertRaises(PermissionError):self.host.child_request(body,self.headers(),self.hook)
 def test_only_preapproved_startup_and_closed_top_level_are_accepted(self):
  self.host.parent_response(self.spawn)
  body=deepcopy(self.body);body['input'][0]['content'][0]['text']='private startup'
  with self.assertRaises(PermissionError):self.host.child_request(body,self.headers(),self.hook)
  body=deepcopy(self.body);body['instructions']='private'
  with self.assertRaises(PermissionError):self.host.child_request(body,self.headers(),self.hook)
  body=deepcopy(self.body);body.update(tools=[dict(description='private tool')],client_metadata=dict(private='private'),prompt_cache_key='private')
  prepared=self.host.child_request(body,self.headers(),self.hook)
  self.assertNotIn('private',json.dumps(prepared));self.assertEqual(prepared['tools'],[])
 def test_overlong_json_whitespace_is_rejected_before_forward(self):
  self.bind();response=self.result();response['output'][0]['content'][0]['text']=' '*1000000+self.task.result_json
  with self.assertRaises(PermissionError):self.host.child_response(response,agent=self.child)
 def test_source_response_identifiers_never_reach_forwarded_result(self):
  self.bind();response=self.result();response['id']='private-response-id';response['output'][0]['id']='private-message-id'
  forwarded=self.host.child_response(response,agent=self.child);self.assertNotIn('private',json.dumps(forwarded));self.assertTrue(forwarded['id'].startswith('resp_guard_'))
 def test_policy_error_or_async_return_latches_denial(self):
  self.bind()
  def error():raise OSError('uncertain')
  self.host.policy=error
  with self.assertRaises(OSError):self.host.child_response(self.result(),agent=self.child)
  self.host.policy=lambda:True
  with self.assertRaises(PermissionError):self.host.child_response(self.result(),agent=self.child)
 def test_async_policy_latches_denial(self):
  self.bind()
  async def policy():return True
  self.host.policy=policy
  with self.assertRaises(PermissionError):self.host.child_response(self.result(),agent=self.child)
  self.host.policy=lambda:True
  with self.assertRaises(PermissionError):self.host.child_response(self.result(),agent=self.child)

if __name__=='__main__':unittest.main(verbosity=2)
