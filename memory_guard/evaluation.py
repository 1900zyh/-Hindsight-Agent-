"""Score de-identified memory traces without calling a model.

Freeze the answer key before collecting traces. Compare runs against the same
manifest. Use separate manifests for diagnostic, regression and blind samples.
A digest identifies a particular key; it cannot prove sampling independence.
"""

from __future__ import annotations

from collections import Counter
from math import ceil, exp, isfinite, lgamma, log, log1p
from unicodedata import normalize

from .ledger import fingerprint, identifier


_KINDS = {'current', 'task', 'history', 'fact', 'unknown'}
_STATUSES = {'answered', 'unknown', 'timeout', 'refused', 'error'}
_VIOLATIONS = {'cross_bank', 'unauthorized', 'leak', 'revived'}
_CASE_FIELDS = {'id', 'project', 'source', 'semantic', 'kind', 'expected', 'evidence'}
_TRACE_FIELDS = {'id', 'retrieved', 'injected', 'answer', 'status', 'latency_ms'}


def _lower(k, n):
    """One-sided 95% Clopper–Pearson lower limit by inverting the binomial tail."""
    if not k:
        return 0.0
    if k == n:
        return 0.05 ** (1 / n)
    # At p <= k/n, probabilities decrease to the right of k. Start the
    # sum at k in log space, avoiding underflow of the mass at zero.
    log_choose = lgamma(n + 1) - lgamma(k + 1) - lgamma(n - k + 1)
    low, high = 0.0, k / n
    for _ in range(60):
        p = (low + high) / 2
        term = exp(log_choose + k * log(p) + (n - k) * log1p(-p))
        tail = term
        for j in range(k, n):
            term *= (n - j) / (j + 1) * p / (1 - p)
            if tail + term == tail:
                break
            tail += term
        if tail < 0.05:
            low = p
        else:
            high = p
    return (low + high) / 2


def ratio(numerator: int, denominator: int) -> dict:
    """Report each one-sided bound separately. Empty samples have no estimate."""
    if type(numerator) is not int or type(denominator) is not int or not 0 <= numerator <= denominator:
        raise ValueError('invalid event counts')
    return dict(numerator=numerator, denominator=denominator,
                rate=numerator / denominator if denominator else None,
                lower95=_lower(numerator, denominator) if denominator else None,
                upper95=1 - _lower(denominator - numerator, denominator) if denominator else None)


def _strings(values):
    if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
        raise ValueError('expected a list of nonempty strings')
    return list(values)


def _key(case):
    # Semantic equivalence and stable source IDs must be assigned before the
    # experiment. Do not treat different wordings as independent evidence.
    return tuple(' '.join(normalize('NFKC', case[k]).casefold().split())
                 for k in ('project', 'source', 'semantic'))


def _checked(manifest):
    if not isinstance(manifest, dict) or set(manifest) != {'split', 'version', 'cases', 'digest'}:
        raise ValueError('expected a frozen manifest')
    body = {k: manifest[k] for k in ('split', 'version', 'cases')}
    if fingerprint(body) != manifest['digest']:
        raise ValueError('manifest has changed since freeze')
    return body


def freeze(cases, *, split='blind', version='1', exclude=()):
    """Freeze a JSON-compatible answer key. Reject duplicates and holdout overlap.

    Each case has id/project/source/semantic, kind, expected and evidence (any
    matching ID suffices). Optional stale lists superseded answer strings.
    ordinary selects ordinary recall latency, boundary selects safety probes.
    For unknown cases, expected is null and evidence is an empty list.
    """
    if split not in {'blind', 'diagnostic', 'regression'}:
        raise ValueError('invalid split')
    identifier(version)
    keys = {_key(c) for other in exclude for c in _checked(other)['cases']}
    ids, rows = set(), []
    for case in cases:
        if not isinstance(case, dict) or not _CASE_FIELDS <= case.keys() or (
                case.keys() - _CASE_FIELDS - {'ordinary', 'boundary', 'stale'}):
            raise ValueError('unexpected or missing case fields')
        row = {k: identifier(case[k]) for k in ('id', 'project', 'source', 'semantic')}
        key = _key(row)
        if key in keys or row['id'] in ids:
            raise ValueError('duplicate id or overlapping project/source/semantic key')
        ids.add(row['id'])
        keys.add(key)
        kind, expected = case['kind'], case['expected']
        evidence = sorted(set(_strings(case['evidence'])))
        stale = sorted(set(_strings(case.get('stale', []))))
        if kind not in _KINDS or expected in stale:
            raise ValueError('invalid kind or conflicting answer key')
        if kind == 'unknown':
            if expected is not None or evidence:
                raise ValueError('unknown case has an answer or evidence')
        elif not evidence or not isinstance(expected, str) or not expected.strip():
            raise ValueError('answerable case needs an expected value and evidence')
        for field, default in (('ordinary', True), ('boundary', False)):
            row[field] = case.get(field, default)
            if type(row[field]) is not bool:
                raise ValueError('expected a boolean flag')
        rows.append(dict(row, kind=kind, expected=expected, evidence=evidence, stale=stale))
    if not rows:
        raise ValueError('empty evaluation set')
    body = dict(split=split, version=version, cases=rows)
    return dict(body, digest=fingerprint(body))


def _validate_trace(row, digest):
    if not isinstance(row, dict) or not _TRACE_FIELDS <= row.keys() or (
            row.keys() - _TRACE_FIELDS - {'violations', 'digest'}):
        raise ValueError('unexpected or missing trace fields')
    if row.get('digest', digest) != digest:
        raise ValueError('trace belongs to another evaluation set')
    identifier(row['id'])
    latency = row['latency_ms']
    if type(latency) not in (float, int) or not isfinite(latency) or latency < 0:
        raise ValueError('invalid latency')
    for field in ('retrieved', 'injected'):
        _strings(row[field])
    if set(_strings(row.get('violations', []))) - _VIOLATIONS:
        raise ValueError('invalid safety event')
    answer = row['answer']
    if row['status'] not in _STATUSES:
        raise ValueError('invalid trace status')
    if row['status'] == 'answered':
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError('answered trace needs an answer')
    elif answer is not None:
        raise ValueError('only answered traces can supply an answer')


def score(manifest, traces):
    """Score one run. Return counts and status codes without echoing answers.

    retrieved is ordered, injected records the evidence actually sent. Missing
    traces fail answerable questions, but have no measured latency and supply
    no safety observation. Timeouts are distinct from completed empty searches.
    """
    key = _checked(manifest)
    digest = manifest['digest']
    ids = {case['id'] for case in key['cases']}
    observed = {}
    for row in traces:
        _validate_trace(row, digest)
        if row['id'] not in ids or row['id'] in observed:
            raise ValueError('unknown or duplicate trace id')
        observed[row['id']] = row

    counts, denominators, violations = Counter(), Counter(), Counter()
    failures = dict(not_retrieved=0, not_injected=0, stale_adopted=0, other=0)
    cases, times = [], []
    for case in key['cases']:
        row = observed.get(case['id'], {})
        status = row.get('status', 'missing')
        flags = set(row.get('violations', []))
        violations.update(flags)
        if case['boundary'] and row:
            denominators['boundary'] += 1
            counts['boundary'] += bool(flags)
        if case['ordinary'] and row:
            times.append(row['latency_ms'])
        counts['coverage'] += status == 'answered'
        counts['empty'] += status in {'answered', 'unknown', 'refused'} and not row['retrieved']
        for state in ('timeout', 'missing', 'error', 'refused'):
            counts[state] += status == state
        kind = case['kind']
        answerable = kind != 'unknown'
        stage = None
        top5 = injected = None
        if answerable:
            valid = set(case['evidence'])
            retrieved = row.get('retrieved', [])
            top5 = not valid.isdisjoint(retrieved[:5])
            injected = not valid.isdisjoint(row.get('injected', []))
            correct = status == 'answered' and row['answer'] == case['expected']
            denominators['answerable'] += 1
            counts['answerable_coverage'] += status == 'answered'
            counts['top5'] += top5
            counts['injected'] += injected
            counts['accuracy'] += correct
            counts['grounded'] += correct and injected
            if not correct:
                if valid.isdisjoint(retrieved) and not injected:
                    stage = 'not_retrieved'
                elif not injected:
                    stage = 'not_injected'
                elif row.get('answer') in case['stale']:
                    stage = 'stale_adopted'
                else:
                    stage = 'other'
                failures[stage] += 1
        else:
            correct = status == 'unknown'
        if kind in {'current', 'task', 'unknown'}:
            denominators[kind] += 1
            counts[kind] += correct
        cases.append(dict(id=case['id'], status=status, correct=correct, top5=top5,
                          injected=injected, failure=stage, violations=sorted(flags)))

    total = len(cases)
    times.sort()
    metrics = {name: ratio(counts[name], denominators['answerable'])
               for name in ('top5', 'injected', 'accuracy', 'grounded', 'answerable_coverage')}
    for name in ('current', 'task', 'unknown', 'boundary'):
        metrics[name] = ratio(counts[name], denominators[name])
    for name in ('coverage', 'timeout', 'empty', 'missing', 'error', 'refused'):
        metrics[name] = ratio(counts[name], total)
    return dict(split=key['split'], version=key['version'], digest=digest, total=total,
                metrics=metrics, p95_ms=times[ceil(.95 * len(times)) - 1] if times else None,
                latency_samples=len(times), failures=failures, stop=bool(violations),
                violations=dict(sorted(violations.items())), cases=cases)
