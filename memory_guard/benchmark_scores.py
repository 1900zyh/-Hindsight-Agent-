"""Read-only scoring of recorded external session retrieval attempts.

Call this only after retrieval has finished. Gold is used exclusively here.
This module never reads files, ranks sessions, contacts a service or executes
source text. The returned attempts contain private identifiers and belong in
private local artifacts. The summary contains aggregate diagnostics only.
"""
from collections import Counter
import math
import statistics


TOP_K = 5
STATUSES = frozenset({'ok', 'empty', 'timeout', 'error'})


class ScoreValidationError(ValueError):
    """A schema-only error which never echoes source field values."""


def _require(condition, message):
    if not condition:
        raise ScoreValidationError(message)


def _identifiers(value, message):
    _require(isinstance(value, list) and
             all(isinstance(item, str) and bool(item) for item in value), message)
    return value


def _rate(numerator, denominator):
    return {'numerator': numerator, 'denominator': denominator,
            'rate': numerator / denominator if denominator else None}


def _elapsed(value):
    _require(type(value) in (int, float), 'elapsed_ms must be a finite nonnegative number')
    try:
        result = float(value)
    except (OverflowError, ValueError):
        raise ScoreValidationError('elapsed_ms must be a finite nonnegative number') from None
    _require(math.isfinite(result) and result >= 0,
             'elapsed_ms must be a finite nonnegative number')
    return result


def _latency(samples):
    ordered = sorted(samples)
    count = len(samples)
    return {
        'samples': list(samples), 'count': count,
        'min': ordered[0], 'max': ordered[-1],
        'mean': statistics.mean(samples),
        'p50': ordered[math.ceil(count * 0.50) - 1],
        'p95': ordered[math.ceil(count * 0.95) - 1],
        'percentile_method': 'nearest rank',
        'includes_all_attempt_statuses': True,
    }


def score_recordings(records, rankings):
    """Compare one complete set of recorded rankings with supplied gold.

    Both arguments must be nonempty lists or tuples of objects. Records need
    question_id, haystack_session_ids and answer_session_ids. No question,
    answer or conversation bodies are accessed. Repeated candidate IDs are
    allowed because a supplied dataset may repeat an identical session.

    Each ranking needs question_id, status, retrieved and elapsed_ms. Retrieved
    contains at most five unique IDs from that question's candidate sessions.
    Every question must occur exactly once in each argument. An ok attempt
    needs a nonempty ranking. An empty attempt needs an empty ranking. Error
    and timeout attempts may retain partial results for audit, but score zero.
    Every attempt, including failures, needs a finite nonnegative latency.

    Questions ending in _abs are excluded from retrieval denominators. Their
    gold may refer to absent sessions. No refusal quality is evaluated. Other
    questions need nonempty, unique gold contained in their candidate sessions.

    Returns a public-safe summary and identifier-only private attempts, in
    records order. No inputs are modified. Dataset-specific counts and frozen
    artifact verification are responsibilities of the caller.
    """
    _require(isinstance(records, (list, tuple)) and bool(records),
             'records must be a nonempty sequence')
    _require(isinstance(rankings, (list, tuple)),
             'rankings must be a sequence')
    _require(len(records) == len(rankings), 'recording count differs from records')
    gold_records = {}
    for record in records:
        _require(isinstance(record, dict), 'record must be an object')
        qid = record.get('question_id')
        _require(isinstance(qid, str) and bool(qid), 'invalid question identifier')
        _require(qid not in gold_records, 'duplicate record question identifier')
        candidates = _identifiers(record.get('haystack_session_ids'),
                                  'invalid candidate session identifiers')
        gold = _identifiers(record.get('answer_session_ids'),
                            'invalid gold session identifiers')
        _require(len(set(gold)) == len(gold), 'duplicate gold session identifiers')
        abstention = qid.endswith('_abs')
        if not abstention:
            _require(bool(gold), 'answerable question has no gold sessions')
            _require(set(gold).issubset(candidates), 'gold session absent from candidates')
        gold_records[qid] = (set(candidates), set(gold), abstention)

    recordings = {}
    for ranking in rankings:
        _require(isinstance(ranking, dict), 'recording must be an object')
        qid = ranking.get('question_id')
        _require(isinstance(qid, str) and bool(qid), 'invalid recording question identifier')
        _require(qid in gold_records, 'unknown recording question identifier')
        _require(qid not in recordings, 'duplicate recording question identifier')
        status = ranking.get('status')
        _require(isinstance(status, str) and status in STATUSES, 'invalid recording status')
        retrieved = _identifiers(ranking.get('retrieved'),
                                 'invalid retrieved session identifiers')
        _require(len(retrieved) <= TOP_K, 'ranking exceeds top five')
        _require(len(set(retrieved)) == len(retrieved), 'duplicate retrieved session identifiers')
        _require(set(retrieved).issubset(gold_records[qid][0]),
                 'unknown retrieved session identifier')
        _require(status != 'ok' or bool(retrieved), 'ok status requires retrieved sessions')
        _require(status != 'empty' or not retrieved, 'empty status requires an empty ranking')
        recordings[qid] = (status, tuple(retrieved), _elapsed(ranking.get('elapsed_ms')))
    _require(set(recordings) == set(gold_records), 'recording question set differs from records')

    totals, statuses = Counter(), Counter()
    attempts, samples = [], []
    for qid, (_, gold, abstention) in gold_records.items():
        status, retrieved, elapsed_ms = recordings[qid]
        statuses[status] += 1
        samples.append(elapsed_ms)
        if abstention:
            totals['abstention'] += 1
            score = {'abstention': True, 'any_gold_hit': None, 'all_gold_hit': None,
                     'evidence_hits': None, 'evidence_total': None}
        else:
            hits = len(gold.intersection(retrieved)) if status == 'ok' else 0
            score = {'abstention': False, 'any_gold_hit': hits > 0,
                     'all_gold_hit': hits == len(gold),
                     'evidence_hits': hits, 'evidence_total': len(gold)}
            totals['answerable'] += 1
            for field in ('any_gold_hit', 'all_gold_hit', 'evidence_hits', 'evidence_total'):
                totals[field] += score[field]
        attempts.append({'question_id': qid, 'status': status,
                         'retrieved': list(retrieved), 'elapsed_ms': elapsed_ms,
                         'score': score})
    summary = {
        'classification': 'external retrieval diagnostic',
        'formal_acceptance': False, 'iid': False,
        'training_contamination': 'unknown',
        'final_answer_evaluation': False, 'top_k': TOP_K,
        'questions': len(gold_records), 'answerable_questions': totals['answerable'],
        'status_counts': {status: statuses[status] for status in sorted(STATUSES)},
        'any_gold_hit_at_5': _rate(totals['any_gold_hit'], totals['answerable']),
        'all_gold_hit_at_5': _rate(totals['all_gold_hit'], totals['answerable']),
        'evidence_recall_at_5': _rate(totals['evidence_hits'], totals['evidence_total']),
        'evidence_aggregation': 'micro across all answerable questions',
        'abstention': {'questions': totals['abstention'],
                       'evaluated_for_refusal': False, 'refusal_success_claimed': False},
        'failure_policy': 'empty, timeout and error attempts score zero and remain in answerable denominators',
        'partial_failure_results': 'retained in private attempts and excluded from evidence hits',
        'latency_ms': _latency(samples),
        'attempts_private': True,
        'limitations': [
            'External diagnostic with unknown training contamination and prior exposure.',
            'Retrieval metrics do not establish answer accuracy or refusal quality.',
            'Candidate sessions are limited to each supplied record.',
            'Dataset counts, provenance and frozen artifacts must be verified by the caller.',
        ],
    }
    return {'summary': summary, 'attempts': attempts}
