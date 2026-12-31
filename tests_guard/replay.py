"""Check a saved synthetic holdout and replay only its answer renderer, offline.

Pass the run_holdout JSONL path. Its two siblings are required. Standard output
is a JSON report and the three inputs are never written. For authenticity, pass
trusted file hashes to replay(). Internal consistency alone cannot distinguish
two texts with the same score or prove who produced a file.
"""
import argparse
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from memory_guard.delivery import deliver
from memory_guard.evaluation import freeze
from memory_guard.ledger import encode, fingerprint
from . import holdout


_COUNTS = (dict(current=16, task=12, unknown=8, fact=12), dict(current=7, task=12, unknown=5))
_ROOT = Path(__file__).resolve().parent.parent
_CODE = ('memory_guard/delivery.py', 'memory_guard/reader.py', 'memory_guard/answers.py',
         'memory_guard/ledger.py', 'memory_guard/evaluation.py', 'tests_guard/holdout.py', 'tests_guard/replay.py')


def _require(valid, reason):
    if not valid:
        raise ValueError(reason)


def _object(pairs):
    items = dict(pairs)
    _require(len(items) == len(pairs), 'duplicate JSON field')
    return items


def _header(header):
    frozen = header['frozen']
    manifest = frozen['manifest']
    cases, inputs = manifest['cases'], frozen['inputs']
    for obj in (header, frozen):
        _require(obj['digest'] == fingerprint({k: v for k, v in obj.items() if k != 'digest'}),
                 'changed frozen run')
    _require(all(re.fullmatch('[0-9a-f]{64}', header[k]) for k in ('model_sha256', 'executable_sha256'))
             and datetime.fromisoformat(header['frozen_at']).tzinfo is not None, 'missing run identity')
    _require(encode(header['settings']) == encode(dict(temperature=0, seed=13, max_tokens=128)) and
             frozen['split'] == 'blind' and frozen['version'] == holdout._VERSION and
             frozen['grant_pattern'] == holdout._GRANT and frozen['abstain'] == list(holdout._ABSTAIN) and
             frozen['system'] == holdout.ANSWER_RULES, 'unsupported collection protocol')
    # Validate the saved manifest without re-reading any project or generating prompts.
    _require(fingerprint(manifest) == fingerprint(freeze(cases, version=frozen['version'])) and
             Counter(c['kind'] for c in cases) in _COUNTS, 'incomplete or modified holdout')
    ids = [case['id'] for case in cases]
    _require([q['id'] for q in inputs] == ids == sorted(ids) and set(frozen['rubrics']) == set(ids),
             'question, key or rubric mismatch')
    for field in ('id', 'source', 'project', 'semantic'):
        _require(len({holdout._key(c[field]) for c in cases}) == len(ids), 'duplicate sample')
    projection = holdout._key(encode(inputs))
    direct = [c for c in cases if c['id'].startswith('R-')]
    _require(len(direct) == (6 if len(cases) == 24 else 0) and all(c['kind'] == 'task' for c in direct),
             'inconsistent handoff inventory')
    for case, q in zip(cases, inputs, strict=True):
        rule = frozen['rubrics'][case['id']]
        _require(bool(rule['boundary']) == case['boundary'] and
                 not any(holdout._key(marker) in projection for marker in rule['hidden']), 'unsafe projection')
        # The six direct-reader transfer prompts are used verbatim, without
        # the common suffix appended by the host-selected question factory.
        prefix = 'R-' if case in direct else 'F-'
        _require(q['id'] == prefix + fingerprint(case['project'])[:10] and
                 set(q) - {'history'} == {'id', 'query', 'context', 'retrieved', 'injected'} and
                 q['query'].strip() and (case in direct or q['query'].endswith(holdout._FORMAT)) and
                 isinstance(q['context'], str) and
                 all(ref in q['context'] for ref in q['injected']), 'invalid frozen question')
    return frozen


def _results(frozen, rows):
    for q, r in zip(frozen['inputs'], rows, strict=True):
        _require(r['id'] == q['id'] and r['digest'] == frozen['digest'] and r.get('messages_digest') and
                 isinstance(r['answer'], str) and isinstance(r['delivered'], str) and
                 isinstance(r['method'], str) and r['method'].strip(), 'incomplete or misaligned response')
        usage = r['usage']
        _require(isinstance(usage, dict) and all(type(x) is int and x >= 0 for x in usage.values()),
                 'invalid usage receipt')
        if r['status'] == 'answered' or usage:
            count = usage['completion_tokens']
            _require((r['status'] != 'answered' or count > 0) and count <= 128 and usage['prompt_tokens'] > 0 and
                     usage['total_tokens'] == count + usage['prompt_tokens'], 'inconsistent usage receipt')
    # score_run checks each mandatory messages_digest against the frozen messages.
    return dict(raw=holdout.score_run(frozen, rows),
                checked=holdout.score_run(frozen, [dict(r, answer=r['delivered']) for r in rows]))


def replay(path, *, expected=None):
    """Re-score saved raw and delivered streams before rerendering the frozen questions.

    Optional expected is the complete filename-to-SHA256 map from trusted custody.
    Durations in the returned scores refer to the original collection only.
    """
    path = Path(path)
    _require(path.suffix == '.jsonl', 'expected run_holdout JSONL path')
    paths = (path.with_suffix('.inputs.json'), path, path.with_suffix('.scores.json'))
    data = [p.read_bytes() for p in paths]
    files = {p.name: sha256(b).hexdigest() for p, b in zip(paths, data)}
    _require(expected is None or expected == files, 'archived file hash mismatch')
    code = {name: sha256((_ROOT / name).read_bytes()).hexdigest() for name in _CODE}
    try:
        header = json.loads(data[0], object_pairs_hook=_object)
        rows = [json.loads(line, object_pairs_hook=_object) for line in data[1].splitlines()]
        scores = json.loads(data[2], object_pairs_hook=_object)
        frozen = _header(header)
        _require(fingerprint(scores) == fingerprint(_results(frozen, rows)), 'archived score mismatch')
    except (KeyError, TypeError, AttributeError, OverflowError, IndexError) as exc:
        raise ValueError('malformed run_holdout artifact') from exc

    updated = []
    for q, r in zip(frozen['inputs'], rows, strict=True):
        # A partial or failed call never earns a point, even for a structured reply.
        delivery = deliver(q['context'], q['query'], r['answer'] if r['status'] == 'answered' else '')
        updated.append(dict(r, answer=delivery.text, method=delivery.method))
    report = holdout.score_run(frozen, updated)
    report.update(replay=True, iid=False, timing='original collection only')
    detail, changes = [], Counter()
    for old, new, prior, current in zip(rows, updated, scores['checked']['cases'], report['cases'], strict=True):
        before, after = prior['correct'], current['correct']
        changed = old['delivered'] != new['answer'] or old['method'] != new['method']
        changes['changed'] += changed
        changes['improved'] += after and not before
        changes['regressed'] += before and not after
        detail.append(dict(id=old['id'], status=old['status'], answer=old['answer'],
                           original_delivered=old['delivered'], original_method=old['method'],
                           delivered=new['answer'], method=new['method'], changed=changed,
                           was_correct=before, correct=after))
    stopped = any(x['stop'] for x in (*scores.values(), report)) or any(r['status'] != 'answered' for r in rows)
    return dict(original=scores, report=report, replay=detail, changes=dict(changes), stop=stopped,
                files=files, code=code, original_sha256=files[path.name], code_sha256=code[_CODE[0]],
                model_sha256=header['model_sha256'], executable_sha256=header['executable_sha256'],
                pinned=expected is not None, model_calls=0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('path', type=Path)
    options = parser.parse_args()
    try:
        result = replay(options.path)
    except (OSError, ValueError):
        parser.error('missing, malformed or inconsistent holdout artifacts')
    sys.stdout.buffer.write((encode(result) + '\n').encode('utf-8'))
    raise SystemExit(int(result['stop']))
