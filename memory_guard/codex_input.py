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

    def prepare(self, body, headers, hook, read):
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
                                   read=lambda query: read(query, self._binding))
        if self._active != (prompt, nonce, turn):
            raise ValueError('submission ended during read')
        return prepared


def prepare_request(body, *, owner, nonce, prompt, read, legacy=None):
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
    kept = []
    current = None
    seen = set()
    matched = set()
    last_user = None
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
        if message and item.get('role') == 'user':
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
    if set(legacy) != matched:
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
