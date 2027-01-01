"""Self-contained synthetic plain-text native rollout shapes for unit tests.

Every identifier and text is a fixed test value. The caller provides its own
working directory. No captured transcript, host instruction or local path is
loaded. CLI integration evidence is collected by a separate isolated suite.
"""
from copy import deepcopy


SESSION = '00000000-0000-4000-8000-000000000001'
TURNS = ('00000000-0000-4000-8000-000000000101',
         '00000000-0000-4000-8000-000000000102')
NATIVE_IDS = ('00000000-0000-4000-8000-000000000201',
              '00000000-0000-4000-8000-000000000202')
RETAINED_IDS = ('msg_00000000-0000-4000-8000-000000000301',
                'msg_00000000-0000-4000-8000-000000000302')
REVISIONS = ('retained_00000000-0000-4000-8000-000000000401',
             'retained_00000000-0000-4000-8000-000000000402')
PROMPTS = ('fixture-initial driver version is 6',
           'fixture-correction driver version is 7')


def synthetic_codex_rollout(cwd):
    """Return two detached complete snapshots with the reviewed event order."""
    if not isinstance(cwd, str) or not cwd:
        raise ValueError('provide the synthetic working directory')
    rows = []

    def add(kind, payload, **envelope):
        rows.append(dict(ordinal=len(rows), type=kind, payload=payload, **envelope))

    def started(index):
        turn = TURNS[index]
        add('event_msg', dict(type='task_started', turn_id=turn, root_turn_id=turn,
            turn_attribution=dict(turn_id=turn, root_turn_id=turn, turn_trigger='exec',
                                  parent_turn_id=None, initiating_agent_path=None)))

    def context(index):
        add('turn_context', dict(turn_id=TURNS[index], root_turn_id=TURNS[index], cwd=cwd))

    def retained(index):
        turn, identifier = TURNS[index], RETAINED_IDS[index]
        add('response_item', dict(type='message', id=identifier, role='user',
            content=[dict(type='input_text', text=PROMPTS[index])],
            internal_chat_message_metadata_passthrough=dict(turn_id=turn,
                content_item_kinds=['user.text'],
                content_item_metadata=[dict(provenance=dict(type='user'))])),
            metadata=dict(client_authored=False, retained_source=dict(complete=True,
                id=dict(message_id=identifier, turn_id=turn, role='user'),
                revision=REVISIONS[index])))

    def consumed(index):
        add('event_msg', dict(type='item_completed', thread_id=SESSION, turn_id=TURNS[index],
            started_at_ms=10 + index * 20, completed_at_ms=11 + index * 20,
            item=dict(type='UserMessage', id=NATIVE_IDS[index],
                      content=[dict(type='text', text=PROMPTS[index], text_elements=[])])))

    def completed(index):
        add('event_msg', dict(type='task_complete', turn_id=TURNS[index], root_turn_id=TURNS[index]))

    add('session_meta', dict(id=SESSION, session_id=SESSION, cwd=cwd, source='exec', thread_source='user'))
    started(0)
    add('event_msg', dict(type='thread_settings_applied'))
    add('response_item', dict(type='message', role='user',
        content=[dict(type='input_text', text='synthetic environment context')],
        internal_chat_message_metadata_passthrough=dict(turn_id=TURNS[0],
            content_item_kinds=['environments.environment_context'],
            content_item_metadata=[dict(provenance=dict(type='harness', hook=False))])))
    add('response_item', dict(type='message', role='developer',
        content=[dict(type='input_text', text='synthetic test instructions')]))
    context(0)
    add('world_state', {})
    retained(0)
    consumed(0)
    add('response_item', dict(type='reasoning', summary=[]))
    add('response_item', dict(type='message', role='assistant',
        content=[dict(type='output_text', text='fixture-answer-0')]))
    add('event_msg', dict(type='item_completed', thread_id=SESSION, turn_id=TURNS[0],
        item=dict(type='AgentMessage', id='00000000-0000-4000-8000-000000000501')))
    add('event_msg', dict(type='token_count', count=1))
    completed(0)
    started(1)
    context(1)
    retained(1)
    consumed(1)
    add('response_item', dict(type='reasoning', summary=[]))
    add('response_item', dict(type='message', role='assistant',
        content=[dict(type='output_text', text='fixture-answer-1')]))
    add('response_item', dict(type='reasoning', summary=[]))
    add('event_msg', dict(type='token_count', count=1))
    completed(1)
    hooks = [dict(hook_event_name='UserPromptSubmit', session_id=SESSION, turn_id=turn,
                  cwd=cwd, prompt=prompt) for turn, prompt in zip(TURNS, PROMPTS)]
    return dict(hookEvents=hooks, transcripts=[dict(rows=deepcopy(rows)), dict(rows=deepcopy(rows))])
