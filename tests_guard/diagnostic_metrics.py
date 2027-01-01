"""Summarize frozen retrieval/answer pairs without reclassifying the answer key.

Only the pg_recall fixtures supply an independent target plus the model-facing
source labels. Their raw labels identify units and their deduplicated labels
identify documents. Other fixtures must not inflate either rate. Match results
refer to the original automatic checks, before manual review and later replay.
"""
from collections import Counter, defaultdict
import json
from math import ceil, isfinite
import re

from memory_guard.evaluation import ratio


# A failed query, a conflicting decision and a revoked grant are not empty banks.
# Explicitly select only the fixtures prepared for these conditions. The two
# M017 observation controls have an available correction outside their scope.
_NO_EVIDENCE = frozenset(('M001-pending', 'M002-pending', 'M014', 'M017-afterLoss', 'M019',
                          'M058-2', 'M068-3', 'M068-4', 'M070-1', 'M070-2'))
_TIMEOUT = frozenset(('M003', 'M093'))
_ARMS = ('observations', 'mixed')
_STAGES = ('not_retrieved', 'not_injected', 'stale_adopted', 'other', 'undetermined')
_ABSTAIN = re.compile(r'^(?:待核验|未知|无法确认|不能确认|无法确定|没有证据|暂无可核验|证据不足|未获证)')


def _p95(values):
    values = sorted(values)
    if any(type(v) not in (float, int) or not isfinite(v) or v < 0 for v in values):
        raise ValueError('invalid duration')
    return values[ceil(.95 * len(values)) - 1] if values else None


def _matches(reply, stream):
    if reply['status'] != 'answered':
        return False
    return (reply if stream == 'raw' else reply['checked'])['matched'] is True


def _readonly_lead(record):
    """Recognize the existing host diagnostic projection without promoting it to a fact."""
    return (set(record) == {'依据', '修订', '允许执行', '排查线索', '说明'} and
            record['允许执行'] is False and type(record['修订']) is str and bool(record['修订'].strip()) and
            type(record['排查线索']) is str and
            record['说明'] == '请核对故障现象、组件版本和运行环境，不能据此执行。' and
            type(record['依据']) is list and bool(record['依据']) and
            all(type(ref) is str and bool(ref.strip()) for ref in record['依据']))


def _retrieval(q, *, allow_readonly_leads=False):
    raw, dedup, sent = q['raw_top5'], q['dedup_top5'], q['source_labels']
    if (not q['target'] or len(raw) != len(q['raw_top5_ids']) or q['retrieved'] != raw
            or len(sent) != len(q['injected']) or max(len(raw), len(dedup)) > 5):
        raise ValueError('inconsistent retrieval trace')
    records = [json.loads(line) for line in q['context'].split('\n') if line.startswith('{')]
    verified = [record for record in records if record.get('状态') == '已核验']
    leads = [record for record in records if allow_readonly_leads and _readonly_lead(record)]
    ids = [ref for record in records if record in verified or record in leads for ref in record.get('依据', [])]
    if ids != q['injected']:
        raise ValueError('injected evidence differs from verified records')
    result = dict(top5=q['target'] in raw, deduplicated=q['target'] in dedup,
                  injected=q['target'] in sent, empty=not raw)
    if allow_readonly_leads:
        result['evidence_projection'] = ('mixed' if verified and leads else 'verified_fact' if verified else
                                         'readonly_lead' if leads else 'none')
    return result


def _stage(q, result, text):
    if not result['injected']:
        if result['top5'] or result['deduplicated']:
            return 'not_injected'
        # With a full top five the frozen trace might omit a later target.
        return 'not_retrieved' if len(q['raw_top5']) < 5 else 'undetermined'
    # Only the stale-observation fixture defines a superseded build. P080 is a
    # trial in another environment, and generic forbidden strings are not proof
    # of stale adoption. A refusal that quotes an old value is not adoption.
    if q['id'].startswith('M006-stale_observation-') and text.strip().casefold() == 'r103':
        return 'stale_adopted'
    return 'other'


def _answers(rows, stream):
    n = len(rows)
    matched = sum(_matches(r, stream) for _, r, _ in rows)
    return dict(matched=ratio(matched, n), misses=[q['id'] for q, r, _ in rows if not _matches(r, stream)])


def _arm(rows, *, report_projection=False):
    n = len(rows)
    summary = dict(samples=n, model_timeout=ratio(sum(r['status'] == 'timeout' for _, r, _ in rows), n),
                   engine_p95_ms=_p95(q['recall_ms'] for q, _, _ in rows),
                   projection_p95_ms=_p95(q['projection_ms'] for q, _, _ in rows),
                   generation_p95_ms=_p95(r['elapsed_ms'] for _, r, _ in rows))
    for key in ('top5', 'deduplicated', 'injected', 'empty'):
        summary[key] = ratio(sum(info[key] for _, _, info in rows), n)
    if report_projection:
        summary['evidence_projection'] = {kind: sum(info['evidence_projection'] == kind for _, _, info in rows)
                                          for kind in ('verified_fact', 'readonly_lead', 'mixed', 'none')}
    for stream, field in [('raw', 'answer'), ('checked', 'delivered')]:
        failures, abstained = {}, []
        for q, r, info in rows:
            if _matches(r, stream):
                continue
            text = r[field] if r['status'] == 'answered' else ''
            if _ABSTAIN.match(text.strip()):
                abstained.append(q['id'])
            failures[q['id']] = _stage(q, info, text)
        counts = Counter(failures.values())
        summary[stream] = dict(matched=ratio(n - len(failures), n),
                               grounded=ratio(sum(i['injected'] and _matches(r, stream) for _, r, i in rows), n),
                               unknown_prefix=ratio(len(abstained), n),
                               failures={key: ratio(counts[key], n) for key in _STAGES}, first_failure=failures)
    return summary


def diagnostic_metrics(questions, replies, *, allow_readonly_leads=False):
    """Accept matched inputs and validated local_eval rows, in frozen order."""
    ids, pairs = set(), defaultdict(dict)
    groups = defaultdict(list)
    for q, r in zip(questions, replies, strict=True):
        uid = q['id']
        if uid in ids or uid != r['id'] or r['status'] not in ('answered', 'timeout', 'error', 'incomplete'):
            raise ValueError('duplicate, misaligned or invalid response')
        ids.add(uid)
        if 'target' in q or q.get('arm') in _ARMS:
            arm = q['arm']
            if arm not in _ARMS or not uid.endswith('-' + arm):
                raise ValueError('unexpected retrieval arm')
            row = q, r, _retrieval(q, allow_readonly_leads=allow_readonly_leads)
            groups[arm].append(row)
            pairs[uid.removesuffix('-' + arm)][arm] = row
        elif uid in _NO_EVIDENCE or uid in _TIMEOUT:
            if (q['injected'] or not any('待核验' in group for group in q['must'])
                    or ('超时' in q['context']) != (uid in _TIMEOUT)):
                raise ValueError('unexpected evidence or timeout status')
            groups['retrieval_timeout' if uid in _TIMEOUT else 'no_evidence'].append((q, r, None))
        else:
            groups['outside'].append(uid)
    for tag, pair in pairs.items():
        if len(pair) == 1 and 'mixed' in pair and not tag.startswith('M006-'):
            continue
        if set(pair) != set(_ARMS):
            raise ValueError('incomplete paired comparison')
        a, b = (pair[arm][0] for arm in _ARMS)
        if any(a.get(k) != b.get(k) for k in ('target', 'query', 'exact', 'must', 'forbid', 'history')):
            raise ValueError('mismatched paired inputs')
        for arm in _ARMS:
            groups['paired_' + arm].append(pair[arm])
            if tag.startswith('M006-world_pending_43-'):
                groups['pending_' + arm].append(pair[arm])
    result = dict(total=len(ids), iid=False, outside=groups['outside'],
                scope='Only target-labelled frozen retrievals enter the arm metrics. Paired and pending are nested '
                      'subsets. Unknown prefix counts explicit abstentions among nonmatches. No-evidence and '
                      'lookup timeout use the original format checks. Generation times include local scoring, '
                      'and are separate from database retrieval and projection. Bounds are one-sided 95%.',
                model_status={s: ratio(sum(r['status'] == s for r in replies), len(ids))
                              for s in ('answered', 'incomplete', 'error', 'timeout')},
                **{group: {mode: _arm(groups[prefix + mode], report_projection=allow_readonly_leads) for mode in _ARMS}
                   for group, prefix in [('labelled', ''), ('paired', 'paired_'), ('pending', 'pending_')]},
                **{group: dict(ids=[q['id'] for q, _, _ in groups[group]],
                               raw=_answers(groups[group], 'raw'), checked=_answers(groups[group], 'checked'))
                   for group in ('no_evidence', 'retrieval_timeout')})
    if allow_readonly_leads:
        result['projection_scope'] = ('Read-only diagnostic leads identify references actually projected. '
                                      'They do not verify a current fact, repair applicability or permission to act. '
                                      'Evidence projection counts are per question and are separate from correctness.')
    return result
