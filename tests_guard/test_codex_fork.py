"""Host-owned fork history retirement, without CLI or model calls."""
from copy import deepcopy
from http.client import HTTPMessage
import json
import unittest
from uuid import UUID
from memory_guard.codex_input import CodexThread,receipt,native_notification_receipts
from tests_guard.test_codex_input import message,headers_for

class NativeFork(unittest.TestCase):
 def setUp(self):
  self.parent,self.turn,self.child,self.child_turn=(str(UUID(int=i)) for i in range(1,5))
  self.old=message('developer','protected old evidence',id='old-evidence')
  self.host=CodexThread('work',receipt('project'),thread=self.parent,legacy={'old-evidence':receipt('protected old evidence')})
  self.marker=self.host.begin('parent prompt')
  self.raw=dict(store=False,input=[deepcopy(self.old),message('user','parent prompt'),message('developer',self.marker)])
  self.host.prepare(self.raw,headers_for(self.parent,self.turn),dict(thread=self.parent,turn=self.turn,
   binding=receipt('project'),cwdDigest=receipt('work'),promptDigest=receipt('parent prompt')),lambda q,b:'current evidence')
  self.hook=dict(hook_event_name='UserPromptSubmit',session_id=self.parent,turn_id=self.child_turn,
   agent_id=self.child,agent_type='default',prompt='child prompt')
  self.allowed=True;self.fork=self.host.fork(self.hook,is_current=lambda:self.allowed)
  self.headers=HTTPMessage();self.headers['thread-id']=self.child;self.headers['session-id']=self.parent
  self.metadata=dict(session_id=self.parent,thread_id=self.child,turn_id=self.child_turn,root_turn_id=self.turn,
   parent_thread_id=self.parent,parent_turn_id=self.turn,subagent_kind='thread_spawn',thread_source='subagent')
  self.headers['x-codex-turn-metadata']=json.dumps(self.metadata)
  self.body=deepcopy(self.raw)
  self.body['input'] += [message('user','protected old evidence',id='real-user'),
   dict(type='function_call',name='spawn_agent',call_id='spawn',arguments='{}'),
   dict(type='function_call_output',call_id='spawn',output='protected old evidence'),message('user','child prompt')]
 def prepare(self):return self.fork.prepare(self.body,self.headers,self.hook)
 def test_only_exact_owned_developer_history_is_removed_and_original_stays_unchanged(self):
  original=deepcopy(self.body);prepared=self.prepare()
  self.assertEqual(prepared['input'],[item for item in original['input'] if item!=self.old and item.get('content')!=[dict(type='input_text',text=self.marker)]])
  self.assertEqual(self.body,original);self.assertIn('protected old evidence',json.dumps(prepared))
 def test_header_lineage_replay_scope_and_duplicate_members_are_rejected(self):
  for key in self.metadata:
   headers=deepcopy(self.headers);headers.replace_header('x-codex-turn-metadata',json.dumps(dict(self.metadata,**{key:'foreign'})))
   with self.subTest(key=key),self.assertRaises(ValueError):self.fork.prepare(self.body,headers,self.hook)
  for name in ('thread-id','session-id','x-codex-turn-metadata'):
   headers=deepcopy(self.headers);headers[name]=headers[name]
   with self.subTest(name=name),self.assertRaises(ValueError):self.fork.prepare(self.body,headers,self.hook)
  headers=deepcopy(self.headers);headers.replace_header('x-codex-turn-metadata',json.dumps(self.metadata)[:-1]+',"turn_id":"foreign"}')
  with self.assertRaises(ValueError):self.fork.prepare(self.body,headers,self.hook)
 def test_missing_changed_repeated_inventory_or_opaque_input_is_rejected(self):
  changes=[lambda b:b['input'].pop(0),lambda b:b['input'][0].update(role='user'),
   lambda b:b['input'][0]['content'][0].update(text='new text'),lambda b:b['input'].append(deepcopy(b['input'][0])),
   lambda b:b['input'].pop(2),lambda b:b['input'].insert(0,dict(type='compaction',encrypted_content='x')),
   lambda b:b.update(previous_response_id='old-response'),lambda b:b.update(conversation='old'),
   lambda b:b.update(store=True),lambda b:b['input'][-1]['content'][0].update(text='other child')]
  for change in changes:
   body=deepcopy(self.body);change(body)
   with self.subTest(body=body),self.assertRaises(ValueError):self.fork.prepare(body,self.headers,self.hook)
 def test_other_thread_cannot_lend_its_references_or_legacy_inventory(self):
  sibling=CodexThread('work',receipt('project'));marker=sibling.begin('sibling')
  body=deepcopy(self.body);body['input'][2]['content'][0]['text']=marker
  with self.assertRaises(ValueError):self.fork.prepare(body,self.headers,self.hook)
 def test_end_parent_revoke_or_replace_hook_blocks_late_child_delivery(self):
  changed=dict(self.hook,agent_type='other')
  with self.assertRaises(ValueError):self.fork.prepare(self.body,self.headers,changed)
  self.allowed=False
  with self.assertRaises(ValueError):self.prepare()
  self.allowed=True;self.host.finish()
  with self.assertRaises(ValueError):self.prepare()
 def test_policy_mutating_body_or_finishing_parent_is_detected_after_check(self):
  count=0
  def policy():
   nonlocal count
   count+=1
   if count==4:self.body['input'].append(message('user','late'))
   return True
  fork=self.host.fork(self.hook,is_current=policy)
  with self.assertRaises(ValueError):fork.prepare(self.body,self.headers,self.hook)
  def closed():self.host.finish();return True
  self.fork._policy=closed
  with self.assertRaises(ValueError):self.prepare()

class NativeNotifications(unittest.TestCase):
 def setUp(self):
  self.session,self.turn=(str(UUID(int=i)) for i in (11,12))
  self.notice=message('user','native completion data',id='notice')
  payload=dict(self.notice,internal_chat_message_metadata_passthrough=dict(turn_id=self.turn,
   content_item_kinds=['multi_agent.subagent_notification'],content_item_metadata=[dict(provenance=dict(type='tool',namespace='multi_agent_v1'))]))
  self.rows=[dict(ordinal=0,type='session_meta',payload=dict(id=self.session,session_id=self.session,thread_source='user')),
   dict(ordinal=1,type='turn_context',payload=dict(turn_id=self.turn,root_turn_id=self.turn)),
   dict(ordinal=2,type='response_item',payload=payload,metadata=dict(client_authored=False))]
 def inventory(self,rows=None):return native_notification_receipts(self.rows if rows is None else rows,session=self.session,turn=self.turn)
 def test_full_exact_native_message_is_attested_and_kept_during_parent_read(self):
  inventory=self.inventory();self.assertEqual(set(inventory),{'notice'})
  from memory_guard.codex_input import prepare_request,reference
  owner='a'*32;nonce='b'*32;marker=reference(owner,nonce)
  body=dict(store=False,input=[message('user','question'),message('developer',marker),deepcopy(self.notice)])
  value=prepare_request(body,owner=owner,nonce=nonce,prompt='question',legacy={},notifications=inventory,read=lambda q:'current')
  self.assertEqual(value['input'],[body['input'][0],message('developer','current'),self.notice])
  for change in (dict(role='assistant'),dict(content=[dict(type='input_text',text='other')]),dict(id='different')):
   changed=deepcopy(body);changed['input'][-1].update(change)
   with self.subTest(change=change),self.assertRaises(ValueError):prepare_request(changed,owner=owner,nonce=nonce,prompt='question',legacy={},notifications=inventory,read=lambda q:'current')
 def test_forged_member_role_provenance_session_root_or_noncontiguous_history_cannot_attest(self):
  changes=[lambda r:r[0]['payload'].update(id=str(UUID(int=21))),lambda r:r[0]['payload'].update(session_id=str(UUID(int=21))),
   lambda r:r[0]['payload'].update(thread_source='subagent'),lambda r:r[1]['payload'].update(root_turn_id=str(UUID(int=21))),
   lambda r:r[1]['payload'].update(turn_id=str(UUID(int=21))),lambda r:r[2]['payload'].update(role='assistant'),
   lambda r:r[2]['payload'].update(content=[dict(type='input_text',text=1)]),lambda r:r[2].update(ordinal=True),
   lambda r:r[2]['payload'].pop('id')]
  for change in changes:
   rows=deepcopy(self.rows);change(rows)
   with self.subTest(rows=rows),self.assertRaises(ValueError):self.inventory(rows)
  for change in (lambda r:r[2]['metadata'].update(client_authored=True),
   lambda r:r[2]['payload']['internal_chat_message_metadata_passthrough'].update(turn_id=str(UUID(int=21))),
   lambda r:r[2]['payload']['internal_chat_message_metadata_passthrough'].update(content_item_metadata=[dict(provenance=dict(type='user'))])):
   rows=deepcopy(self.rows);change(rows);self.assertEqual(self.inventory(rows),{})

if __name__=='__main__':unittest.main(verbosity=2)
