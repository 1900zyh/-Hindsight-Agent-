"""Turn-local evidence at a trusted full-input Codex Responses boundary.

Bind one host-generated random owner to one thread and a new nonce to each
submission. The UserPromptSubmit hook emits only reference(owner, nonce).
Keep legacy receipts (message ID -> digest of an observed Guard injection)
separate from the request. Without receipts start a clean thread. Never infer
ownership from prose. Exceptions must abort forwarding, including read errors.
"""
from hashlib import sha256
import re


def reference(owner, nonce):
    if not all(isinstance(part, str) and re.fullmatch('[0-9a-f]{32}', part) for part in (owner, nonce)):
        raise ValueError('invalid Codex reference')
    return f'<memory-guard:codex:v1:{owner}:{nonce}>'


def receipt(text):
    return sha256(text.encode('utf-8')).hexdigest()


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
