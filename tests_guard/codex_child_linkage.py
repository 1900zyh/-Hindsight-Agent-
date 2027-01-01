"""Minimal native child provenance retained without model request bodies."""
import json

FIELDS=('hook_event_name','session_id','turn_id','agent_id','agent_type','source')
META=('session_id','thread_id','turn_id','root_turn_id','parent_thread_id','parent_turn_id','subagent_kind','thread_source')
def _unique(pairs):
    result={}
    for key,value in pairs:
        if key in result:raise ValueError('duplicate native metadata member')
        result[key]=value
    return result
def build_linkage(hooks,reads,requests):
    def source(row):return {key:row['input'][key] for key in FIELDS if key in row['input']}
    rows=[]
    for index,request in enumerate(requests):
        headers=[];metadata=None
        for name,value in request['headers']:
            if name.lower() in ('thread-id','session-id'):headers.append([name.lower(),value])
            elif name.lower()=='x-codex-turn-metadata':
                if metadata is not None:raise ValueError('duplicate turn metadata header')
                decoded=json.loads(value,object_pairs_hook=_unique)
                metadata={key:decoded[key] for key in META if key in decoded}
        calls=[]
        for item in request['body']['input']:
            if item.get('type')=='function_call' and item.get('name') in ('spawn_agent','wait_agent'):
                call={key:item[key] for key in ('type','call_id','name','namespace')}
                if item['name']=='wait_agent':call['targets']=json.loads(item['arguments'],object_pairs_hook=_unique)['targets']
                calls.append(call)
            elif item.get('type')=='function_call_output' and item.get('call_id') in ('call_spawn','call_wait'):
                value=json.loads(item['output'],object_pairs_hook=_unique)
                call={'type':'function_call_output','call_id':item['call_id']}
                if item['call_id']=='call_spawn':call['agent_id']=value['agent_id']
                else:
                    call['timed_out']=value['timed_out'];call['completed_agents']=[key for key,state in value['status'].items() if set(state)=={'completed'}]
                calls.append(call)
        rows.append(dict(index=index,headers=headers,metadata=metadata,calls=calls,
            evidence_marker_count=json.dumps(request['body']['input']).count('synthetic-guard-parent-evidence')))
    return dict(format='codex-child-linkage-v1',hooks=[source(row) for row in hooks],reads=[source(row) for row in reads],requests=rows)

def verify_linkage(linkage,*,expected_child_reads):
    assert linkage['format']=='codex-child-linkage-v1'
    hooks=linkage['hooks'];reads=linkage['reads'];requests=linkage['requests'];assert len(hooks)==3 and len(requests)==4
    child,=[row for row in hooks if 'agent_id' in row]
    assert child['agent_type']=='default' and child['hook_event_name']=='UserPromptSubmit'
    parent=child['session_id'];identifier=child['agent_id'];assert identifier!=parent
    parents=[row for row in hooks if 'agent_id' not in row];assert len(parents)==2
    assert {row['hook_event_name'] for row in parents}=={'SessionStart','UserPromptSubmit'} and all(row['session_id']==parent for row in parents)
    parent_prompt=next(row for row in parents if row['hook_event_name']=='UserPromptSubmit')
    assert sum('agent_id' in row for row in reads)==expected_child_reads
    assert sum('agent_id' not in row for row in reads)==2
    assert all(row in hooks for row in reads)
    child_requests=[];spawn_seen=False;wait_seen=False;spawn_indices=[];wait_indices=[]
    for index,request in enumerate(requests):
        assert request['index']==index
        def header(name):
            values=[value for key,value in request['headers'] if key==name];assert len(values)==1;return values[0]
        thread=header('thread-id');assert header('session-id')==parent and thread in (parent,identifier)
        meta=request['metadata'];assert meta['session_id']==parent and meta['thread_id']==thread and meta['root_turn_id']==parent_prompt['turn_id']
        if thread==identifier:
            child_requests.append(request)
            assert meta['turn_id']==child['turn_id'] and meta['parent_thread_id']==parent and meta['parent_turn_id']==parent_prompt['turn_id']
            assert meta['subagent_kind']=='thread_spawn' and meta['thread_source']=='subagent'
            assert request['evidence_marker_count']==expected_child_reads
        else:
            assert meta['turn_id']==parent_prompt['turn_id'] and meta['thread_source']=='user'
            assert not set(meta)&{'parent_thread_id','parent_turn_id','subagent_kind'}
        for call in request['calls']:
            assert thread==parent
            if call['type']=='function_call':
                assert call['namespace']=='multi_agent_v1'
                if call['name']=='spawn_agent':assert call['call_id']=='call_spawn'
                else:assert call['name']=='wait_agent' and call['call_id']=='call_wait' and call['targets']==[identifier]
            elif call['call_id']=='call_spawn':assert call['agent_id']==identifier;spawn_seen=True;spawn_indices.append(index)
            else:assert call['call_id']=='call_wait' and call['timed_out'] is False and call['completed_agents']==[identifier];wait_seen=True;wait_indices.append(index)
    assert len(child_requests)==1 and spawn_seen and wait_seen
    # Child dispatch can race the parent's next request after spawn returns.
    # A completed wait result must appear only after the child request.
    assert child_requests[0]['index']<min(wait_indices)
    return dict(parent_session_id=parent,child_agent_id=identifier,native_child_turn_id=child['turn_id'],
        child_requests=1,parent_reads=2,child_reads=expected_child_reads,child_evidence_markers=expected_child_reads,
        spawn_wait_chain_verified=True)
