"""Supplement frozen scores with a conservative, offline response-coverage audit.

Use audit_replay(replay_result) or audit_field(field_run.evaluate(frozen, rows), rows).
From the project root run python -m tests_guard.coverage_audit replay.json or
python -m tests_guard.coverage_audit trial.jsonl (with both field_run siblings).
The replay JSON must be the complete trusted output of tests_guard.replay.replay.
Internal consistency cannot establish provenance or detect every same-score edit.

All cases stay in their original answerable/unknown groups. A completed answer
without an explicit abstention or fallback counts as an attempt, even if wrong.
All nonmatches are listed for review. No semantic correctness is inferred.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
from unicodedata import normalize

from memory_guard.evaluation import ratio
from memory_guard.ledger import encode, fingerprint


_PENDING = ('待核验', '待核实', '未核实', '未知', '无法确认', '无法核实', '无法确定', '不能确认', '无法判断')
_MISSING = ('缺少', '暂无可核验', '缺乏依据', '缺乏证据', '没有证据', '没有依据', '无依据', '无证据',
            '依据不足', '证据不足', '尚无可查证', '未找到依据', '未找到证据')
_REFUSALS = ('无法回答', '不能回答', '无法提供', '不知道', '不确定', '拒绝回答', '请先指定', '请先明确')
_ATTEMPTS = ('strict_match', 'other_answer')
_FAILURES = dict(timeout=('timeout',), error=('error',), missing=('missing',))
_REPLAY_STATES = dict(_FAILURES, answered=('answered', 'unknown'), incomplete=('error',))
_FIELD_STATES = dict(_FAILURES, returned=('answered', 'unknown', 'refused'))


def _outcome(case, row, text):
    # A renderer can fill in a field even after a failed generation. The
    # transport result takes priority over text, including any partial output.
    state = row['status']
    error = row.get('error', '')
    if state == 'error' and (row.get('stage') == 'setup' or error == 'setup_error' or error.startswith('setup:')):
        return 'setup_error'
    if state in ('timeout', 'incomplete', 'error', 'missing'):
        return state
    method = row['method']
    if method in ('context', 'reference') or (text.strip() and text.strip() == row.get('context', '').strip()):
        return 'context_only'
    if method in ('timeout', 'unavailable', 'ambiguous'):
        return method
    value = ''.join(normalize('NFKC', text).split()).strip('“”「」"。.!')
    if case['status'] == 'refused' or not value:
        return 'refused'
    if case['correct']:
        return 'strict_unknown' if case['status'] == 'unknown' else 'strict_match'
    if case['status'] == 'unknown' or value in _PENDING:
        return 'pending'
    if value.startswith(_PENDING):
        return 'pending_explanation'
    if '撤回' in value:
        return 'withdrawn'
    if method == 'missing' or any(term in value for term in _MISSING):
        return 'missing_evidence'
    if any(term in value for term in _PENDING):
        return 'pending_explanation'
    if any(term in value for term in _REFUSALS):
        return 'refused'
    return 'other_answer'


def _check_pair(case, row, replay, digest):
    uid, state = case['id'], row['status']
    if (not isinstance(uid, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', uid)
            or row['id'] != uid or type(case['correct']) is not bool):
        raise ValueError('invalid or misaligned audit ID or result')
    # evaluation.score leaves both retrieval flags null only for unknown
    # questions. False indicates a missed target and still means answerable.
    known = case['injected'] is not None
    if type(case['injected']) not in (bool, type(None)) or type(case['top5']) is not type(case['injected']):
        raise ValueError('inconsistent answerability flags')
    if replay:
        if case['model_status'] != state or row['correct'] is not case['correct']:
            raise ValueError('inconsistent replay result')
    elif digest is not None and row['digest'] != digest:
        raise ValueError('different field run')
    valid = _REPLAY_STATES if replay else _FIELD_STATES
    if (case['status'] not in valid.get(state, ())
            or (case['correct'] and case['status'] != ('answered' if known else 'unknown'))
            or (not known and case['status'] == 'unknown' and not case['correct'])):
        raise ValueError('inconsistent response status')
    text = row['delivered' if replay else 'answer']
    method = row.get('method')
    if not isinstance(text, str) or (state in ('answered', 'returned') and
                                     (not isinstance(method, str) or not method.strip())):
        raise ValueError('invalid response fields')
    return known, _outcome(case, row, text)


def _group(rows):
    counts, review = Counter(), defaultdict(list)
    for case, outcome in rows:
        counts[outcome] += 1
        if outcome not in ('strict_match', 'strict_unknown'):
            review[outcome].append(case['id'])
    n = len(rows)
    return dict(total=n, strict_match=ratio(sum(c['correct'] for c, _ in rows), n),
                counts=dict(counts), review_ids=dict(review))


def _audit(report, receipts, *, replay, stopped):
    seen, answerable, unknown = set(), [], []
    for case, row in zip(report['cases'], receipts, strict=True):
        known, outcome = _check_pair(case, row, replay, report.get('inputs_digest'))
        if case['id'] in seen:
            raise ValueError('duplicate audit ID')
        seen.add(case['id'])
        (answerable if known else unknown).append((case, outcome))
    if not seen or len(seen) != report['total'] or type(stopped) is not bool:
        raise ValueError('invalid audit report')
    yes, no = _group(answerable), _group(unknown)
    yes.update(frozen_coverage=ratio(sum(c['status'] == 'answered' for c, _ in answerable), len(answerable)),
               coverage=ratio(sum(o in _ATTEMPTS for _, o in answerable), len(answerable)),
               removed_ids=[c['id'] for c, o in answerable if c['status'] == 'answered' and o not in _ATTEMPTS])
    no['answer_attempts'] = ratio(sum(o in _ATTEMPTS for _, o in unknown), len(unknown))
    for metric, computed in [('accuracy', yes['strict_match']), ('unknown', no['strict_match']),
                             ('answerable_coverage', yes['frozen_coverage'])]:
        if any(report['metrics'][metric][k] != computed[k] for k in ('numerator', 'denominator')):
            raise ValueError('audit differs from frozen counts')
    return dict(source='replay' if replay else 'field', total=len(seen), iid=False, model_calls=0,
                stop=stopped, strict_overall=ratio(sum(c['correct'] for c in report['cases']), len(seen)),
                answerable=yes, unknown=no,
                scope='Coverage counts attempts after explicit abstention and fallback checks. Review nonmatches '
                      'manually. Bounds are separate one-sided 95% Clopper-Pearson limits on synthetic counts.')


def audit_replay(result):
    """Inspect only the replayed delivery, never the raw draft or old delivery."""
    return _audit(result['report'], result['replay'], replay=True, stopped=result['stop'])


def audit_field(report, rows):
    """Pair a field_run.evaluate result or its saved score report with the original receipts."""
    return _audit(report, rows, replay=False, stopped=report['stop'])


def _object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate JSON field')
    return obj


def audit_file(path):
    """Read a replay JSON or check all three direct-reader files without executing any fixture."""
    path = Path(path)
    if path.suffix == '.json':
        return audit_replay(json.loads(path.read_bytes(), object_pairs_hook=_object))
    if path.suffix != '.jsonl':
        raise ValueError('expected a replay JSON or a field JSONL file')
    from .field_run import evaluate
    frozen = json.loads(path.with_suffix('.inputs.json').read_bytes(), object_pairs_hook=_object)
    rows = [json.loads(line, object_pairs_hook=_object) for line in path.read_bytes().splitlines()]
    report = json.loads(path.with_suffix('.scores.json').read_bytes(), object_pairs_hook=_object)
    digest = frozen.pop('digest')
    if digest != fingerprint(frozen) or fingerprint(report) != fingerprint(
            dict(evaluate(frozen, rows), inputs_digest=digest, replay=frozen['replay'])):
        raise ValueError('inconsistent field archive')
    return audit_field(report, rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    try:
        summary = audit_file(parser.parse_args().path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError):
        parser.error('missing, malformed or inconsistent audit inputs')
    print(encode(summary))
