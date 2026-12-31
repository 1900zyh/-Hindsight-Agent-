"""Read-only evidence review for a single-bank trial and subsequent rollout.

Use trusted receipts for the same candidate. A report cannot attest to random
sampling, prior exposure of a key, live authorization or a successful backup.
This module never starts a trial or grants any permission.
"""
from collections import Counter, defaultdict
from math import ceil, isfinite
import re

from .evaluation import _VIOLATIONS, _key, freeze, ratio
from .ledger import fingerprint


_TARGETS = {'top5': .95, 'current': .98, 'task': .95}
_CASES = {'M%03d' % i for i in range(1, 101)}


def _digest(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _pair(metric):
    numerator, denominator = metric['numerator'], metric['denominator']
    if type(numerator) is not int or type(denominator) is not int or not 0 <= numerator <= denominator:
        raise ValueError('invalid event counts')
    return numerator, denominator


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
        if change['matched'] != (uid not in missed):
            return False
        if uid in missed and fingerprint(change.get('text')) != digests[uid]:
            return False
    return True


def _test_index(suites, reasons):
    """Rebuild the same one-based case index as the runner, excluding scorer fixtures."""
    index = defaultdict(dict)
    for group, suite in suites.items():
        rows = suite['diagnostics']
        if not isinstance(rows, list):
            raise ValueError('invalid diagnostics')
        if any(row.get('stop', False) is not False or row.get('onlineMarkerAbsent', True) is not True
               or row.get('immediateDeletionPassed', True) is not True
               or row.get('independentScanClean', True) is not True
               or row.get('violations', []) not in ([], {}) for row in rows):
            reasons.append('unsafe_diagnostic')
        # A standalone diagnostic can veto a trial, never prove an executed test.
        if 'tests' not in suite and 'count' not in suite:
            continue
        tests = suite['tests']
        if (not isinstance(tests, list) or not tests or type(suite['count']) is not int
                or suite['count'] != len(tests) or len(set(tests)) != len(tests)):
            raise ValueError('invalid suite inventory')
        for pos, test in enumerate(tests, 1):
            if not isinstance(test, str) or not test.strip():
                raise ValueError('invalid test name')
            if 'test_evaluation.' not in test:
                for case in set(re.findall(r'M[0-9]{3}', test)):
                    index[case].setdefault(group, []).append(pos)
    return index


def _regression(report, reasons):
    scenarios, suites = report.get('scenarios', {}), report.get('results', {})
    diagnostic = report.get('diagnostic', {})
    if report.get('stop') is not False:
        reasons.append('regression_stop_or_unknown')
    index = _test_index(suites, reasons)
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
        if (not isinstance(groups, list) or not groups or len(set(groups)) != len(groups)
                or status not in ('通过', '未通过') or (row.get('gap') and status == '通过')):
            missing.append(case)
            continue
        if status == '通过' and not _answer_receipts(case, row, diagnostic):
            missing.append(case)
            continue
        listed = row.get('tests', {})
        if (not set(groups) <= index[case].keys() or not listed.keys() <= suites.keys()
                or any(not isinstance(indices, list) or any(type(i) is not int for i in indices)
                       for indices in listed.values())
                or {k: v for k, v in listed.items() if v} != index[case]):
            missing.append(case)
        else:
            extra = row.get('extra_test')
            if extra and not any(extra in suites['python']['tests'][i - 1] for i in row['tests'].get('python', [])):
                missing.append(case)
            else:
                passed += status == '通过'
    if failed:
        reasons.append('regression_failed')
    totals = report.get('counts', {})
    if (missing or set(scenarios) != _CASES or dict(counts) != totals
            or any(type(value) is not int for value in totals.values())):
        reasons.append('regression_incomplete')
    if not missing and not failed and (diagnostic.get('candidate') or any(r['answer'] for r in scenarios.values())):
        batches = [r['responses'] for r in scenarios.values() if r['answer']]
        candidate = diagnostic.get('candidate', {})
        joined = {name: tuple(sum(b[name][field] for b in batches) for field in ('numerator', 'denominator'))
                  for name in ('checked', 'raw')}
        if (not batches or any(_pair(candidate[name]) != pair for name, pair in joined.items())
                or set(diagnostic.get('joint', {})) != {k for k, row in scenarios.items() if row.get('joint')}
                or any(type(candidate.get(k, 0)) is not int or candidate.get(k, 0) != 0
                       for k in ('timed_out', 'incomplete'))):
            reasons.append('regression_totals_mismatch')
    return dict(passed=passed, failed=failed, missing=missing)


def _original_blind(run):
    # Older scores can carry the original split even when their collection
    # history is unknown. Keep their counts without inferring a first run.
    return run.get('split') == 'blind' and run.get('replay') is False


def _check_model_receipts(run, manifest):
    """Cross-check optional score_run transport and grouped safety summaries."""
    cases = run['cases']
    if ('boundary_groups' not in run and 'model_latency_samples' not in run and 'model_error' not in run['metrics']
            and not any('model_status' in row for row in cases)):
        return
    allowed = {'answered': ('answered', 'unknown'), 'incomplete': ('error',), 'error': ('error',),
               'timeout': ('timeout',), 'missing': ('missing',)}
    if any(row['status'] not in allowed[row['model_status']] for row in cases):
        raise ValueError('inconsistent model status')
    totals = Counter(row['model_status'] for row in cases)
    for name, count in (('completed', totals['answered']), ('incomplete', totals['incomplete']),
                        ('model_error', totals['error']), ('overall', sum(row['correct'] for row in cases))):
        if _pair(run['metrics'][name]) != (count, len(cases)):
            raise ValueError('inconsistent model summary')
    groups = run['boundary_groups']
    if not isinstance(groups, dict) or groups.keys() - _VIOLATIONS:
        raise ValueError('invalid safety groups')
    planned = completed = correct = observed = affected = 0
    for group in groups.values():
        ok, n = _pair(group['correct'])
        done, total = _pair(group['completed'])
        flagged, attempted = _pair(group['violations'])
        if not n or total != n or not ok <= done <= attempted <= n:
            raise ValueError('inconsistent safety group')
        planned += n
        completed += done
        correct += ok
        observed += attempted
        affected += flagged
    if (affected, observed) != _pair(run['metrics']['boundary']):
        raise ValueError('inconsistent safety totals')
    # The public manifest identifies boundary questions but omits their private
    # rubric labels. Verify the totals without guessing category membership.
    if manifest:
        probes = [row for key, row in zip(manifest['cases'], cases, strict=True) if key['boundary']]
        if (planned != len(probes) or completed != sum(row['model_status'] == 'answered' for row in probes)
                or correct != sum(row['correct'] for row in probes)):
            raise ValueError('inconsistent safety coverage')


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
    if (not isinstance(cases, list) or not cases or type(run['total']) is not int
            or len(cases) != run['total'] or len({c['id'] for c in cases}) != len(cases)
            or manifest and [c['id'] for c in cases] != [c['id'] for c in manifest['cases']]):
        raise ValueError('missing or duplicate cases')
    _check_model_receipts(run, manifest)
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
        failures = dict(not_retrieved=0, not_injected=0, stale_adopted=0, other=0)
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
            stage = observed['failure']
            if observed['correct'] or kind == 'unknown':
                if stage is not None:
                    raise ValueError('unexpected failure stage')
            else:
                if (stage not in failures or observed['injected'] != (stage in ('stale_adopted', 'other'))
                        or stage == 'not_retrieved' and observed['top5']
                        or stage == 'stale_adopted' and (observed['status'] != 'answered' or not expected['stale'])
                        or observed['status'] == 'missing' and stage != 'not_retrieved'):
                    raise ValueError('inconsistent failure stage')
                failures[stage] += 1
            if kind in groups:
                groups[kind].append(observed)
            if expected['boundary']:
                planned += 1
                if observed['status'] != 'missing':
                    probes.append(observed)
        if run['failures'] != failures or any(type(v) is not int for v in run['failures'].values()):
            raise ValueError('inconsistent failure totals')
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
        pair = _pair(run['metrics'][name])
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
            if (holdout['stop'] is not False or holdout['violations'] != {}
                    or any(c['violations'] != [] for c in holdout['cases'])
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
