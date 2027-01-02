"""Offline diagnostic answers collected only through an explicit trusted callback.

The private frozen key never goes to the callback. Digests check consistency,
not authenticity, actual provider version pinning, production use or blindness.
No network client, model runner or credential discovery is provided here.
"""
from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path
import re
from time import perf_counter

from memory_guard.answers import ANSWER_RULES, present
from memory_guard.delivery import deliver
from memory_guard.ledger import encode, fingerprint
from .local_eval import assess, digest
from .local_questions import questions


FORMAT = 'memory-guard-answer-protocol-v1'
TIMING_SCOPE = 'collector_callback'
_FROZEN_FIELDS = {'format', 'split', 'provider_identity', 'collector', 'provider_binding',
                  'settings', 'system', 'inputs', 'requests', 'receipts_sha256',
                  'source_candidate_digest', 'timing_scope', 'digest', 'frozen_at'}
_RESPONSE_FIELDS = {'status', 'answer', 'raw_response', 'provider_request_id', 'finish', 'usage'}
_RAW_FIELDS = _RESPONSE_FIELDS | {'reported_status', 'error_type', 'elapsed_ms'}
_SCORE_FIELDS = {'delivered', 'method', 'checked', 'matched', 'missing', 'forbidden'}
_ROW_FIELDS = _RAW_FIELDS | _SCORE_FIELDS | {'id', 'digest', 'messages_digest', 'response_digest'}
_STATUSES = {'answered', 'timeout', 'error', 'incomplete'}
_ERRORS = {None, 'callback_timeout', 'callback_error', 'callback_result_invalid'}


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _json_copy(value):
    def valid(item):
        if item is None or type(item) in (str, bool, int):
            return True
        if type(item) is float:
            return isfinite(item)
        if type(item) is list:
            return all(valid(v) for v in item)
        if type(item) is dict:
            return all(type(k) is str and valid(v) for k, v in item.items())
        return False
    _require(valid(value), 'expected finite JSON data')
    return json.loads(encode(value))


def _text(value):
    return type(value) is str and bool(value.strip()) and value == value.strip()


def _sha(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def validate_provider_identity(identity, collector):
    """Validate host declarations, without attesting actual service version pinning."""
    _require(type(identity) is dict and set(identity) ==
             {'provider', 'model', 'revision', 'version_pinning'}, 'invalid provider identity')
    _require(all(_text(identity[k]) for k in ('provider', 'model')) and
             identity['version_pinning'] in ('immutable', 'reported', 'unfixed') and
             (_text(identity['revision']) or identity['revision'] is None and
              identity['version_pinning'] == 'unfixed'), 'invalid provider revision')
    _require(type(collector) is dict and set(collector) == {'name', 'version'} and
             all(_text(collector[k]) for k in ('name', 'version')), 'invalid collector identity')
    return fingerprint(dict(provider_identity=identity, collector=collector))


def _settings(value):
    value = _json_copy(value)
    _require(type(value) is dict, 'settings must be a JSON object')
    caps = [value[k] for k in ('max_tokens', 'max_output_tokens', 'max_completion_tokens') if k in value]
    _require(all(type(n) is int and n > 0 for n in caps) and len(set(caps)) <= 1,
             'invalid or conflicting output token caps')
    return value


def _candidate(suite):
    _require(type(suite) is dict, 'invalid source suite')
    files = suite.get('files')
    _require(type(files) is dict and bool(files) and
             all(_text(k) and _sha(v) for k, v in files.items()), 'invalid source candidate inventory')
    return fingerprint(files)


def _reconstruct(suite):
    rows = _json_copy(questions(suite))
    _require(type(rows) is list and bool(rows), 'empty diagnostic questions')
    ids = set()
    for q in rows:
        _require(type(q) is dict and _text(q.get('id')) and q['id'] not in ids,
                 'duplicate or missing diagnostic question')
        ids.add(q['id'])
        _require(type(q.get('context')) is str and type(q.get('query')) is str and
                 type(q.get('must')) is list and type(q.get('forbid')) is list,
                 'invalid diagnostic question')
        budget = q.get('budget', max(1800, len(q['context'].encode())))
        q['context'] = present(q['context'], q['query'], budget=budget)
        _require(type(q.get('injected')) is list and
                 all(type(s) is str and s in q['context'] for s in q['injected']),
                 'missing in-context evidence')
    return rows


def _messages(q, system):
    return [dict(role='system', content=system), *q.get('history', []),
            dict(role='user', content=chr(10).join(('本轮记录', q['context'], '问题', q['query'])))]


def _requests(inputs, system):
    rows = []
    for q in inputs:
        messages = _messages(q, system)
        _require(all(type(m) is dict and set(m) == {'role', 'content'} and
                     _text(m['role']) and type(m['content']) is str for m in messages),
                 'invalid diagnostic messages')
        rows.append(dict(id=q['id'], messages=messages, messages_digest=fingerprint(messages)))
    return rows


def freeze_inputs(receipt, *, provider_identity, collector, settings):
    """Snapshot the source suite and current full questions before any callback."""
    receipt = Path(receipt)
    receipt_digest = digest(receipt)
    suite = _load(receipt)
    identity, collector = map(_json_copy, (provider_identity, collector))
    binding = validate_provider_identity(identity, collector)
    inputs = _reconstruct(suite)
    header = dict(format=FORMAT, split='diagnostic', provider_identity=identity, collector=collector,
                  provider_binding=binding, settings=_settings(settings), system=ANSWER_RULES, inputs=inputs,
                  requests=_requests(inputs, ANSWER_RULES), receipts_sha256=receipt_digest,
                  source_candidate_digest=_candidate(suite), timing_scope=TIMING_SCOPE)
    _require(digest(receipt) == receipt_digest, 'source suite changed during freeze')
    return dict(header, digest=fingerprint(header), frozen_at=datetime.now(timezone.utc).isoformat())


def _checked_frozen(frozen):
    frozen = _json_copy(frozen)
    _require(type(frozen) is dict and set(frozen) == _FROZEN_FIELDS and frozen['format'] == FORMAT and
             frozen['split'] == 'diagnostic' and frozen['system'] == ANSWER_RULES and
             frozen['timing_scope'] == TIMING_SCOPE, 'invalid answer protocol')
    header = {k: v for k, v in frozen.items() if k not in ('digest', 'frozen_at')}
    _require(_sha(frozen['digest']) and fingerprint(header) == frozen['digest'], 'freeze changed')
    _require(validate_provider_identity(frozen['provider_identity'], frozen['collector']) ==
             frozen['provider_binding'], 'provider binding changed')
    _settings(frozen['settings'])
    _require(_sha(frozen['receipts_sha256']) and _sha(frozen['source_candidate_digest']),
             'invalid frozen metadata')
    try:
        stamp = datetime.fromisoformat(frozen['frozen_at'])
        _require(stamp.tzinfo is not None, 'freeze time requires timezone')
    except (TypeError, ValueError):
        raise ValueError('invalid freeze time') from None
    inputs = frozen['inputs']
    _require(type(inputs) is list and bool(inputs) and
             all(type(q) is dict and _text(q.get('id')) for q in inputs) and
             len({q['id'] for q in inputs}) == len(inputs) and
             frozen['requests'] == _requests(inputs, frozen['system']), 'frozen messages changed')
    return frozen


def save_inputs(path, frozen):
    """Write a new private freeze file, refusing to overwrite any earlier path."""
    frozen = _checked_frozen(frozen)
    with Path(path).open('x', encoding='utf-8') as handle:
        json.dump(frozen, handle, ensure_ascii=False, indent=2, allow_nan=False)


def _usage(value):
    if value is None:
        return True
    if type(value) is int:
        return value >= 0
    if type(value) is float:
        return isfinite(value) and value >= 0
    return type(value) is dict and all(_text(k) and _usage(v) for k, v in value.items())


def _response(value):
    value = _json_copy(value)
    _require(type(value) is dict and set(value) == _RESPONSE_FIELDS and
             type(value['status']) is str and value['status'] in _STATUSES and
             type(value['answer']) is str, 'invalid callback response')
    finish = value['finish']
    _require(type(finish) is dict and set(finish) == {'reason', 'complete'} and
             (finish['reason'] is None or _text(finish['reason'])) and
             (finish['complete'] is None or type(finish['complete']) is bool), 'invalid finish receipt')
    _require((value['provider_request_id'] is None or _text(value['provider_request_id'])) and
             (value['usage'] is None or type(value['usage']) is dict and _usage(value['usage'])),
             'invalid request or usage receipt')
    if value['usage'] is not None:
        _require(all(v is None or type(v) is int and v >= 0
                     for k, v in value['usage'].items()
                     if k in ('prompt_tokens', 'completion_tokens', 'total_tokens')),
                 'invalid token count')
    return value


def _status(value, settings):
    status = value['status']
    if status == 'answered':
        cap = next((settings[k] for k in ('max_tokens', 'max_output_tokens', 'max_completion_tokens') if k in settings), None)
        tokens = (value['usage'] or {}).get('completion_tokens')
        if (value['finish']['complete'] is not True or not value['answer'].strip() or
                (value['finish']['reason'] or '').casefold() in ('length', 'max_tokens', 'max_output_tokens', 'max_completion_tokens') or
                cap is not None and tokens is not None and tokens > cap):
            return 'incomplete'
    return status


def _scores(q, status, answer):
    result = deliver(q['context'], q['query'], answer if status == 'answered' else '')
    raw, checked = assess(q, answer), assess(q, result.text)
    if status != 'answered':
        raw['matched'] = checked['matched'] = False
    return dict(delivered=result.text, method=result.method, checked=checked, **raw)


def collect(frozen, callback, output):
    """Save a new freeze and JSONL, then call a trusted callback once per question.

    Payloads contain only provider_identity, settings and messages. Ordinary
    callback exceptions become saved failures with fixed categories. No
    exception text or object repr is copied. Cancellation may leave a partial
    attempt file, which import rejects. No retry or network client is provided.
    """
    frozen = _checked_frozen(frozen)
    _require(callable(callback), 'an explicit trusted callback is required')
    output = Path(output)
    inputs_path = output.with_suffix('.inputs.json')
    _require(output != inputs_path, 'answers and frozen inputs need distinct paths')
    if output.exists() or inputs_path.exists():
        raise FileExistsError('refusing to replace an earlier answer run')
    save_inputs(inputs_path, frozen)
    rows = []
    with output.open('x', encoding='utf-8') as stream:
        for q, request in zip(frozen['inputs'], frozen['requests'], strict=True):
            payload = _json_copy(dict(provider_identity=frozen['provider_identity'],
                                      settings=frozen['settings'], messages=request['messages']))
            value = dict(status='error', answer='', raw_response=None, provider_request_id=None,
                         finish=dict(reason=None, complete=None), usage=None)
            error = None
            started = perf_counter()
            try:
                response = callback(payload)
            except TimeoutError:
                error, value['status'] = 'callback_timeout', 'timeout'
            except Exception:
                error = 'callback_error'
            else:
                try:
                    value = _response(response)
                except (TypeError, ValueError, OverflowError, RecursionError):
                    error = 'callback_result_invalid'
                    if type(response) is dict and 'raw_response' in response:
                        try:
                            value['raw_response'] = _json_copy(response['raw_response'])
                        except (TypeError, ValueError, OverflowError, RecursionError):
                            pass
            elapsed = round((perf_counter() - started) * 1000, 3)
            reported = value['status']
            value['status'] = _status(value, frozen['settings'])
            raw = dict(value, reported_status=reported, error_type=error, elapsed_ms=elapsed)
            saved = dict(raw, **_scores(q, value['status'], value['answer']))
            row = dict(saved, id=q['id'], digest=frozen['digest'], messages_digest=request['messages_digest'],
                       response_digest=fingerprint(saved))
            stream.write(encode(row) + chr(10))
            stream.flush()
            rows.append(row)
    return rows


def _pairs(items):
    result = {}
    for key, value in items:
        _require(key not in result, 'duplicate JSON field')
        result[key] = value
    return result


def _load(path):
    return json.loads(Path(path).read_bytes(), object_pairs_hook=_pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError('nonfinite JSON value')))


def _check_row(q, request, row, frozen):
    _require(type(row) is dict and set(row) == _ROW_FIELDS and row['id'] == q['id'] and
             row['digest'] == frozen['digest'] and row['messages_digest'] == request['messages_digest'],
             'response or prompt mismatch')
    saved = {k: row[k] for k in _RAW_FIELDS | _SCORE_FIELDS}
    _require(_sha(row['response_digest']) and fingerprint(saved) == row['response_digest'], 'response changed')
    value = _response({k: row[k] for k in _RESPONSE_FIELDS})
    _require(type(row['reported_status']) is str and row['reported_status'] in _STATUSES and
             (row['error_type'] is None or type(row['error_type']) is str and row['error_type'] in _ERRORS) and
             type(row['elapsed_ms']) in (int, float) and isfinite(row['elapsed_ms']) and
             row['elapsed_ms'] >= 0, 'invalid attempt receipt')
    reported = dict(value, status=row['reported_status'])
    _require(value['status'] == _status(reported, frozen['settings']) and
             (row['error_type'] is None or value['status'] in ('error', 'timeout')) and
             (row['error_type'] != 'callback_timeout' or value['status'] == 'timeout'),
             'inconsistent completion receipt')
    _require(type(row['delivered']) is str and _text(row['method']), 'invalid delivery receipt')
    raw_score, checked = assess(q, row['answer']), assess(q, row['delivered'])
    if row['status'] != 'answered':
        raw_score['matched'] = checked['matched'] = False
    _require(all(row[k] == v for k, v in raw_score.items()) and row['checked'] == checked, 'score changed')
    return row


def read_protocol(receipt, answers):
    """Validate saved diagnostics without calling a callback or a model.

    Keep the original source candidate identity when replaying current
    delivery code. Historical inputs cannot establish a new model run.
    """
    receipt, answers = Path(receipt), Path(answers)
    frozen = _checked_frozen(_load(answers.with_suffix('.inputs.json')))
    suite = _load(receipt)
    _require(frozen['receipts_sha256'] == digest(receipt) and
             frozen['source_candidate_digest'] == _candidate(suite), 'source suite or candidate changed')
    _require(_reconstruct(suite) == frozen['inputs'], 'frozen questions differ from suite')
    replies = [json.loads(line, object_pairs_hook=_pairs)
               for line in answers.read_text(encoding='utf-8').splitlines()]
    _require(len(replies) == len(frozen['inputs']), 'missing or extra answer attempts')
    return frozen, [_check_row(q, req, row, frozen) for q, req, row in
                    zip(frozen['inputs'], frozen['requests'], replies, strict=True)]
