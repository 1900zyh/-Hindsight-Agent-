"""Pure fold of reviewed native Codex exec rollouts into consumed originals.

The caller supplies a complete, strict-JSON-decoded log and a live explicit
owner-primary decision from its own registry. This module opens no files and
creates no authorization. Its reviewed vocabulary covers native plain-text
exec/user turns. Unknown attribution and incomplete target turns remain review.
It does not protect against an authorized same-account process rewriting data.
"""
from __future__ import annotations

from hashlib import sha256
import json
import re
from uuid import UUID


class _Review(Exception):
    pass


def _require(condition, reason):
    if not condition:
        raise _Review(reason)


def _uuid(value):
    if type(value) is not str:
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _plain(value):
    if value is None or type(value) in (bool, str, int, float):
        return
    if type(value) is list:
        for item in value:
            _plain(item)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _plain(item)
        return
    raise _Review('non_json_log')


def _identity(payload, session_id):
    for key in ('session_id', 'thread_id'):
        _require(key not in payload or payload[key] == session_id, 'foreign_session')
    for key, expected in (('source', 'exec'), ('thread_source', 'user')):
        _require(key not in payload or payload[key] == expected, 'unknown_attribution_source')
    # These exclusions supplement, and never replace, owner_primary.
    for key in ('agent_id', 'agent_type', 'parent_thread_id', 'parent_session_id',
                'parent_turn_id', 'initiating_agent_path', 'forked_from_id', 'forked_from'):
        _require(key not in payload or payload[key] is None, 'foreign_attribution')


def _single_text(content, kind, reason):
    _require(type(content) is list and len(content) == 1, reason)
    part = content[0]
    _require(type(part) is dict and part.get('type') == kind and
             type(part.get('text')) is str and bool(part['text'].strip()), reason)
    if kind == 'text':
        _require(set(part) <= {'type', 'text', 'text_elements'} and
                 part.get('text_elements', []) == [], reason)
    else:
        _require(set(part) == {'type', 'text'}, reason)
    return part['text']


def fold_codex_original(rows, *, session_id, cwd, turn_id, prompt_digest, owner_primary):
    """Return consumed evidence or a stable review reason without partial text.

    rows must contain the whole ordinal-zero log snapshot. The caller's parser
    must reject duplicate JSON members before calling this function. Later
    unfinished turns do not invalidate an earlier terminal target, while any
    contradictory lifecycle or attribution anywhere in the snapshot does.
    An interrupted assistant turn may contain a fully consumed user original.
    Only a matching native harness notice followed by interrupted termination
    qualifies that branch. complete_ordinal is the lifecycle terminal ordinal,
    never a claim that tools or the assistant task succeeded.
    Path equality is exact. Filesystem canonicalization belongs to the trusted
    opener, which must bind the actual log handle before decoding it.
    """
    try:
        _require(owner_primary is True, 'owner_primary_required')
        _require(_uuid(session_id) and _uuid(turn_id), 'invalid_host_identifiers')
        _require(type(cwd) is str and bool(cwd.strip()), 'invalid_host_cwd')
        _require(type(prompt_digest) is str and re.fullmatch('[0-9a-f]{64}', prompt_digest),
                 'invalid_prompt_digest')
        _require(type(rows) is list and bool(rows), 'empty_log')
        try:
            _plain(rows)
            log = json.loads(json.dumps(rows, ensure_ascii=False, allow_nan=False))
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise _Review('non_json_log') from None
        _require(all(type(row) is dict and type(row.get('ordinal')) is int and
                     row['ordinal'] == index for index, row in enumerate(log)), 'noncontiguous_ordinals')
        metas = [row for row in log if row.get('type') == 'session_meta']
        _require(len(metas) == 1 and metas[0] is log[0], 'session_meta_not_first_unique')
        meta = log[0].get('payload')
        _require(type(meta) is dict, 'invalid_session_meta')
        _require(meta.get('id') == session_id and meta.get('session_id') == session_id,
                 'session_meta_identity')
        _require(meta.get('cwd') == cwd, 'session_meta_cwd')
        _require(meta.get('source') == 'exec' and meta.get('thread_source') == 'user',
                 'session_meta_source')
        _identity(meta, session_id)
        turns, active, native_ids, retained_ids = {}, None, set(), set()
        for row in log[1:]:
            kind, payload, ordinal = row.get('type'), row.get('payload'), row['ordinal']
            _require(kind in {'event_msg', 'response_item', 'world_state', 'turn_context'}, 'unknown_record_type')
            _require(type(payload) is dict, 'invalid_record_payload')
            _identity(payload, session_id)
            if kind == 'world_state':
                continue
            if kind == 'turn_context':
                current = payload.get('turn_id')
                _require(active == current and current in turns, 'context_without_active_turn')
                turn = turns[current]
                _require(turn['context'] is None, 'duplicate_turn_context')
                _require(payload.get('root_turn_id') == current and payload.get('cwd') == cwd,
                         'turn_context_binding')
                turn['context'] = ordinal
                continue
            event = payload.get('type')
            if kind == 'event_msg' and event == 'task_started':
                current = payload.get('turn_id')
                _require(_uuid(current) and active is None and current not in turns,
                         'duplicate_or_overlapping_turn')
                attribution = payload.get('turn_attribution')
                _require(type(attribution) is dict and set(attribution) <= {
                    'turn_id', 'turn_trigger', 'parent_turn_id', 'initiating_agent_path', 'root_turn_id'} and
                         attribution.get('turn_id') == current and
                         attribution.get('root_turn_id') == current and payload.get('root_turn_id') == current,
                         'task_attribution_binding')
                _require(attribution.get('turn_trigger') == 'exec' and
                         'parent_turn_id' in attribution and attribution['parent_turn_id'] is None and
                         'initiating_agent_path' in attribution and attribution['initiating_agent_path'] is None,
                         'task_not_primary_exec')
                _identity(attribution, session_id)
                turns[current] = dict(start=ordinal, context=None, retained=None, user=None, complete=None, abort_notice=None, terminal_kind=None)
                active = current
                continue
            if kind == 'event_msg' and event == 'task_complete':
                current = payload.get('turn_id')
                _require(active == current and current in turns and payload.get('root_turn_id') == current,
                         'completion_without_active_turn')
                turn = turns[current]
                _require(turn['complete'] is None and turn['context'] is not None and
                         turn['user'] is not None and turn['retained'] is not None, 'incomplete_completed_turn')
                _require(turn['abort_notice'] is None, 'completion_after_abort_notice')
                turn['complete'] = ordinal
                turn['terminal_kind'] = 'task_complete'
                active = None
                continue
            if kind == 'event_msg' and event == 'turn_aborted':
                current = payload.get('turn_id')
                _require(active == current and current in turns and payload.get('root_turn_id') == current,
                         'abort_without_active_primary_turn')
                turn = turns[current]
                _require(payload.get('reason') == 'interrupted' and turn['complete'] is None and
                         turn['context'] is not None and turn['retained'] is not None and
                         turn['user'] is not None and turn['abort_notice'] is not None, 'incomplete_interrupted_turn')
                _require(turn['user']['ordinal'] < turn['abort_notice']['ordinal'] < ordinal, 'interrupted_event_order')
                turn['complete'] = ordinal
                turn['terminal_kind'] = 'turn_aborted'
                active = None
                continue
            if kind == 'event_msg':
                _require(event in {'item_completed', 'thread_settings_applied', 'token_count'}, 'unknown_event_type')
                _require(active is not None, 'event_without_active_turn')
                if event != 'item_completed':
                    continue
                _require(payload.get('thread_id') == session_id and payload.get('turn_id') == active,
                         'item_turn_binding')
                item = payload.get('item')
                _require(type(item) is dict and type(item.get('type')) is str, 'invalid_completed_item')
                _identity(item, session_id)
                if item['type'] != 'UserMessage':
                    continue
                turn = turns[active]
                _require(turn['context'] is not None and turn['retained'] is not None, 'user_without_context_and_retained')
                _require(turn['user'] is None, 'duplicate_user_message')
                identifier = item.get('id')
                _require(_uuid(identifier) and identifier not in native_ids, 'duplicate_or_invalid_user_id')
                text = _single_text(item.get('content'), 'text', 'unsupported_user_content')
                _require(text == turn['retained']['text'], 'changed_consumed_text')
                start, end = payload.get('started_at_ms'), payload.get('completed_at_ms')
                _require(type(start) is int and type(end) is int and 0 <= start <= end, 'invalid_consumption_time')
                native_ids.add(identifier)
                turn['user'] = dict(message_id=identifier, text=text, ordinal=ordinal)
                continue
            _require(event in {'message', 'reasoning', 'function_call', 'function_call_output',
                               'custom_tool_call', 'custom_tool_call_output'}, 'unknown_response_item')
            # The retained raw user message and native UserMessage use different
            # IDs in the reviewed CLI. Bind them by exact turn, provenance and
            # full text, preserving both IDs in the consumed result.
            if event != 'message' or payload.get('role') != 'user':
                continue
            metadata = payload.get('internal_chat_message_metadata_passthrough')
            _require(type(metadata) is dict and active is not None and metadata.get('turn_id') == active,
                     'user_response_turn_binding')
            turn = turns[active]
            kinds = metadata.get('content_item_kinds')
            sources = metadata.get('content_item_metadata')
            if kinds == ['environments.environment_context']:
                _require(sources == [{'provenance': {'type': 'harness', 'hook': False}}] and
                         turn['context'] is None and turn['retained'] is None and turn['user'] is None,
                         'unsupported_startup_user_source')
                continue
            if kinds == ['generic.turn_aborted']:
                _require(sources == [{'provenance': {'type': 'harness', 'hook': False}}] and
                         turn['context'] is not None and turn['retained'] is not None and
                         turn['user'] is not None and turn['abort_notice'] is None and turn['complete'] is None,
                         'unsupported_abort_notice_source_or_order')
                envelope = row.get('metadata')
                _require(type(envelope) is dict and envelope.get('client_authored') is False and
                         'retained_source' not in envelope, 'invalid_abort_notice_metadata')
                identifier = payload.get('id')
                _require(type(identifier) is str and identifier.startswith('msg_') and _uuid(identifier[4:]) and
                         identifier not in retained_ids, 'invalid_abort_notice_id')
                _single_text(payload.get('content'), 'input_text', 'unsupported_abort_notice_content')
                retained_ids.add(identifier)
                turn['abort_notice'] = dict(message_id=identifier, ordinal=ordinal)
                continue
            _require(kinds == ['user.text'] and sources == [{'provenance': {'type': 'user'}}],
                     'unsupported_user_source')
            _require(turn['context'] is not None and turn['retained'] is None and turn['user'] is None,
                     'duplicate_or_misordered_retained_user')
            text = _single_text(payload.get('content'), 'input_text', 'unsupported_retained_content')
            identifier = payload.get('id')
            _require(type(identifier) is str and identifier.startswith('msg_') and
                     _uuid(identifier[4:]) and identifier not in retained_ids, 'duplicate_or_invalid_retained_id')
            envelope = row.get('metadata')
            _require(type(envelope) is dict, 'missing_retained_metadata')
            retained = envelope.get('retained_source')
            _require(type(retained) is dict and retained.get('complete') is True and
                     retained.get('id') == {'message_id': identifier, 'turn_id': active, 'role': 'user'} and
                     type(retained.get('revision')) is str and retained['revision'].startswith('retained_') and
                     _uuid(retained['revision'][9:]), 'invalid_retained_source')
            _require(envelope.get('client_authored') is False, 'client_authored_retained_source')
            retained_ids.add(identifier)
            turn['retained'] = dict(message_id=identifier, text=text, ordinal=ordinal, revision=retained['revision'])
        _require(turn_id in turns, 'target_turn_missing')
        target = turns[turn_id]
        _require(target['complete'] is not None and target['user'] is not None and
                 target['retained'] is not None and target['context'] is not None, 'target_turn_incomplete')
        user, retained = target['user'], target['retained']
        try:
            actual_digest = sha256(user['text'].encode('utf8')).hexdigest()
        except UnicodeEncodeError:
            raise _Review('invalid_user_unicode') from None
        _require(actual_digest == prompt_digest, 'prompt_digest_mismatch')
        _require(target['start'] < target['context'] < retained['ordinal'] < user['ordinal'] < target['complete'],
                 'target_event_order')
        result = dict(state='consumed', session_id=session_id, turn_id=turn_id, cwd=cwd,
                    message_id=user['message_id'], retained_message_id=retained['message_id'],
                    source_version=retained['revision'], text=user['text'], prompt_digest=actual_digest,
                    ordinal=user['ordinal'], start_ordinal=target['start'], context_ordinal=target['context'],
                    retained_ordinal=retained['ordinal'], complete_ordinal=target['complete'], event_count=len(log))
        if target['terminal_kind'] == 'turn_aborted':
            result.update(terminal_kind='turn_aborted', terminal_reason='interrupted',
                          abort_notice_ordinal=target['abort_notice']['ordinal'])
        return result
    except _Review as error:
        return dict(state='review', reason=str(error))
