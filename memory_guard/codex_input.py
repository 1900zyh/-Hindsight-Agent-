"""Turn-local evidence at a trusted full-input Codex Responses boundary.

Bind one host-generated random owner to one thread and a new nonce to each
submission. The UserPromptSubmit hook emits only reference(owner, nonce).
Keep legacy receipts (message ID -> digest of an observed Guard injection)
separate from the request. Without receipts start a clean thread. Never infer
ownership from prose. Exceptions must abort forwarding, including read errors.
"""
from hashlib import sha256
import json
import re
from secrets import token_hex
from uuid import UUID


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('ambiguous turn metadata')
    return result


def verify_turn(headers, *, thread, turn):
    """Compare native headers with the independent hook receipt before reading.

    Headers alone never identify an authorized caller. Accept the serial,
    top-level thread format observed in the reviewed CLI, without fallback.
    """
    for value in (thread, turn):
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError('invalid hook identifier')
    if headers.get_all('thread-id') != [thread] or headers.get_all('session-id') != [thread]:
        raise ValueError('unexpected Codex thread')
    raw = headers.get_all('x-codex-turn-metadata', [])
    if len(raw) != 1:
        raise ValueError('expected one Codex turn')
    data = json.loads(raw[0], object_pairs_hook=_unique_object)
    expected = dict(thread_id=thread, session_id=thread, turn_id=turn, root_turn_id=turn)
    if not isinstance(data, dict) or any(data.get(k) != v for k, v in expected.items()):
        raise ValueError('unexpected Codex turn')


def reference(owner, nonce):
    if not all(isinstance(part, str) and re.fullmatch('[0-9a-f]{32}', part) for part in (owner, nonce)):
        raise ValueError('invalid Codex reference')
    return f'<memory-guard:codex:v1:{owner}:{nonce}>'


def receipt(text):
    return sha256(text.encode('utf-8')).hexdigest()


def native_notification_receipts(rows,*,session,turn):
    """Inventory tool notifications from a separately pinned native transcript.

    The caller reads its registered CodexTranscriptReader token. Client body,
    rendered notification text and model output cannot supply these rows.
    """
    if (type(rows) is not list or not rows or any(type(row) is not dict or type(row.get('ordinal')) is not int or
            row['ordinal']!=index for index,row in enumerate(rows)) or rows[0].get('type')!='session_meta' or
            any(type(row.get('payload')) is not dict for row in rows) or
            sum(row.get('type')=='session_meta' for row in rows)!=1 or
            rows[0].get('payload',{}).get('id')!=session or
            rows[0].get('payload',{}).get('session_id')!=session or
            rows[0].get('payload',{}).get('thread_source')!='user'):
        raise ValueError('expected independently pinned native history')
    for value in (session,turn):
        if not isinstance(value,str) or str(UUID(value))!=value:raise ValueError('invalid native primary identity')
    result={};context=None;ids=set()
    for row in rows:
        payload=row.get('payload',{});meta=payload.get('internal_chat_message_metadata_passthrough',{})
        if row.get('type')=='turn_context':context=payload
        if row.get('type')=='response_item' and isinstance(payload.get('id'),str):
            if payload['id'] in ids:raise ValueError('duplicate native history message')
            ids.add(payload['id'])
        if row.get('type')!='response_item' or meta.get('content_item_kinds')!=['multi_agent.subagent_notification']:continue
        if (meta.get('turn_id')!=turn or row.get('metadata',{}).get('client_authored') is not False or
                meta.get('content_item_metadata')!=[dict(provenance=dict(type='tool',namespace='multi_agent_v1'))]):continue
        if not context or context.get('turn_id')!=turn or context.get('root_turn_id')!=turn:
            raise ValueError('native notification primary context changed')
        if any(key not in payload for key in ('type','id','role','content')):raise ValueError('incomplete native notification')
        item={key:payload[key] for key in ('type','id','role','content')}
        if (item['type']!='message' or item['role']!='user' or not isinstance(item['id'],str) or
                not item['id'] or item['id'] in result or type(item['content']) is not list or not item['content'] or
                any(type(part) is not dict or set(part)!={'type','text'} or part['type']!='input_text' or
                    not isinstance(part['text'],str) for part in item['content'])):raise ValueError('ambiguous native notification')
        result[item['id']]=receipt(json.dumps(item,ensure_ascii=False,sort_keys=True,separators=(',',':')))
    return result


class CodexThread:
    """One serial host channel. The host owns the scope, hook receipt and reader.

    Keep the channel with its thread. A resumed legacy thread needs an
    independent inventory of its old injections. Never learn its scope from
    an incoming model request. Each dispatch, including retries, reads again.
    """

    def __init__(self, cwd, binding, *, thread=None, legacy=None):
        if not isinstance(binding, str) or not re.fullmatch('[0-9a-f]{64}', binding):
            raise ValueError('expected host project binding')
        if thread is not None and (not isinstance(thread, str) or str(UUID(thread)) != thread or not legacy):
            raise ValueError('resume requires an attested history')
        if thread is None and legacy is not None:
            raise ValueError('legacy receipts require a known thread')
        self._cwd = receipt(cwd)
        self._binding = binding
        self._thread = thread
        self._legacy = None if legacy is None else dict(legacy)
        self._owner = token_hex(16)
        self._seen = set()
        self._active = None

    @property
    def thread(self):
        return self._thread

    def begin(self, prompt):
        if self._active is not None or not isinstance(prompt, str) or not prompt.strip():
            raise ValueError('expected one new submission')
        self._active = (prompt, token_hex(16), None)
        return reference(self._owner, self._active[1])

    def finish(self):
        self._active = None

    def fork(self, hook, *, is_current):
        """Bind a host-attested native child while its parent turn is active.

        The supervisor verifies actual child provenance before calling this
        local API. Headers or hook text alone never grant registration.
        """
        return CodexFork(self, hook, is_current=is_current)

    def prepare(self, body, headers, hook, read, *, notifications=None):
        if self._active is None:
            raise ValueError('no active submission')
        prompt, nonce, active_turn = self._active
        if (not isinstance(hook, dict) or hook.get('cwdDigest') != self._cwd
                or hook.get('promptDigest') != receipt(prompt) or hook.get('binding') != self._binding):
            raise ValueError('hook scope changed')
        thread, turn = hook.get('thread'), hook.get('turn')
        verify_turn(headers, thread=thread, turn=turn)
        if (self._thread is not None and self._thread != thread or
                (turn != active_turn if active_turn is not None else turn in self._seen)):
            raise ValueError('unexpected thread or turn')
        self._thread = thread
        self._seen.add(turn)
        self._active = (prompt, nonce, turn)
        prepared = prepare_request(body, owner=self._owner, nonce=nonce, prompt=prompt, legacy=self._legacy,
                                   read=lambda query: read(query, self._binding),notifications=notifications)
        if self._active != (prompt, nonce, turn):
            raise ValueError('submission ended during read')
        return prepared


class CodexFork:
    """Read-free retirement of owned memory in an explicit native fork.

    Only an active parent's references and independently inventoried legacy
    messages can be removed. The child gains no reader or storage handle.
    Native history stays unchanged and the caller forwards returned full input.
    """
    def __init__(self, parent, hook, *, is_current):
        if type(parent) is not CodexThread or not callable(is_current) or parent._active is None:
            raise ValueError('expected active native parent and child policy')
        if parent.thread is None or parent._active[2] is None or type(hook) is not dict:
            raise ValueError('parent request must be verified before fork')
        self._parent,self._active,self._policy=parent,parent._active,is_current
        self._hook=json.loads(json.dumps(hook))
        self._owner,self._legacy=parent._owner,dict(parent._legacy or {})
        self._closed=False
        self.check()
        for key in ('agent_id','turn_id'):
            value=hook.get(key)
            if not isinstance(value,str) or str(UUID(value))!=value:raise ValueError('invalid native child identifier')
        if (hook.get('session_id')!=parent.thread or hook['agent_id']==parent.thread or
                hook['turn_id']==self._active[2] or hook.get('hook_event_name')!='UserPromptSubmit' or
                not isinstance(hook.get('prompt'),str) or not hook['prompt'].strip() or
                not isinstance(hook.get('agent_type'),str) or not hook['agent_type'].strip()):
            raise ValueError('unexpected native fork binding')
        self.check()

    def check(self):
        def local():return not self._closed and self._parent._active==self._active
        if not local():raise ValueError('native fork unavailable')
        permitted=self._policy()
        if hasattr(permitted,'__await__'):
            if hasattr(permitted,'close'):permitted.close()
            raise ValueError('expected synchronous native fork policy')
        if permitted is not True or not local():raise ValueError('native fork unavailable')
        return True

    def close(self):
        self._closed=True

    def prepare(self,body,headers,hook):
        """Validate actual child headers, retire owned messages, read nothing."""
        self.check()
        if hook!=self._hook:raise ValueError('native child hook changed')
        binding=self._hook
        if headers.get_all('thread-id')!=[binding['agent_id']] or headers.get_all('session-id')!=[binding['session_id']]:
            raise ValueError('native child session changed')
        raw=headers.get_all('x-codex-turn-metadata',[])
        if len(raw)!=1:raise ValueError('expected one native child turn')
        metadata=json.loads(raw[0],object_pairs_hook=_unique_object)
        expected=dict(session_id=binding['session_id'],thread_id=binding['agent_id'],turn_id=binding['turn_id'],
            root_turn_id=self._active[2],parent_thread_id=binding['session_id'],parent_turn_id=self._active[2],
            subagent_kind='thread_spawn',thread_source='subagent')
        if type(metadata) is not dict or any(metadata.get(k)!=v for k,v in expected.items()):
            raise ValueError('native child lineage changed')
        snapshot=json.loads(json.dumps(body))
        prepared=prepare_fork_request(snapshot,owner=self._owner,nonce=self._active[1],
            prompt=binding['prompt'],legacy=self._legacy)
        self.check()
        if body!=snapshot or hook!=self._hook:raise ValueError('native child input changed during policy check')
        return prepared


def prepare_fork_request(body,*,owner,nonce,prompt,legacy):
    if (type(body) is not dict or type(body.get('input')) is not list or body.get('store') is not False or
            body.get('previous_response_id') is not None or body.get('conversation') is not None):
        raise ValueError('expected complete stateless native child input')
    marker=reference(owner,nonce);prefix=f'<memory-guard:codex:v1:{owner}:'
    kept=[];matched=set();markers=set();last_user=None
    for item in body['input']:
        if (type(item) is not dict or not isinstance(item.get('type'),str) or not item['type'] or
                item['type'] in ('item_reference','compaction') or
                item.get('role') in ('developer','user') and item['type']!='message'):
            raise ValueError('opaque native child history rejected')
        message=item['type']=='message';parts=item.get('content',[]) if message else []
        if type(parts) is not list or any(type(part) is not dict for part in parts):
            raise ValueError('invalid native child message')
        if message and item.get('role')=='user':last_user=parts
        key=item.get('id');old=key in legacy
        marked=message and item.get('role')=='developer' and any(isinstance(p.get('text'),str) and p['text'].startswith(prefix) for p in parts)
        if not old and not marked:kept.append(item);continue
        if not message or item.get('role')!='developer' or len(parts)!=1 or parts[0].get('type')!='input_text':
            raise ValueError('invalid owned fork message')
        text=parts[0].get('text')
        if old:
            if marked or receipt(text)!=legacy[key] or key in matched:raise ValueError('fork legacy receipt changed')
            matched.add(key)
        else:
            if not re.fullmatch('[0-9a-f]{32}>',text[len(prefix):]) or text in markers:
                raise ValueError('invalid repeated fork reference')
            markers.add(text)
    if marker not in markers or set(legacy)!=matched or last_user!=[dict(type='input_text',text=prompt)]:
        raise ValueError('incomplete inherited fork inventory')
    return dict(body,input=kept)


def prepare_request(body, *, owner, nonce, prompt, read, legacy=None,notifications=None):
    """Read the bound source once after validation. Never edit the transcript.

    Supply the current plain-text prompt from the host. The callback can return
    an explicit unavailability notice, or None to omit evidence. Only full,
    stateless requests are supported.
    """
    if (not isinstance(body, dict) or not isinstance(body.get('input'), list) or body.get('store') is not False
            or body.get('previous_response_id') is not None or body.get('conversation') is not None
            or not isinstance(prompt, str) or not prompt.strip()):
        raise ValueError('expected full stateless input')
    marker = reference(owner, nonce)
    prefix = f'<memory-guard:codex:v1:{owner}:'
    if legacy is None:
        legacy = {}
    if not isinstance(legacy, dict) or not all(isinstance(k, str) and k.strip() for k in legacy):
        raise ValueError('invalid legacy IDs')
    notifications={} if notifications is None else dict(notifications)
    if any(not isinstance(k,str) or not k or not isinstance(v,str) or not re.fullmatch('[0-9a-f]{64}',v)
           for k,v in notifications.items()) or set(notifications).intersection(legacy):
        raise ValueError('invalid native notification inventory')
    kept = []
    current = None
    seen = set()
    matched = set()
    last_user = None
    notifications_seen=set()
    for item in body['input']:
        if (not isinstance(item, dict) or not item.get('type') or item['type'] in ('item_reference', 'compaction')
                or item.get('role') in ('developer', 'user') and item['type'] != 'message'):
            raise ValueError('expected explicit full input items')
        key = item.get('id')
        message = item.get('type') == 'message'
        developer = message and item.get('role') == 'developer'
        parts = item.get('content', []) if message else []
        if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
            raise ValueError('expected structured message content')
        notification=key in notifications
        if notification:
            if (not message or item.get('role')!='user' or key in notifications_seen or
                    receipt(json.dumps(item,ensure_ascii=False,sort_keys=True,separators=(',',':')))!=notifications[key]):
                raise ValueError('native notification receipt changed')
            notifications_seen.add(key)
        if message and item.get('role') == 'user' and not notification:
            last_user = parts
            if current is not None:
                raise ValueError('reference precedes current prompt')
        old = key in legacy
        marked = developer and any(p.get('text', '').startswith(prefix) for p in parts)
        if not old and not marked:
            kept.append(item)
            continue
        if not developer or len(parts) != 1 or parts[0].get('type') != 'input_text':
            raise ValueError('invalid owned message')
        text = parts[0]['text']
        if old:
            if marked or receipt(text) != legacy[key] or key in matched:
                raise ValueError('legacy receipt mismatch')
            matched.add(key)
            continue
        if not re.fullmatch('[0-9a-f]{32}>', text[len(prefix):]) or text in seen:
            raise ValueError('invalid or repeated reference')
        seen.add(text)
        if text == marker:
            current = len(kept)
        elif current is not None:
            raise ValueError('unexpected reference order')
    if set(legacy) != matched or set(notifications)!=notifications_seen:
        raise ValueError('incomplete legacy history')
    if current is None or last_user != [dict(type='input_text', text=prompt)]:
        raise ValueError('missing or mismatched current turn')
    evidence = read(prompt)
    if evidence is not None:
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError('invalid evidence')
        kept.insert(current, dict(type='message', role='developer',
                                  content=[dict(type='input_text', text=evidence)]))
    return dict(body, input=kept)
