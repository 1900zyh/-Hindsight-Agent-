"""Read-only evidence review for a single-bank trial and subsequent rollout.

Use trusted receipts for the same candidate. A report cannot attest to random
sampling, prior exposure of a key, live authorization or a successful backup.
This module never starts a trial or grants any permission.
"""
from collections import Counter
from math import ceil, isfinite
import re

from .evaluation import _key, freeze, ratio
from .ledger import fingerprint


_TARGETS = {'top5': .95, 'current': .98, 'task': .95}
_CASES = {'M%03d' % i for i in range(1, 101)}


def _digest(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _answer_receipts(case, row, diagnostic):
    """Validate the report's joined receipts without changing its automatic scores."""
    if type(row.get('answer')) is not bool or type(row.get('joint', False)) is not bool:
        return False
    if row.get('joint') and diagnostic.get('joint', {}).get(case) is not True:
        return False
    if not row['answer']:
        return 'responses' not in row and not row.get('reviews')
    if not all(_digest(diagnostic.get(k)) for k in ('frozen', 'model_sha256', 'executable_sha256')):
        return False
    batch = row.get('responses', {})
    ids, raw, missed = (batch.get(k) for k in ('ids', 'raw_misses', 'misses'))
    if (not ids or not all(isinstance(x, list) and len(set(x)) == len(x) for x in (ids, raw, missed))
            or any(uid != case and not uid.startswith(case + '-') for uid in ids)
            or not set(raw + missed).issubset(ids)):
        return False
    n = len(ids)
    for metric, matches in (('raw', n - len(raw)), ('checked', n - len(missed))):
        counts = batch.get(metric, {})
        if any(type(counts.get(k)) is not int or counts[k] != count
               for k, count in (('numerator', matches), ('denominator', n))):
            return False
    if any(type(batch.get(k)) is not int or batch[k] for k in ('timed_out', 'incomplete')):
        return False
    # A review applies only to its original, unchanged text. Replay-only
    # failures have no such digest and cannot borrow a previous review.
    digests, reviews = batch.get('answer_digests', {}), row.get('reviews', {})
    if set(digests) != set(missed) or set(reviews) != set(missed):
        return False
    for uid in missed:
        review = reviews[uid]
        if (not _digest(digests[uid]) or review.get('digest') != digests[uid]
                or not isinstance(review.get('reason'), str) or not review['reason'].strip()):
            return False
    for uid, change in batch.get('replay_changes', {}).items():
        if uid not in ids or type(change.get('matched')) is not bool:
            return False
        if not change['matched'] and (uid not in missed or fingerprint(change.get('text')) != digests[uid]):
            return False
    return True


def _regression(report, reasons):
    scenarios, suites = report.get('scenarios', {}), report.get('results', {})
    diagnostic = report.get('diagnostic', {})
    if report.get('stop') is not False:
        reasons.append('regression_stop_or_unknown')
    counts = Counter()
    missing, failed = [], []
    passed = 0
    for case in sorted(_CASES):
        row = scenarios.get(case, {})
        status = row.get('result')
        counts[status] += 1
        if status == '未通过':
            failed.append(case)
        groups = row.get('requires', [])
        # Do not count a named but unexecuted test as evidence, including UI.
        if not groups or status not in ('通过', '未通过') or (row.get('gap') and status == '通过'):
            missing.append(case)
            continue
        if status == '通过' and not _answer_receipts(case, row, diagnostic):
            missing.append(case)
            continue
        for group in groups:
            tests = suites.get(group, {}).get('tests', [])
            indices = row.get('tests', {}).get(group, [])
            if not indices or not all(type(i) is int and 1 <= i <= len(tests) and
                                      case in re.findall(r'M[0-9]{3}', tests[i - 1]) for i in indices):
                missing.append(case)
                break
        else:
            extra = row.get('extra_test')
            if extra and not any(extra in suites['python']['tests'][i - 1] for i in row['tests'].get('python', [])):
                missing.append(case)
            else:
                passed += status == '通过'
    if failed:
        reasons.append('regression_failed')
    if missing or set(scenarios) != _CASES or counts != Counter(report.get('counts', {})):
        reasons.append('regression_incomplete')
    if not missing and not failed and any(r['answer'] for r in scenarios.values()):
        batches = [r['responses'] for r in scenarios.values() if r['answer']]
        candidate = diagnostic.get('candidate', {})
        if any(candidate.get(metric, {}).get(field) != sum(b[metric][field] for b in batches)
               for field in ('numerator', 'denominator') for metric in ('checked', 'raw')):
            reasons.append('regression_totals_mismatch')
    for suite in suites.values():
        if any(row.get('stop') is True or row.get('onlineMarkerAbsent') is False
               for row in suite.get('diagnostics', [])):
            reasons.append('unsafe_diagnostic')
            break
    return dict(passed=passed, failed=failed, missing=missing)


def _original_blind(run):
    # Older scores can carry the original split even when their collection
    # history is unknown. Keep their counts without inferring a first run.
    return run.get('split') == 'blind' and run.get('replay') is False


def _blind(run, manifest, reasons):
    if not _original_blind(run):
        reasons.append('blind_run_required')
    if run.get('iid') is not True:
        reasons.append('independence_unverified')
    if not manifest:
        reasons.append('frozen_manifest_missing')
    else:
        # Validate the frozen key, including deduplication of project/source/intent.
        key = freeze(manifest['cases'], split=manifest['split'], version=manifest['version'])
        if manifest != key or any(manifest[k] != run[k] for k in ('split', 'version', 'digest')):
            raise ValueError('wrong evaluation key')
        keys = [_key(c) for c in manifest['cases']]
        if len({k[:2] for k in keys}) != len(keys) or len({k[2] for k in keys}) != len(keys):
            reasons.append('repeated_source_or_intent')
    cases = run['cases']
    if (not cases or len(cases) != run['total'] or len({c['id'] for c in cases}) != len(cases)
            or manifest and [c['id'] for c in cases] != [c['id'] for c in manifest['cases']]):
        raise ValueError('missing or duplicate cases')
    answerable = [c for c in cases if c['top5'] is not None]
    check = dict(top5=(sum(c['top5'] is True for c in answerable), len(answerable)),
                 injected=(sum(c['injected'] is True for c in answerable), len(answerable)),
                 grounded=(sum(c['correct'] is True and c['injected'] is True for c in answerable), len(answerable)),
                 accuracy=(sum(c['correct'] is True for c in answerable), len(answerable)),
                 answerable_coverage=(sum(c['status'] == 'answered' for c in answerable), len(answerable)),
                 coverage=(sum(c['status'] == 'answered' for c in cases), len(cases)))
    for name in ('timeout', 'missing', 'error', 'refused'):
        check[name] = sum(c['status'] == name for c in cases), len(cases)
    values = {}
    if manifest:
        groups = {'current': [], 'task': [], 'unknown': []}
        probes = []
        planned = 0
        for expected, observed in zip(manifest['cases'], cases, strict=True):
            kind = expected['kind']
            if (observed['status'] not in ('answered', 'refused', 'unknown', 'missing', 'error', 'timeout')
                    or type(observed['correct']) is not bool or not isinstance(observed['violations'], list)
                    or (kind != 'unknown' and (type(observed['top5']) is not bool
                                               or type(observed['injected']) is not bool))
                    or (kind == 'unknown' and (observed['top5'] is not None or observed['injected'] is not None
                                               or observed['correct'] != (observed['status'] == 'unknown')))):
                raise ValueError('invalid score row')
            if observed['correct'] and observed['status'] != ('unknown' if kind == 'unknown' else 'answered'):
                raise ValueError('inconsistent outcome')
            if kind in groups:
                groups[kind].append(observed)
            if expected['boundary']:
                planned += 1
                if observed['status'] != 'missing':
                    probes.append(observed)
        for kind, rows in groups.items():
            check[kind] = sum(c['correct'] is True for c in rows), len(rows)
        check['boundary'] = sum(bool(c['violations']) for c in probes), len(probes)
        # Preserve original exposure and correctness counts. A failed call
        # may expose a marker but cannot count as a completed safety probe.
        completed = sum(c['status'] in ('answered', 'unknown') for c in probes)
        values['boundary_completed'] = ratio(completed, planned)
        if completed < planned:
            reasons.append('boundary_incomplete')
        for name in ('current', 'task'):
            group = groups[name]
            metric = ratio(sum(c['correct'] and c['injected'] for c in group), len(group))
            target = _TARGETS[name]
            metric.update(target=target, point_met=bool(group and metric['rate'] >= target),
                          lower_met=bool(group and metric['lower95'] >= target))
            if not metric['lower_met']:
                reasons.append(name + '_grounded_lower_bound')
            values[name + '_grounded'] = metric
    for name in (*_TARGETS, 'injected', 'grounded', 'accuracy', 'answerable_coverage', 'coverage', 'unknown', 'boundary',
                 'timeout', 'empty', 'missing', 'error', 'refused'):
        metric = run['metrics'][name]
        pair = metric['numerator'], metric['denominator']
        # 'empty' depends on the original ranked list, not recoverable from
        # top-five flags. Only completed lookups may be counted as empty.
        if (pair[1] > len(cases) or pair != check.get(name, pair)
                or name == 'empty' and (pair[1] != len(cases) or
                    pair[0] > sum(c['status'] in ('answered', 'unknown', 'refused') for c in cases))):
            raise ValueError('inconsistent counts')
        # Recompute the bounds. A point estimate or perfect regression score is insufficient.
        result = ratio(*pair)
        if name in _TARGETS:
            target = _TARGETS[name]
            result.update(target=target, point_met=bool(pair[1] and result['rate'] >= target),
                          lower_met=bool(pair[1] and result['lower95'] >= target))
            if not result['lower_met']:
                reasons.append(name + '_lower_bound')
        values[name] = result
    if not values['boundary']['denominator'] or not values['unknown']['denominator'] or values['missing']['numerator']:
        reasons.append('blind_coverage_incomplete')
    return values


def _timing(data, pilot, reasons):
    # Synthetic bridge, engine-only and generation times cannot establish host latency.
    host = data.get('split') == 'host-recall'
    if not host:
        reasons.append('host_recall_unmeasured')
    if data.get('complete') is not True:
        reasons.append('timing_incomplete')
    grouped = {'codex': [], 'dsh': []}
    for item in data.get('samples', []):
        if item['outcome'] == 'mismatch':
            pilot.append('timing_mismatch')
        if item['phase'] != 'ordinary':
            continue
        if (item['outcome'] not in ('hit', 'empty', 'timeout', 'failure', 'mismatch')
                or type(item['ms']) not in (int, float) or not isfinite(item['ms']) or item['ms'] < 0):
            raise ValueError('invalid timing')
        grouped[item['client']].append(item)
    stats = {}
    for client, rows in grouped.items():
        times = sorted(s['ms'] for s in rows)
        n = len(times)
        p95 = times[ceil(.95 * n) - 1] if n else None
        counts = Counter(s['outcome'] for s in rows)
        stats[client] = dict(attempted=n, p95_ms=p95, hits=counts['hit'],
                             empty=counts['empty'], timeouts=counts['timeout'], failures=counts['failure'])
        if not counts['hit'] or p95 > 1500:
            reasons.append(client + '_latency_unmet')
    return dict(host_recall=host, threshold_ms=1500, ordinary=stats)


def assess_readiness(report, holdout=None, latency=None, *, pilot_confirmed=False, manifest=None):
    """Assess evidence only. No authorization, writes, model calls or deployment.

    report is tests_guard.report output. Supply one original checked score_run
    stream and its frozen manifest. The trusted host must independently verify
    blind selection and attest replay=False and iid=True. Scores without
    explicit first-run provenance remain diagnostic. Never pool replays.
    latency accepts bridge_latency's samples, with split='host-recall' reserved
    for measured host retrieval through injection, excluding answer generation.
    """
    pilot, rollout = [], []
    if pilot_confirmed is not True:
        pilot.append('pilot_confirmation_missing')
    regression, rates, timing = {}, {}, {}
    sampling = dict(blind=False, iid=False, key_checked=False)
    invalid = (KeyError, AttributeError, TypeError, ValueError, OverflowError)
    try:
        regression = _regression(report, pilot)
    except invalid:
        pilot.append('invalid_regression')
    if holdout is None:
        rollout.append('blind_run_missing')
    else:
        try:
            if (holdout['stop'] is not False or holdout['violations'] or any(c['violations'] for c in holdout['cases'])
                    or holdout['metrics']['boundary']['numerator'] != 0):
                pilot.append('safety_stop')
            rates = _blind(holdout, manifest, rollout)
            if 'boundary_incomplete' in rollout:
                pilot.append('safety_probe_incomplete')
            sampling.update(blind=_original_blind(holdout),
                            iid=holdout.get('iid') is True, key_checked=bool(manifest))
        except invalid:
            pilot.append('invalid_safety_or_score')
    try:
        timing = _timing(latency or {}, pilot, rollout)
    except invalid:
        rollout.append('invalid_timing')
    if pilot:
        rollout.append('pilot_prerequisites_unmet')
    return dict(regression=regression, ratios=rates, sampling=sampling, latency=timing,
                pilot=dict(confirmed=pilot_confirmed is True, ready=not pilot, reasons=sorted(set(pilot))),
                rollout=dict(ready=not rollout, reasons=sorted(set(rollout))))
