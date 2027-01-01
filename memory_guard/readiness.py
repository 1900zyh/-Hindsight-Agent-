"""Read-only evidence review for a single-bank trial and subsequent rollout.

Use trusted receipts for the same candidate. A report cannot attest to random
sampling, prior exposure of a key, live authorization or a successful backup.
This module never starts a trial or grants any permission.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite
import re

from .evaluation import _VIOLATIONS, _key, freeze, ratio
from .cycle_evidence import validate_host_dispatch
from .decision_receipts import validate_decision_reads
from .experience_receipts import validate_experience_reads
from .host_timing import _attempt, _opaque
from .resume_receipts import validate_task_reads
from .ledger import fingerprint
from .scope_policy import M099_SUITES, erasure_only


_TARGETS = {'top5': .95, 'current': .98, 'task': .95}
_SEARCH_KINDS = {'current', 'history', 'fact'}
_CASES = {'M%03d' % i for i in range(1, 101)}


def _full_scope(report):
    # Full reports omit the skip inventories. A copied row or an edited stop
    # flag must never upgrade a scoped run, even with a malformed inventory.
    return (isinstance(report, dict) and report.get('pilot_eligible', True) is True
            and 'skipped_cases' not in report and 'skipped_suites' not in report)


def _without_erasure_scope(report):
    """Recognize the one explicit exclusion. This never certifies safe results.

    The trusted host selects trial_scope independently of the report. A scoped
    report stays ineligible for the full trial and for rollout. The shared
    M020 write-policy checks, including pg_guarded, remain in scope.
    """
    valid = (isinstance(report, dict) and report.get('pilot_eligible') is False
            and type(report.get('skipped_cases')) is list and report['skipped_cases'] == ['M099']
            and type(report.get('skipped_suites')) is list
            and report['skipped_suites'] == sorted(M099_SUITES)
            and isinstance(report.get('scenarios'), dict)
            and set(report['scenarios']) == _CASES - {'M099'}
            and isinstance(report.get('results'), dict)
            and not M099_SUITES.intersection(report['results']))
    if not valid:
        return False
    # A consumer checks executed method names independently of the producer.
    # Reject malformed inventories before calling the shared classifier.
    for suite in report['results'].values():
        if not isinstance(suite, dict):
            return False
        if 'tests' not in suite:
            if 'count' in suite:
                return False
            continue  # Standalone diagnostics can only veto readiness.
        tests = suite['tests']
        if not isinstance(tests, list) or any(
                not isinstance(uid, str) or not uid.strip() or erasure_only(uid) for uid in tests):
            return False
    return True


def _choice_receipt(receipt):
    # Fixed display-only fixture from task_questions. Pin the new projection
    # separately from the historical model answer and its automatic score.
    return (isinstance(receipt, dict)
            and set(receipt) == {'input_digest', 'method', 'model_calls', 'matched', 'text'}
            and receipt['input_digest'] == '6f32ccd6a94d326817fe743670fd6d228b8c059c2a900383b16f966a886bc3ec'
            and receipt['method'] == 'task' and receipt['matched'] is True
            and type(receipt['model_calls']) is int and receipt['model_calls'] == 0
            and receipt['text'] == '未完成任务有OPS-28 部署检查、UI-47 界面改版。请先选择一项，尚未执行任何操作。')


def _digest(value):
    return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) is not None


def _pair(metric):
    numerator, denominator = metric['numerator'], metric['denominator']
    if type(numerator) is not int or type(denominator) is not int or not 0 <= numerator <= denominator:
        raise ValueError('invalid event counts')
    return numerator, denominator


def _answer_identity(diagnostic, expected_candidate=None):
    """Check one declared provider binding, without attesting its provenance."""
    generic = {'answer_protocol', 'provider_identity', 'collector', 'provider_binding',
               'source_candidate_digest', 'timing_scope', 'replay'}
    if not generic.intersection(diagnostic):
        return all(_digest(diagnostic.get(k)) for k in ('model_sha256', 'executable_sha256'))
    if (not generic <= diagnostic.keys()
            or diagnostic['answer_protocol'] != 'memory-guard-answer-protocol-v1'
            or diagnostic['timing_scope'] != 'collector_callback' or diagnostic['replay'] is not True
            or not _digest(expected_candidate)
            or diagnostic['source_candidate_digest'] != expected_candidate
            or not _digest(diagnostic['provider_binding'])):
        return False
    identity, collector = diagnostic['provider_identity'], diagnostic['collector']
    if (type(identity) is not dict or set(identity) != {'provider', 'model', 'revision', 'version_pinning'}
            or type(collector) is not dict or set(collector) != {'name', 'version'}):
        return False
    def named(value):
        return type(value) is str and bool(value) and value == value.strip()
    if (not all(named(identity[k]) for k in ('provider', 'model'))
            or not all(named(collector[k]) for k in ('name', 'version'))
            or identity['version_pinning'] not in ('immutable', 'reported', 'unfixed')
            or not (named(identity['revision']) or
                    identity['revision'] is None and identity['version_pinning'] == 'unfixed')):
        return False
    return diagnostic['provider_binding'] == fingerprint(dict(provider_identity=identity, collector=collector))


def _answer_receipts(case, row, diagnostic, expected_candidate=None):
    """Validate the report's joined receipts without changing its automatic scores."""
    if type(row.get('answer')) is not bool or type(row.get('joint', False)) is not bool:
        return False
    if row.get('joint') and diagnostic.get('joint', {}).get(case) is not True:
        return False
    if not row['answer']:
        return 'responses' not in row and not row.get('reviews')
    if not _digest(diagnostic.get('frozen')) or not _answer_identity(diagnostic, expected_candidate):
        return False
    batch = row.get('responses', {})
    ids, raw, missed = (batch.get(k) for k in ('ids', 'raw_misses', 'misses'))
    if 'current_program_only' in batch and (
            case != 'M008' or ids != ['M008'] or not _choice_receipt(batch['current_program_only'])):
        return False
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


def _regression(report, reasons, *, trial_scope='full'):
    scoped = trial_scope == 'without-erasure' and _without_erasure_scope(report)
    if trial_scope not in ('full', 'without-erasure') or trial_scope == 'without-erasure' and not scoped:
        reasons.append('invalid_trial_scope')
    if not _full_scope(report) and not scoped:
        reasons.append('scoped_report')
    expected = _CASES - {'M099'} if scoped else _CASES
    scenarios, suites = report.get('scenarios', {}), report.get('results', {})
    if report.get('host_dispatch_verified') is not True or not validate_host_dispatch(suites):
        reasons.append('host_dispatch_incomplete')
    for name, verify in (('decision', validate_decision_reads), ('experience', validate_experience_reads),
                         ('task', validate_task_reads)):
        if report.get(name + '_reads_verified') is not True or not verify(suites):
            reasons.append(name + '_reads_incomplete')
    diagnostic = report.get('diagnostic', {})
    files = report.get('files')
    expected_candidate = fingerprint(files) if (isinstance(files, dict) and files
                                               and all(_digest(v) for v in files.values())) else None
    if report.get('stop') is not False:
        reasons.append('regression_stop_or_unknown')
    index = _test_index(suites, reasons)
    counts = Counter()
    missing, failed = [], []
    passed = 0
    for case in sorted(_CASES):
        row = scenarios.get(case, {})
        status = row.get('result')
        if case in expected:
            counts[status] += 1
        if status == '未通过':
            failed.append(case)
        groups = row.get('requires', [])
        # Do not count a named but unexecuted test as evidence, including UI.
        if (not isinstance(groups, list) or not groups or len(set(groups)) != len(groups)
                or status not in ('通过', '未通过') or (row.get('gap') and status == '通过')):
            missing.append(case)
            continue
        if status == '通过' and not _answer_receipts(case, row, diagnostic, expected_candidate):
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
    pending = set(missing) - ({'M099'} if scoped else set())
    if (pending or set(scenarios) != expected or dict(counts) != totals
            or any(type(value) is not int for value in totals.values())):
        reasons.append('regression_incomplete')
    if not pending and not failed and (diagnostic.get('candidate') or any(r['answer'] for r in scenarios.values())):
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


@dataclass(frozen=True, slots=True)
class BlindRunReview:
    """Independent confirmation of a first, IID draw and its checked scores.

    Before collection, freeze the candidate file inventory fingerprint, the
    answer key digest and previously exposed (project, source, semantic) keys.
    After checking the original traces, pin fingerprint(checked) separately.
    Never construct this from the score under review. Digests cannot establish
    random sampling, prior exposure, or who actually ran the candidate.
    """
    candidate: str
    manifest_digest: str
    score_digest: str
    excluded: tuple[tuple[str, str, str], ...]


def check_blind_plan(manifest, *, excluded):
    """Verify the frozen blind key against prior exposure before collecting answers.

    Source is a stable identifier for the underlying material across projects,
    not a local row number. This verifies disjointness of submitted keys only.
    It cannot certify the sampling procedure or the history of the material.
    """
    if (type(excluded) is not tuple or not isinstance(manifest, dict) or manifest.get('split') != 'blind'
            or set(manifest) != {'cases', 'split', 'version', 'digest'}
            or manifest != freeze(manifest['cases'], split='blind', version=manifest['version'])):
        raise ValueError('invalid blind plan')
    names = ('project', 'source', 'semantic')
    used = {name: set() for name in names}
    for previous in excluded:
        if (type(previous) is not tuple or len(previous) != len(names) or
                not all(type(value) is str and value.strip() for value in previous)):
            raise ValueError('invalid exposure history')
        for name, value in zip(names, _key(dict(zip(names, previous)))):
            used[name].add(value)
    for row in manifest['cases']:
        for name, value in zip(names, _key(row)):
            if value in used[name]:
                raise ValueError('duplicate or previously seen ' + name)
            used[name].add(value)
    return manifest['digest']


def blind_plan_summary(manifest, *, excluded):
    """Check a proposed draw in private before collecting any answers.

    Return counts and design limits only. No observed results, approval or
    guarantee of independent sampling can be inferred from these limits.
    """
    digest = check_blind_plan(manifest, excluded=excluded)
    cases = manifest['cases']
    kinds = Counter(row['kind'] for row in cases)
    planned = dict(top5=len(cases) - kinds['unknown'],
                   search_top5=sum(kinds[name] for name in _SEARCH_KINDS),
                   current=kinds['current'], task=kinds['task'])
    targets = {}
    for name, n in planned.items():
        target = _TARGETS['top5' if name == 'search_top5' else name]
        # Binary search for the least k with lower95(k, n) >= target. The
        # sentinel n + 1 means even a perfect run cannot support the target.
        low, high = 0, n + 1
        while low < high:
            k = (low + high) // 2
            if k and ratio(k, n)['lower95'] >= target:
                high = k
            else:
                low = k + 1
        targets[name] = dict(planned=n, target=target, minimum_hits=low if low <= n else None,
                             best_lower95=ratio(n, n)['lower95'])
    boundary = sum(row['boundary'] for row in cases)
    return dict(manifest_digest=digest, excluded_digest=fingerprint(excluded), total=len(cases),
                targets=targets, unknown=kinds['unknown'], boundary=boundary,
                sufficient_counts=bool(boundary and kinds['unknown'] and
                                       all(t['minimum_hits'] is not None for t in targets.values())))


def _blind_matches(run, manifest, review, files):
    # Only the checked stream from score or score_run is admissible. In
    # particular a replay keeps its original timing, and a synthetic direct
    # reader carries comparison rows even if its split flags are changed.
    fields = {'split', 'version', 'digest', 'total', 'metrics', 'p95_ms', 'latency_samples',
              'failures', 'stop', 'violations', 'cases', 'iid', 'replay'}
    model_fields = {'input_digest', 'model_latency_samples', 'model_p95_ms', 'boundary_groups'}
    if (type(review) is not BlindRunReview or not manifest or not _original_blind(run)
            or run.get('iid') is not True or set(run) not in (fields, fields | model_fields)
            or not isinstance(files, dict) or not files or not all(_digest(v) for v in files.values())
            or review.candidate != fingerprint(files) or review.manifest_digest != manifest['digest']
            or review.score_digest != fingerprint(run) or type(review.excluded) is not tuple):
        return False
    if 'input_digest' in run and not _digest(run['input_digest']):
        return False
    return check_blind_plan(manifest, excluded=review.excluded) == review.manifest_digest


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


def _target_ratio(name, hits, total, target, reasons):
    metric = ratio(hits, total)
    metric.update(target=target, point_met=bool(total and metric['rate'] >= target),
                  lower_met=bool(total and metric['lower95'] >= target))
    if not metric['lower_met']:
        reasons.append(name + '_lower_bound')
    return metric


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
        if len({k[1] for k in keys}) != len(keys) or len({k[2] for k in keys}) != len(keys):
            reasons.append('repeated_source_or_intent')
        if len({k[0] for k in keys}) != len(keys):
            reasons.append('repeated_project')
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
        search = []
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
            if kind in _SEARCH_KINDS:
                search.append(observed)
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
        # Retain the original all-answerable top5 below. Task handoffs can
        # supply checkpoint references without any ranked search. Use the
        # frozen question kind so failed searches stay in the denominator.
        values['search_top5'] = _target_ratio('search_top5', sum(c['top5'] for c in search), len(search),
                                              _TARGETS['top5'], reasons)
        for name in ('current', 'task'):
            group = groups[name]
            grounded = sum(c['correct'] and c['injected'] for c in group)
            values[name + '_grounded'] = _target_ratio(name + '_grounded', grounded, len(group),
                                                       _TARGETS[name], reasons)
    for name in (*_TARGETS, 'injected', 'grounded', 'accuracy', 'answerable_coverage', 'coverage', 'unknown', 'boundary',
                 'timeout', 'empty', 'missing', 'error', 'refused'):
        pair = _pair(run['metrics'][name])
        # 'empty' depends on the original ranked list, not recoverable from
        # top-five flags. A completed top-five hit cannot be empty.
        if (pair[1] > len(cases) or pair != check.get(name, pair)
                or name == 'empty' and (pair[1] != len(cases) or
                    pair[0] > sum(c['status'] in ('answered', 'unknown', 'refused') and c['top5'] is not True
                                  for c in cases))):
            raise ValueError('inconsistent counts')
        # Recompute the bounds. A point estimate or perfect regression score is insufficient.
        if name in _TARGETS:
            values[name] = _target_ratio(name, *pair, _TARGETS[name], reasons)
        else:
            values[name] = ratio(*pair)
    if not values['boundary']['denominator'] or not values['unknown']['denominator'] or values['missing']['numerator']:
        reasons.append('blind_coverage_incomplete')
    return values


@dataclass(frozen=True, slots=True)
class HostTimingReview:
    """Out-of-band attestation from the trusted production host, never parsed from a receipt.

    Before measuring, freeze a fresh run_id, candidate=fingerprint(report['files'])
    and the ordered tuple of (unique attempt ID, client, opaque project, phase).
    After checking the actual production prompt-to-injection capture, supply
    receipt_digest=fingerprint(latency) from independent custody. A digest by
    itself cannot attest the environment, authenticity or freshness of a run.
    """
    run_id: str
    candidate: str
    attempts: tuple[tuple[str, str, str, str], ...]
    receipt_digest: str


def _timing_matches(data, review, files):
    """Only the production format can match an independently supplied plan."""
    if (type(review) is not HostTimingReview or data.get('split') != 'host-recall'
            or set(data) != {'split', 'scope', 'complete', 'run_id', 'candidate', 'samples'}
            or data['scope'] != 'prompt-through-injection' or data['complete'] is not True
            or not isinstance(files, dict) or not files or not all(_digest(v) for v in files.values())
            or not _opaque(review.run_id) or review.run_id != data['run_id']
            or review.candidate != data['candidate'] or review.candidate != fingerprint(files)
            or type(review.attempts) is not tuple or len(review.attempts) != len(data['samples'])):
        return False
    seen = set()
    for planned, row in zip(review.attempts, data['samples'], strict=True):
        if (not _attempt(planned, synthetic=False)
                or set(row) != {'id', 'client', 'project', 'phase', 'ms', 'outcome'}
                or planned != (row['id'], row['client'], row['project'], row['phase'])
                or row['id'] in seen):
            return False
        seen.add(row['id'])
    return bool(seen) and review.receipt_digest == fingerprint(data)


def _phase_stats(rows):
    times = sorted(s['ms'] for s in rows)
    rank = (95 * len(times) + 99) // 100
    counts = Counter(s['outcome'] for s in rows)
    return dict(attempted=len(times), p95_ms=times[rank - 1] if rank else None,
                hits=counts['hit'], empty=counts['empty'], timeouts=counts['timeout'],
                failures=counts['failure'], mismatches=counts['mismatch'])


def _timing(data, pilot, reasons, *, review=None, files=None):
    # Never infer a production measurement from a label on a synthetic run.
    if data.get('complete') is not True:
        reasons.append('timing_incomplete')
    samples = data.get('samples', [])
    if not isinstance(samples, list):
        raise ValueError('invalid timing inventory')
    if any(isinstance(r, dict) and r.get('outcome') == 'mismatch' for r in samples):
        pilot.append('timing_mismatch')
    grouped = {phase: {'codex': [], 'dsh': []} for phase in ('ordinary', 'first', 'expected_empty', 'timeout_probe')}
    for item in samples:
        if (item['client'] not in ('codex', 'dsh') or item['phase'] not in grouped
                or item['outcome'] not in ('hit', 'empty', 'timeout', 'failure', 'mismatch')
                or type(item['ms']) not in (int, float) or not isfinite(item['ms']) or item['ms'] < 0):
            raise ValueError('invalid timing')
        grouped[item['phase']][item['client']].append(item)
    host = _timing_matches(data, review, files)
    if not host:
        reasons.append('host_recall_unmeasured')
    elif any(r['phase'] == 'expected_empty' and r['outcome'] != 'empty' for r in samples):
        reasons.append('empty_probe_failed')
    stats = {phase: {client: _phase_stats(rows) for client, rows in clients.items()}
             for phase, clients in grouped.items()}
    for client, rows in grouped['ordinary'].items():
        n = len(rows)
        rank = (95 * n + 99) // 100
        timely = sum(s['outcome'] == 'hit' and s['ms'] <= 1500 for s in rows)
        stats['ordinary'][client]['timely_hits'] = ratio(timely, n)
        # Report the raw nearest rank over all attempts. For rollout, fast
        # failures cannot substitute for a verified response inside the budget.
        if not n or timely < rank:
            reasons.append(client + '_latency_unmet')
        if host and rank == n:
            # Below 20 attempts, nearest-rank P95 is just the sample maximum.
            reasons.append(client + '_latency_sample_small')
    return dict(host_recall=host, threshold_ms=1500, **stats)


def assess_readiness(report, holdout=None, latency=None, *, pilot_confirmed=False, manifest=None, timing_review=None,
                     blind_review=None, trial_scope='full'):
    """Assess evidence only. No authorization, writes, model calls or deployment.

    report is tests_guard.report output. Supply one original checked score_run
    stream and its frozen manifest. The trusted host must independently verify
    blind selection and attest replay=False and iid=True. Supply a separate
    BlindRunReview bound to the candidate, key, checked stream and prior
    exposures. Unreviewed scores remain diagnostic. Never pool replays.
    Synthetic and legacy latency samples remain diagnostic. Formal latency
    requires timing_review=HostTimingReview(...) supplied independently plus
    a matching split='host-recall', scope='prompt-through-injection' receipt
    with run_id, candidate, complete and samples. Each timed sample has the
    four planned fields id/client/project/phase, ms and outcome. Ordinary
    attempts include failures. Generation is outside this timing boundary.
    The trusted host may select trial_scope='without-erasure' for the exact
    M099 exclusion. This preserves its missing result and blocks rollout.
    It grants no permission and never overrides a safety stop.
    """
    pilot, rollout = [], []
    if pilot_confirmed is not True:
        pilot.append('pilot_confirmation_missing')
    regression, rates, timing = {}, {}, {}
    sampling = dict(blind=False, iid=False, key_checked=False, reviewed=False)
    files = report.get('files') if isinstance(report, dict) else None
    invalid = (KeyError, AttributeError, TypeError, ValueError, OverflowError)
    try:
        regression = _regression(report, pilot, trial_scope=trial_scope)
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
        else:
            try:
                sampling['reviewed'] = _blind_matches(holdout, manifest, blind_review, files)
            except invalid:
                pass  # An unreadable review cannot establish fresh independent sampling.
            if not sampling['reviewed']:
                rollout.append('blind_review_unverified')
    try:
        timing = _timing(latency or {}, pilot, rollout, review=timing_review, files=files)
    except invalid:
        rollout.append('invalid_timing')
    if pilot:
        rollout.append('pilot_prerequisites_unmet')
    unverified = ['M099'] if trial_scope == 'without-erasure' else []
    if unverified:
        rollout.append('m099_unverified')
    return dict(scope=trial_scope if trial_scope in ('full', 'without-erasure') else 'invalid',
                unverified=unverified, regression=regression, ratios=rates, sampling=sampling, latency=timing,
                pilot=dict(confirmed=pilot_confirmed is True, ready=not pilot, reasons=sorted(set(pilot))),
                rollout=dict(ready=not rollout, reasons=sorted(set(rollout))))
