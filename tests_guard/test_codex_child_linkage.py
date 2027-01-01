"""Pure synthetic native-linkage validation, no CLI, model, network or file log."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('codex_child_linkage',Path(__file__).with_name('codex_child_linkage.py'))
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

def fixture(count):
    parent,child,turn,childturn='parent-native','child-native','parent-turn','child-turn'
    hooks=[{'input':dict(hook_event_name='SessionStart',session_id=parent,source='startup',cwd='private-path')},
        {'input':dict(hook_event_name='UserPromptSubmit',session_id=parent,turn_id=turn,prompt='private-prompt')},
        {'input':dict(hook_event_name='UserPromptSubmit',session_id=parent,turn_id=childturn,agent_id=child,agent_type='default')}]
    reads=hooks if count else hooks[:2]
    spawn=dict(type='function_call',name='spawn_agent',namespace='multi_agent_v1',call_id='call_spawn',arguments='{"message":"private-text"}')
    spawned=dict(type='function_call_output',call_id='call_spawn',output=json.dumps(dict(agent_id=child,nickname='private-name')))
    wait=dict(type='function_call',name='wait_agent',namespace='multi_agent_v1',call_id='call_wait',arguments=json.dumps(dict(targets=[child],timeout_ms=10000)))
    waited=dict(type='function_call_output',call_id='call_wait',output=json.dumps(dict(status={child:dict(completed='private-output')},timed_out=False)))
    requests=[]
    for index in range(4):
        meta=dict(session_id=parent,thread_id=child if index==2 else parent,turn_id=childturn if index==2 else turn,root_turn_id=turn,
            thread_source='subagent' if index==2 else 'user',installation_id='private-installation')
        if index==2:meta.update(parent_thread_id=parent,parent_turn_id=turn,subagent_kind='thread_spawn')
        inputs=[] if index in (0,2) else [spawn,spawned] if index==1 else [spawn,spawned,wait,waited]
        if index!=2 or count:inputs=inputs+[dict(type='message',role='developer',content=[dict(type='input_text',text='synthetic-guard-parent-evidence')])]
        requests.append(dict(headers=[['thread-id',meta['thread_id']],['session-id',parent],['x-codex-turn-metadata',json.dumps(meta)]],body=dict(input=inputs)))
    return module.build_linkage(hooks,reads,requests)

class LinkageTests(unittest.TestCase):
    def test_two_arms_and_strict_output_allowlist(self):
        for count in (0,1):
            linkage=fixture(count)
            self.assertTrue(module.verify_linkage(linkage,expected_child_reads=count)['spawn_wait_chain_verified'])
            encoded=json.dumps(linkage)
            for private in ('private-path','private-prompt','private-text','private-name','private-output','private-installation'):
                self.assertNotIn(private,encoded)
    def test_foreign_hook_thread_parent_and_marker_rejected(self):
        changes=[lambda row:row['hooks'][2].__setitem__('agent_id','foreign'),
            lambda row:row['requests'][2]['headers'][0].__setitem__(1,'foreign'),
            lambda row:row['requests'][2]['metadata'].__setitem__('parent_turn_id','foreign'),
            lambda row:row['requests'][2].__setitem__('evidence_marker_count',1)]
        for change in changes:
            row=fixture(0);change(row)
            with self.assertRaises(AssertionError):module.verify_linkage(row,expected_child_reads=0)
    def test_duplicate_header_wait_target_and_result_rejected(self):
        changes=[lambda row:row['requests'][2]['headers'].append(['thread-id','child-native']),
            lambda row:row['requests'][3]['calls'][2].__setitem__('targets',['foreign']),
            lambda row:row['requests'][3]['calls'][3].__setitem__('timed_out',True),
            lambda row:row['requests'][3]['calls'][3].__setitem__('completed_agents',['foreign'])]
        for change in changes:
            row=fixture(0);change(row)
            with self.assertRaises(AssertionError):module.verify_linkage(row,expected_child_reads=0)
    def test_calls_cannot_move_into_child_input(self):
        row=fixture(0);row['requests'][2]['calls']=row['requests'][1]['calls'];row['requests'][1]['calls']=[]
        with self.assertRaises(AssertionError):module.verify_linkage(row,expected_child_reads=0)
    def test_wait_before_child_request_is_rejected(self):
        row=fixture(0);row['requests'][1]['calls']+=row['requests'][3]['calls'][2:];row['requests'][3]['calls']=row['requests'][3]['calls'][:2]
        with self.assertRaises(AssertionError):module.verify_linkage(row,expected_child_reads=0)
if __name__=='__main__':unittest.main(verbosity=2)
