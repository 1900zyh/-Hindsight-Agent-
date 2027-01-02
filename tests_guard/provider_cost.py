"""Explicit provider cost capture for an owned temporary-PG policy experiment.

No provider client, credentials, model loading or database access is supplied.
The existing scripted pg_cost baseline retains its original assertions.
"""
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from time import perf_counter
import json

from memory_guard.ledger import encode, fingerprint
from . import answer_protocol as protocol

FORMAT = 'memory-guard-provider-cost-v1'
EVENTS = ((0, 'fact', '6'), (2, 'correct', '7'), (4, 'fact', '7'))
ARMS = (('AB', 'A'), ('AB', 'B'), ('BA', 'B'), ('BA', 'A'))
CALLS = tuple((batch, arm, stage, at) for batch, arm in ARMS
              for stage, at in ((('refresh', 0), ('first', 2), ('refresh', 2), ('refresh', 4))
                                if arm == 'A' else (('first', 2), ('refresh', 2), ('refresh', 4))))
require, clone = protocol._require, protocol._json_copy


def numeric_usage(value):
    """Complete service counts are required for settling maintenance."""
    require(type(value) is dict, 'cost usage unknown')
    require(all(type(value.get(key)) is int and value[key] >= 0
                for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')), 'invalid cost usage')
    require(value['total_tokens'] == value['prompt_tokens'] + value['completion_tokens'], 'cost total differs')
    prompt_details, completion_details = value.get('prompt_tokens_details'), value.get('completion_tokens_details')
    require(prompt_details is None or type(prompt_details) is dict, 'invalid prompt usage details')
    require(completion_details is None or type(completion_details) is dict, 'invalid completion usage details')
    cached = (prompt_details or {}).get('cached_tokens')
    require(cached is None or type(cached) is int and 0 <= cached <= value['prompt_tokens'], 'invalid cache usage')
    reasoning = (completion_details or {}).get('reasoning_tokens', value.get('reasoning_tokens'))
    require(reasoning is None or type(reasoning) is int and 0 <= reasoning <= value['completion_tokens'],
            'invalid reasoning usage')
    return dict(prompt=value['prompt_tokens'], output=value['completion_tokens'], total=value['total_tokens'],
                cached=cached, uncached=None if cached is None else value['prompt_tokens'] - cached,
                reasoning=reasoning)


def _plan(source_files, identity, collector, settings, simulated):
    require(type(source_files) is dict and bool(source_files) and
            all(type(name) is str and name and protocol._sha(value) for name, value in source_files.items()),
            'explicit source inventory required')
    require(type(simulated) is bool, 'explicit simulation flag required')
    identity, collector, settings = clone(identity), clone(collector), protocol._settings(settings)
    binding = protocol.validate_provider_identity(identity, collector)
    return dict(format=FORMAT, source_files=clone(source_files), source_candidate_digest=fingerprint(source_files),
                provider_identity=identity, collector=collector, provider_binding=binding, settings=settings,
                simulated=simulated, events=[list(event) for event in EVENTS], arms=[list(arm) for arm in ARMS],
                calls=[list(call) for call in CALLS], daily_limit=4096, per_refresh=1024,
                queue_clock='virtual_seconds', measured_clock='perf_counter_milliseconds',
                price=None, provider_bill=None, independent_samples=False, formal_acceptance=False)


def _checked_plan(value):
    body = {key: item for key, item in value.items() if key not in ('digest', 'created_at')}
    require(body == _plan(value['source_files'], value['provider_identity'], value['collector'],
                          value['settings'], value['simulated']), 'cost plan differs from supported protocol')
    require(value['digest'] == fingerprint({key: item for key, item in value.items() if key != 'digest'}),
            'cost plan changed')
    stamp = datetime.fromisoformat(value['created_at'])
    require(stamp.tzinfo is not None, 'cost plan time needs timezone')
    return value


def _call_request(batch, arm, stage, at, messages, injected, retrieved, revision):
    require((batch, arm, stage, at) in CALLS and type(at) is int and type(revision) is int and revision == at // 2 + 1,
            'cost stage outside fixed event schedule')
    messages, injected, retrieved = clone(messages), clone(injected), clone(retrieved)
    require(type(messages) is list and messages and all(type(message) is dict and set(message) == {'role', 'content'}
            and type(message['role']) is str and type(message['content']) is str for message in messages),
            'complete actual cost messages required')
    require(all(type(items) is list and all(type(item) is str and item for item in items)
                for items in (injected, retrieved)), 'cost evidence boundary required')
    return dict(batch=batch, arm=arm, stage=stage, at=at, revision=revision, messages=messages,
                injected=injected, retrieved=retrieved)


def _checked_attempt(row, plan):
    require(type(row) is dict and set(row) == {'request', 'response', 'error_type', 'elapsed_ms', 'source_before',
            'source_after', 'digest'}, 'cost attempt schema')
    require(row['digest'] == fingerprint({key: item for key, item in row.items() if key != 'digest'}),
            'cost attempt changed')
    req = row['request']
    require(req == _call_request(req['batch'], req['arm'], req['stage'], req['at'], req['messages'],
                                req['injected'], req['retrieved'], req['revision']), 'cost request changed')
    response = protocol._response(row['response'])
    require(response['status'] == protocol._status(response, plan['settings']), 'cost completion differs from cap')
    require(row['source_before'] == row['source_after'] == plan['source_candidate_digest'], 'cost source changed')
    require(row['error_type'] in (None, 'callback_timeout', 'callback_error', 'callback_result_invalid') and
            (row['error_type'] is None or response['status'] in ('error', 'timeout')), 'cost error classification')
    require(type(row['elapsed_ms']) in (int, float) and isfinite(row['elapsed_ms']) and row['elapsed_ms'] >= 0,
            'invalid cost callback wall time')
    return row


def summarize(plan, attempts, arms):
    """Recompute accepted engineering evidence and provider usage separately."""
    require(type(attempts) is list and type(arms) is list, 'ordered cost evidence required')
    for row in attempts: _checked_attempt(row, plan)
    keys = [(r['request']['batch'], r['request']['arm'], r['request']['stage'], r['request']['at']) for r in attempts]
    require(len(set(keys)) == len(keys) and keys == sorted(keys, key=CALLS.index), 'duplicate or reordered cost calls')
    require([(row['batch'], row['arm']) for row in arms] == list(ARMS), 'all four cost arm outcomes required')
    validated, all_usage = [], []
    for row in arms:
        batch, arm = row['batch'], row['arm']
        selected = [r for r in attempts if (r['request']['batch'], r['request']['arm']) == (batch, arm)]
        expected = [key for key in CALLS if key[:2] == (batch, arm)]
        require(type(row.get('passed')) is bool and type(row.get('checks')) is dict and
                type(row.get('error_type')) in (str, type(None)), 'cost arm outcome schema')
        require(row.get('calls') == [r['digest'] for r in selected], 'cost arm consumed call inventory differs')
        usable, usage = True, []
        for call in selected:
            response = call['response']
            try: reduced = numeric_usage(response['usage'])
            except (TypeError, ValueError): reduced = None
            usage.append(reduced);all_usage.append(reduced)
            usable = (usable and response['status'] == 'answered' and response['finish']['complete'] is True and
                      response['raw_response'] is not None and reduced is not None)
        complete = [(r['request']['batch'], r['request']['arm'], r['request']['stage'], r['request']['at'])
                    for r in selected] == expected
        calls_by_key = {(r['request']['stage'], r['request']['at']): r for r in selected}
        first = calls_by_key.get(('first', 2))
        first_correct = bool(first and first['response']['status'] == 'answered' and
                             first['response']['answer'].strip() == '7')
        valid = complete and usable and row['passed'] is True and row['error_type'] is None and first_correct
        checks = row['checks']
        expected_checks = {'independent_source_resolve', 'independent_page_readback', 'sql_content_timestamp_references',
                           'canonical_page_verify', 'zero_pending', 'history_write_count', 'actual_hook_count',
                           'correction_first_answer', 'budget_settlement'}
        valid = valid and set(checks) == expected_checks and all(value is True for value in checks.values())
        if valid:
            events = row['events'];writes = 3 if arm == 'A' else 2
            require(type(row['database']) is str and row['database'] and type(row['bank']) is str and row['bank'],
                    'actual cost database and bank identities missing')
            require([e['at'] for e in events] == [0, 2, 4] and [e['revision'] for e in events] == [1, 2, 3] and
                    [e['due'] for e in events] == ([0, 2, 4] if arm == 'A' else [5, 2, 9]) and
                    [e['state'] for e in events] == (['verified'] * 3 if arm == 'A' else ['superseded', 'verified', 'verified']),
                    'cost actual event schedule differs')
            for event in events:
                if event['state'] != 'verified': continue
                require(event['virtual_wait_ms'] == (5000 if arm == 'B' and event['at'] == 4 else 0) and
                        type(event['sql_step_wall_ms']) in (int, float) and event['sql_step_wall_ms'] > 0 and
                        event['combined_ms'] >= event['virtual_wait_ms'], 'cost clock components differ')
                generated = calls_by_key[('refresh', event['at'])]['response']['answer'].strip()
                require(event['readback']['content'].strip() == generated == 'driver / version = ' +
                        ('6' if event['at'] == 0 else '7') and
                        len(event['readback']['references']) == (2 if event['at'] == 4 else 1),
                        'cost generated content and independent readback differ')
            charged = sum(reduced['total'] for call, reduced in zip(selected, usage) if call['request']['stage'] == 'refresh')
            require(all(reduced['total'] <= plan['per_refresh'] for call, reduced in zip(selected, usage)
                        if call['request']['stage'] == 'refresh'), 'cost refresh exceeded registered reservation')
            require(row['maintenance'] == dict(charged=charged, requests=writes, uncertain=0) and
                    charged <= plan['daily_limit'] and row['pending'] == 0 and row['persisted_writes'] == writes and
                    row['hook_calls'] == writes, 'cost actual usage settlement or write counts differ')
        validated.append(dict(batch=batch, arm=arm, passed=bool(valid), first_correct=first_correct,
                              complete=complete, usable=bool(usable), attempted_calls=len(selected)))
    if all(row['passed'] for row in validated):
        require(len({row['database'] for row in arms}) == len({row['bank'] for row in arms}) == 4,
                'cost databases or banks were shared across arms')
    totals = {field: sum(row[field] for row in all_usage) if all_usage and all(row is not None and row[field] is not None
              for row in all_usage) else None for field in ('prompt', 'output', 'total', 'cached', 'uncached', 'reasoning')}
    per_policy = {}
    for arm in 'AB':
        records = [row for row in attempts if row['request']['arm'] == arm]
        parsed = []
        for row in records:
            try: parsed.append(numeric_usage(row['response']['usage']))
            except (ValueError, TypeError): parsed.append(None)
        count = sum(row['first_correct'] for row in validated if row['arm'] == arm)
        total = sum(row['total'] for row in parsed) if parsed and all(row is not None for row in parsed) else None
        per_policy[arm] = dict(calls=len(records), refresh_calls=sum(row['request']['stage'] == 'refresh' for row in records),
                              first_correct=count, first_planned=2, total_tokens=total,
                              tokens_per_correct=total / count if total is not None and count else None)
    return dict(passed=all(row['passed'] for row in validated), arms=validated, planned_calls=14,
                attempted_calls=len(attempts), missing_calls=[list(key) for key in CALLS if key not in keys],
                usage=totals, policies=per_policy, real_model_quality_established=False,
                production_latency_established=False, price=None, provider_bill=None, monetary_savings=None)


class CostCapture:
    def __init__(self, source_files, provider_identity, collector, settings, callback, output, *, check_source, simulated):
        require(callable(callback) and callable(check_source), 'explicit cost callbacks required')
        self.plan = _plan(source_files, provider_identity, collector, settings, simulated)
        self.plan['created_at'] = datetime.now(timezone.utc).isoformat()
        self.plan['digest'] = fingerprint(self.plan)
        self._fixed_plan = clone(self.plan)
        self.callback, self.check_source = callback, check_source
        self.output = Path(output);self.inputs = self.output.with_suffix('.inputs.json')
        self.journal = self.output.with_suffix('.attempts.jsonl')
        require(len({self.output, self.inputs, self.journal}) == 3, 'distinct cost files required')
        if any(path.exists() for path in (self.output, self.inputs, self.journal)):
            raise FileExistsError('refusing to overwrite cost evidence')
        require(check_source() == self.plan['source_candidate_digest'], 'cost source differs before capture')
        with self.inputs.open('x', encoding='utf8') as stream:json.dump(self.plan, stream, ensure_ascii=False, indent=2)
        self._stream = self.journal.open('x', encoding='utf8')
        self.attempts, self._last, self._closed, self._invalid = [], -1, False, False

    def _append(self, value):
        self._stream.write(encode(value) + chr(10));self._stream.flush()

    def invoke(self, batch, arm, stage, at, messages, *, injected, retrieved, revision):
        require(not self._closed and not self._invalid and self.plan == self._fixed_plan, 'cost capture unavailable')
        request = _call_request(batch, arm, stage, at, messages, injected, retrieved, revision)
        index = CALLS.index((batch, arm, stage, at))
        require(index > self._last, 'cost call duplicate or out of order')
        before = self.check_source()
        require(before == self.plan['source_candidate_digest'], 'cost source changed before callback')
        self._last = index
        self._append(dict(event='request', request=request, source=before, plan_digest=self.plan['digest']))
        payload = clone(dict(provider_identity=self.plan['provider_identity'], settings=self.plan['settings'], messages=messages))
        pinned = clone(payload)
        response = dict(status='error', answer='', raw_response=None, provider_request_id=None,
                        finish=dict(reason=None, complete=None), usage=None)
        error = None;start = perf_counter()
        try: actual = self.callback(payload)
        except TimeoutError: response['status'], error = 'timeout', 'callback_timeout'
        except Exception: error = 'callback_error'
        else:
            try: response = protocol._response(actual)
            except (TypeError, ValueError, OverflowError, RecursionError):
                error = 'callback_result_invalid'
                if type(actual) is dict and 'raw_response' in actual:
                    try: response['raw_response'] = clone(actual['raw_response'])
                    except (TypeError, ValueError, OverflowError, RecursionError): pass
        response['status'] = protocol._status(response, self.plan['settings'])
        row = dict(request=request, response=response, error_type=error, elapsed_ms=round((perf_counter()-start)*1000, 3),
                   source_before=before, source_after=self.check_source())
        row['digest'] = fingerprint(row)
        self._append(dict(event='response', attempt=row));self.attempts.append(row)
        try:
            require(payload == pinned and messages == request['messages'] and self.plan == self._fixed_plan,
                    'cost callback changed input')
            _checked_attempt(row, self.plan)
        except BaseException:
            self._invalid = True
            raise
        return clone(row)

    def finish(self, arms):
        require(not self._closed and not self._invalid and self.plan == self._fixed_plan, 'cost capture unavailable')
        require(self.check_source() == self.plan['source_candidate_digest'], 'cost source changed before finish')
        arms = clone(arms);summary = summarize(self.plan, self.attempts, arms)
        self._stream.close();self._closed = True
        body = dict(format=FORMAT, plan=self.plan, attempts=self.attempts, arms=arms, summary=summary,
                    inputs_sha256=protocol.digest(self.inputs), journal_sha256=protocol.digest(self.journal))
        value = dict(body, digest=fingerprint(body))
        with self.output.open('x', encoding='utf8') as stream:json.dump(value, stream, ensure_ascii=False, indent=2)
        return value

    def close(self):
        if not self._closed:self._stream.close();self._closed=True


def read_cost(path):
    path = Path(path);value = protocol._load(path)
    require(type(value) is dict and set(value) == {'format','plan','attempts','arms','summary',
            'inputs_sha256','journal_sha256','digest'} and value['format'] == FORMAT, 'cost receipt schema')
    require(value['digest'] == fingerprint({key:item for key,item in value.items() if key != 'digest'}), 'cost receipt changed')
    plan = _checked_plan(value['plan'])
    inputs, journal = path.with_suffix('.inputs.json'), path.with_suffix('.attempts.jsonl')
    require(protocol._load(inputs) == plan and protocol.digest(inputs) == value['inputs_sha256'] and
            protocol.digest(journal) == value['journal_sha256'], 'cost source files changed')
    events = [json.loads(line, object_pairs_hook=protocol._pairs) for line in journal.read_text(encoding='utf8').splitlines()]
    expected = []
    for row in value['attempts']:
        _checked_attempt(row,plan)
        expected.extend((dict(event='request',request=row['request'],source=row['source_before'],plan_digest=plan['digest']),
                         dict(event='response',attempt=row)))
    require(events == expected, 'cost pending, missing or extra journal events')
    summary = summarize(plan,value['attempts'],value['arms'])
    require(summary == value['summary'] and type(value['summary'].get('passed')) is bool, 'cost score changed')
    return summary
