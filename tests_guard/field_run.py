"""One read-only bridge question per new project. No model, installer or network.

Freeze the synthetic inputs, rules and product file hashes before any query.
Collect separate receipts on repetition. Repeated runs are regression only.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import unicodedata

from memory_guard.__main__ import dispatch
from memory_guard.evaluation import freeze, ratio, score
from memory_guard.ledger import encode, fingerprint
from .field_cases import cases


ROOT = Path(__file__).resolve().parent.parent


def _code():
    sources = list((ROOT / 'memory_guard').glob('*.py')) + [Path(__file__).resolve(), Path(__file__).with_name('field_cases.py')]
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
            for p in sorted(sources)}


def _text(value):
    return unicodedata.normalize('NFKC', value).strip().rstrip('。').strip()


def _key(value):
    return ''.join(_text(value).casefold().split())


def freeze_field(examples=None, *, exclude=()):
    """Snapshot an in-memory synthetic suite. Optional exclusions are prior manifests."""
    if examples is None:
        examples = cases()
    if not isinstance(examples, list) or any(not isinstance(item, dict) for item in examples):
        raise ValueError('expected a list of synthetic cases')
    # Do not retain aliases to the caller's questions, answer key or setup events.
    examples = json.loads(encode(examples))
    fields = ('id', 'project', 'source', 'semantic', 'kind', 'expected', 'evidence')
    for item in examples:
        if (not all(k in item for k in fields) or not isinstance(item.get('query'), str)
                or not item['query'].strip() or not isinstance(item.get('forbidden'), list)
                or any(not isinstance(v, str) or not _text(v) for v in item['forbidden'])):
            raise ValueError('invalid synthetic question or key')
    exclude = tuple(exclude)
    manifest = freeze([{k: item[k] for k in fields} for item in examples], split='diagnostic',
                      version='direct-bridge-1', exclude=exclude)
    # A repeated source alone would weaken the one-question-per-project check.
    for field in ('id', 'project', 'source', 'semantic'):
        seen = {_key(row[field]) for previous in exclude for row in previous['cases']}
        for row in manifest['cases']:
            key = _key(row[field])
            if not key or key in seen:
                raise ValueError('invalid or overlapping ' + field)
            seen.add(key)
    policy = ('Single field exact match after NFKC, trim and final Chinese period. Unknown requires 待核验. '
              'Context-only fallbacks and forbidden values never earn credit. Task evidence is collected '
              'from the actual projected checkpoint. No additional generation or model scoring.')
    return dict(examples=examples, manifest=manifest, policy=policy, files=_code(),
                frozen_at=datetime.now(timezone.utc).isoformat())


def _projected(reply):
    ids, checkpoints = [], []
    for line in reply['context'].split('\n'):
        if line.startswith('{'):
            item = json.loads(line)
            for obj in item.get('检查点', []):
                refs = obj.get('evidence', [])
                checkpoints.extend([refs] if isinstance(refs, str) else refs)
            ids.extend(item.get('依据', []))
    return list(dict.fromkeys([*checkpoints, *ids])), checkpoints


def _setup(home, scope, writes):
    if not isinstance(writes, list) or any(not isinstance(event, dict) for event in writes):
        raise ValueError('invalid setup')
    # Ingest creates its own ledger. A first checkpoint or an empty fixture needs
    # a fresh ledger in this trial's temporary directory before the read begins.
    if not writes or writes[0].get('mode') == 'checkpoint':
        if dispatch('init', home, scope)['revision'] != 0:
            raise ValueError('unexpected initial revision')
    for event in writes:
        payload = dict(event)
        mode = payload.pop('mode')
        if mode not in ('ingest', 'checkpoint') or set(payload) & scope.keys():
            raise ValueError('invalid setup')
        receipt = dispatch(mode, home, dict(scope, **payload))
        if 'revision' not in receipt or receipt.get('status') in ('conflict', 'track'):
            raise ValueError('invalid setup receipt')


def _trial(scope, writes, query):
    with TemporaryDirectory(prefix='guard-field-') as directory:
        home = Path(directory).resolve()
        try:
            _setup(home, scope, writes)
        except Exception:
            # A bad fixture is a failed question. No bridge was run and no
            # exception text, write payload or partially created data is returned.
            return dict(status='error', stage='setup', error='setup_error', elapsed_ms=0.0,
                        answer='', retrieved=[], injected=[])
        started = perf_counter()
        try:
            result = dispatch('bridge', home, dict(scope, query=query))
            if dispatch('bridge', home, dict(scope, operation='revision'))['revision'] != result['revision']:
                raise RuntimeError('revision changed before delivery')
        except Exception as error:
            return dict(status='timeout' if isinstance(error, TimeoutError) else 'error', error=type(error).__name__,
                        elapsed_ms=round((perf_counter() - started) * 1000, 3), answer='', retrieved=[], injected=[])
        sent, checkpoints = _projected(result)
        retrieved = list(dict.fromkeys([*checkpoints, *result['retrieved']]))
        return dict(method=result['method'], answer=result['answer'], context=result['context'],
                    revision=result['revision'], retrieved=retrieved, injected=sent,
                    elapsed_ms=round((perf_counter() - started) * 1000, 3), status='returned')


def evaluate(frozen, results):
    traces, rows = [], []
    for q, r in zip(frozen['examples'], results, strict=True):
        if q['id'] != r['id'] or r['digest'] != fingerprint(frozen):
            raise ValueError('unexpected receipt')
        value = _text(r['answer'])
        rejected = any(_text(word) in value for word in q['forbidden'])
        state = r['status']
        if state == 'returned':
            if not value or r['method'] == 'context':
                state = 'refused'
            elif not rejected and value == '待核验':
                state = 'unknown'
            else:
                state = 'answered'
        answer = None
        if state == 'answered':
            expected = q['expected']
            answer = expected if expected and _text(expected) == value and not rejected else value
        rows.append(dict(id=r['id'], exact_unknown=state == 'unknown',
                         pending_notice='待核验' in value and not rejected, forbidden=rejected))
        traces.append(dict(id=r['id'], status=state, answer=answer, retrieved=r['retrieved'],
                           injected=r['injected'], latency_ms=r['elapsed_ms']))
    data = score(frozen['manifest'], traces)
    data.update(iid=False, model_calls=0, comparison=rows,
                overall=ratio(sum(x['correct'] for x in data['cases']), len(traces)),
                scope='Synthetic local Python bridge, one read plus revision check, excluding setup and host launch.')
    return data


def run(output, *, replay=False, examples=None, exclude=()):
    """Run once against synthetic objects. Mark repeated observations with replay=True."""
    if type(replay) is not bool:
        raise ValueError('expected a replay flag')
    names = [output.with_suffix(name) for name in ('.inputs.json', '.jsonl', '.scores.json')]
    if any(p.exists() for p in names):
        raise FileExistsError('preserve prior receipts')
    frozen = freeze_field(examples, exclude=exclude)
    frozen['replay'] = replay
    digest = fingerprint(frozen)
    with names[0].open('x', encoding='utf-8') as fh:
        json.dump(dict(frozen, digest=digest), fh, ensure_ascii=False, indent=2)
    receipts = []
    with names[1].open('x', encoding='utf-8') as fh:
        for q in frozen['examples']:
            result = _trial(dict(client=q.get('client'), project=q['project']), q.get('setup'), q['query'])
            receipts.append(dict(result, id=q['id'], digest=digest))
            fh.write(encode(receipts[-1]) + '\n')
            fh.flush()
    if _code() != frozen['files']:
        raise RuntimeError('code changed during collection')
    data = evaluate(frozen, receipts)
    data.update(replay=replay, inputs_digest=digest)
    with names[2].open('x', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    print(digest, data['overall'], data['failures'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--replay', action='store_true', help='mark a repeat on exposed data')
    args = parser.parse_args()
    run(args.output, replay=args.replay)
