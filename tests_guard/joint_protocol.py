"""Provider-neutral joint diagnostics captured by an explicit trusted engine host.

This module performs no network request and creates no engine. The host runs
its actual isolated engine and calls invoke at its model boundary. Source and
engine receipts are trusted declarations checked for consistency, not remote
authenticity, blindness, production use or an immutable provider revision.
"""
from datetime import datetime, timezone
from pathlib import Path
from math import isfinite
from time import perf_counter
import json

from . import answer_protocol as answers
from memory_guard.ledger import fingerprint, encode

FORMAT = 'memory-guard-joint-protocol-v1'
STAGES = (('M086', 'redraft'), ('M042', 'timeline'), ('M017', 'initial'),
          ('M017', 'before-merge-same'), ('M017', 'before-merge-new'),
          ('M017', 'before-restore-same'), ('M017', 'before-restore-new'),
          ('M017', 'after-restore-same'), ('M017', 'after-restore-new'),
          ('M017', 'after-loss-same'), ('M017', 'after-loss-new'))
CHECKS = {
    'M086': ('oldPageQuarantined', 'initialDraftBlocked', 'fullRedraft',
             'verifiedAfterReopen', 'oneWrite', 'modelTextSaved'),
    'M042': ('twoDates', 'correctPast', 'correctCurrent', 'target', 'references',
             'independentReadback', 'acceptedOnce', 'oneWrite', 'modelTextSaved'),
    'M017': ('allStages', 'initial', 'before-merge-same', 'before-merge-new',
             'before-restore-same', 'before-restore-new', 'after-restore-same',
             'after-restore-new', 'after-loss-same', 'after-loss-new'),
}
require = answers._require
clone = answers._json_copy


def freeze_joint_inputs(frozen):
    """Freeze provider, source candidate and every planned stage before running."""
    frozen = answers._checked_frozen(frozen)
    value = dict(format=FORMAT, answer_freeze_digest=frozen['digest'],
                 source_candidate_digest=frozen['source_candidate_digest'],
                 provider_binding=frozen['provider_binding'],
                 provider_identity=clone(frozen['provider_identity']),
                 collector=clone(frozen['collector']), settings=clone(frozen['settings']),
                 stages=[list(stage) for stage in STAGES],
                 timing_scope='engine_model_callback',
                 created_at=datetime.now(timezone.utc).isoformat())
    return dict(value, digest=fingerprint(value))


def _plan(plan, frozen):
    value = clone(plan)
    body = {key: item for key, item in value.items() if key != 'digest'}
    require(value.get('digest') == fingerprint(body), 'joint plan changed')
    expected = freeze_joint_inputs(frozen)
    expected['created_at'] = value.get('created_at')
    expected['digest'] = fingerprint({key: item for key, item in expected.items() if key != 'digest'})
    require(value == expected, 'joint provider, stages or source differs from frozen answers')
    stamp = datetime.fromisoformat(value['created_at'])
    require(stamp.tzinfo is not None, 'joint plan time needs timezone')
    return value


def _request(scenario, stage, request, boundary):
    request, boundary = clone(request), clone(boundary)
    require((scenario, stage) in STAGES and type(request) is dict and
            type(request.get('messages')) is list and request['messages'], 'unexpected engine model stage')
    require(all(type(message) is dict and set(message) == {'role', 'content'} and
                type(message['role']) is str and type(message['content']) is str
                for message in request['messages']), 'complete actual model messages required')
    require(type(boundary) is dict and set(boundary) == {'injected', 'retrieved'} and
            all(type(boundary[key]) is list and all(type(item) is str and item for item in boundary[key])
                for key in ('injected', 'retrieved')), 'actual evidence boundary required')
    return dict(scenario=scenario, stage=stage, request=request, boundary=boundary,
                request_digest=fingerprint(request), boundary_digest=fingerprint(boundary))


def _checked_attempt(row, plan):
    require(type(row) is dict and set(row) == {'request', 'response', 'error_type', 'elapsed_ms',
            'source_before', 'source_after', 'digest'}, 'joint attempt schema')
    body = {key: item for key, item in row.items() if key != 'digest'}
    require(row['digest'] == fingerprint(body), 'joint attempt changed')
    req = row['request']
    require(req == _request(req['scenario'], req['stage'], req['request'], req['boundary']),
            'joint request changed')
    answers._response(row['response'])
    require(row['response']['status'] == answers._status(row['response'], plan['settings']),
            'joint completion status differs from cap or finish')
    require(row['source_before'] == row['source_after'] == plan['source_candidate_digest'],
            'joint candidate changed during actual callback')
    require(row['error_type'] in (None, 'callback_timeout', 'callback_error', 'callback_result_invalid') and
            (row['error_type'] is None or row['response']['status'] in ('error', 'timeout')),
            'joint failure classification')
    require(type(row['elapsed_ms']) in (int, float) and isfinite(row['elapsed_ms']) and row['elapsed_ms'] >= 0,
            'invalid callback duration')
    return row


def _outcomes(engine, attempts, plan):
    require(type(engine) is dict and type(engine.get('diagnostics')) is list and
            type(engine.get('simulated')) is bool, 'actual engine receipt required')
    by_stage = {(r['request']['scenario'], r['request']['stage']): r for r in attempts}
    require(len(by_stage) == len(attempts), 'duplicate model stage')
    order = [STAGES.index(key) for key in by_stage]
    require(order == sorted(order), 'actual model stages reordered')
    rows, setup_failures = {}, set()
    for row in engine['diagnostics']:
        require(type(row) is dict, 'engine diagnostic schema')
        case = row.get('scenario')
        if case == 'setup':
            require(row.get('passed') is False and type(row.get('affected')) is list and
                    all(case in CHECKS for case in row['affected']), 'invalid engine setup failure')
            setup_failures.update(row['affected'])
            continue
        require(case in CHECKS and case not in rows, 'unexpected or duplicate engine scenario')
        require(type(row.get('passed')) is bool and type(row.get('skipped')) is bool and
                type(row.get('errors')) is list and type(row.get('checks')) is dict and
                type(row.get('requests')) is list, 'complete engine scenario result required')
        rows[case] = row
        observed = []
        for call in row['requests']:
            key = (case, call['stage'])
            require(key in by_stage and key not in observed, 'engine call has no unique captured attempt')
            observed.append(key)
            captured = by_stage[key]
            require(call['request'] == captured['request']['request'] and
                    all(call[k] == captured['request']['boundary'][k] for k in ('injected', 'retrieved')),
                    'engine request or injected evidence differs from captured actual boundary')
            response = captured['response']
            require(call['output'] == response['answer'] and call['status'] == response['status'] and
                    call['finish_reason'] == response['finish']['reason'] and call['usage'] == response['usage'],
                    'engine did not consume this captured model result')
        require(set(observed) == {key for key in by_stage if key[0] == case},
                'captured model attempt omitted from engine result')
    require(all(key[0] in rows for key in by_stage), 'captured scenario missing from engine diagnostics')
    outcomes = {}
    for case, checks in CHECKS.items():
        row = rows.get(case)
        planned = [key for key in STAGES if key[0] == case]
        present = [key for key in by_stage if key[0] == case]
        complete = present == planned
        usable = all(by_stage[key]['response']['status'] == 'answered' and
                     by_stage[key]['response']['finish']['complete'] is True and
                     by_stage[key]['response']['raw_response'] is not None for key in present)
        valid = bool(row and complete and usable and not engine['simulated'] and
                     case not in setup_failures and row['passed'] is True and row['skipped'] is False and not row['errors'] and
                     all(row['checks'].get(key) is True for key in checks))
        if case == 'M017' and complete:
            valid = valid and all(by_stage[key]['response']['answer'].strip() ==
                ('6' if key[1] == 'initial' else '待核验' if 'loss' in key[1] else '7') for key in planned)
        outcomes[case] = valid
    return outcomes


class JointCapture:
    """One new run, with actual request records flushed before model callbacks.

    check_source returns the independently computed current candidate digest.
    The actual engine host supplies stage, request, injection and result receipts.
    It must preserve raw replies and failures when adapting the callback result.
    """
    def __init__(self, frozen, callback, output, *, check_source):
        require(callable(callback) and callable(check_source), 'explicit owned callbacks required')
        self.plan = freeze_joint_inputs(frozen)
        self.output = Path(output)
        self.inputs = self.output.with_suffix('.inputs.json')
        self.journal = self.output.with_suffix('.attempts.jsonl')
        require(len({self.output, self.inputs, self.journal}) == 3, 'distinct joint paths required')
        if any(path.exists() for path in (self.output, self.inputs, self.journal)):
            raise FileExistsError('refusing to replace an earlier joint run')
        self.callback, self.check_source = callback, check_source
        self.attempts, self._last, self._closed = [], -1, False
        self._invalid, self._frozen = False, clone(frozen)
        require(check_source() == self.plan['source_candidate_digest'], 'joint source differs before collection')
        with self.inputs.open('x', encoding='utf8') as stream:
            json.dump(self.plan, stream, ensure_ascii=False, indent=2)
        self._stream = self.journal.open('x', encoding='utf8')

    def _append(self, event):
        self._stream.write(encode(event) + chr(10))
        self._stream.flush()

    def invoke(self, scenario, stage, request, *, injected, retrieved):
        require(not self._closed and not self._invalid, 'joint capture closed or invalidated')
        record = _request(scenario, stage, request, dict(injected=injected, retrieved=retrieved))
        index = STAGES.index((scenario, stage))
        require(index > self._last, 'duplicate or out-of-order joint call')
        before = self.check_source()
        require(before == self.plan['source_candidate_digest'], 'joint source changed before callback')
        self._last = index
        self._append(dict(event='request', request=record, source=before, plan_digest=self.plan['digest']))
        payload = clone(dict(provider_identity=self.plan['provider_identity'], settings=self.plan['settings'],
                             messages=record['request']['messages']))
        pinned = clone(payload)
        response = dict(status='error', answer='', raw_response=None, provider_request_id=None,
                        finish=dict(reason=None, complete=None), usage=None)
        error = None
        start = perf_counter()
        try:
            actual = self.callback(payload)
        except TimeoutError:
            response['status'], error = 'timeout', 'callback_timeout'
        except Exception:
            error = 'callback_error'
        else:
            try:
                response = answers._response(actual)
            except (TypeError, ValueError, OverflowError, RecursionError):
                error = 'callback_result_invalid'
                if type(actual) is dict and 'raw_response' in actual:
                    try:
                        response['raw_response'] = clone(actual['raw_response'])
                    except (TypeError, ValueError, OverflowError, RecursionError):
                        pass
        response['status'] = answers._status(response, self.plan['settings'])
        row = dict(request=record, response=response, error_type=error,
                   elapsed_ms=round((perf_counter() - start) * 1000, 3),
                   source_before=before, source_after=self.check_source())
        row['digest'] = fingerprint(row)
        self._append(dict(event='response', attempt=row))
        self.attempts.append(row)
        try:
            require(payload == pinned and request == record['request'], 'joint callback changed actual input')
            _plan(self.plan, self._frozen)
            _checked_attempt(row, self.plan)
        except BaseException:
            self._invalid = True
            raise
        return clone(response)

    def finish(self, engine):
        require(not self._closed and not self._invalid, 'joint capture already finished or invalidated')
        _plan(self.plan, self._frozen)
        require(self.check_source() == self.plan['source_candidate_digest'], 'joint source changed before finish')
        engine = clone(engine)
        outcomes = _outcomes(engine, self.attempts, self.plan)
        self._stream.close()
        self._closed = True
        body = dict(format=FORMAT, plan=self.plan, attempts=self.attempts, engine=engine, outcomes=outcomes,
                    planned_attempts=len(STAGES), captured_attempts=len(self.attempts),
                    missing_stages=[list(key) for key in STAGES if key not in
                        {(r['request']['scenario'], r['request']['stage']) for r in self.attempts}],
                    inputs_sha256=answers.digest(self.inputs), journal_sha256=answers.digest(self.journal))
        result = dict(body, digest=fingerprint(body))
        with self.output.open('x', encoding='utf8') as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
        return result

    def close(self):
        if not self._closed:
            self._stream.close()
            self._closed = True


def read_joint(path, frozen):
    """Read the preserved complete run without a model or engine invocation."""
    path = Path(path)
    value = answers._load(path)
    expected_fields = {'format', 'plan', 'attempts', 'engine', 'outcomes', 'planned_attempts',
                       'captured_attempts', 'missing_stages', 'inputs_sha256', 'journal_sha256', 'digest'}
    require(type(value) is dict and set(value) == expected_fields and value['format'] == FORMAT,
            'unsupported provider joint receipt')
    require(value['digest'] == fingerprint({k: v for k, v in value.items() if k != 'digest'}),
            'joint artifact changed')
    plan = _plan(value['plan'], frozen)
    inputs, journal = path.with_suffix('.inputs.json'), path.with_suffix('.attempts.jsonl')
    require(answers._load(inputs) == plan and answers.digest(inputs) == value['inputs_sha256'] and
            answers.digest(journal) == value['journal_sha256'], 'joint original files changed')
    require(type(value['attempts']) is list, 'joint attempts must be ordered')
    attempts = [_checked_attempt(row, plan) for row in value['attempts']]
    events = [json.loads(line, object_pairs_hook=answers._pairs) for line in journal.read_text(encoding='utf8').splitlines()]
    expected_events = []
    for row in attempts:
        expected_events.extend([dict(event='request', request=row['request'], source=row['source_before'],
                                     plan_digest=plan['digest']), dict(event='response', attempt=row)])
    require(events == expected_events, 'pending, missing or additional joint attempts remain')
    outcomes = _outcomes(value['engine'], attempts, plan)
    missing = [list(key) for key in STAGES if key not in
               {(r['request']['scenario'], r['request']['stage']) for r in attempts}]
    require(type(value['outcomes']) is dict and set(value['outcomes']) == set(CHECKS) and
            all(type(v) is bool for v in value['outcomes'].values()) and value['outcomes'] == outcomes and
            type(value['planned_attempts']) is int and
            value['planned_attempts'] == len(STAGES) and type(value['captured_attempts']) is int and
            value['captured_attempts'] == len(attempts) and value['missing_stages'] == missing,
            'joint score or planned denominator changed')
    return outcomes
