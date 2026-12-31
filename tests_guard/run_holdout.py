"""Freeze the isolated short-answer holdout and collect one offline response per case."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path

from memory_guard.ledger import fingerprint, encode
from .holdout import freeze_inputs, score_run
from .local_eval import SYSTEM, digest, infer, local_runner


def compare(frozen, results):
    return dict(raw=score_run(frozen, results),
                checked=score_run(frozen, [dict(row, answer=row['delivered']) for row in results]))


def collect(frozen, local, stream):
    if frozen['system'] != SYSTEM:
        raise ValueError('system prompt changed after freeze')
    results = []
    report = compare(frozen, results)
    for item in frozen['inputs']:
        answer = infer(local, dict(item, must=[], forbid=[]))
        for field in ('checked', 'matched', 'missing', 'forbidden'):
            answer.pop(field, None)
        answer['digest'] = frozen['digest']
        stream.write(encode(answer) + '\n')
        stream.flush()
        results.append(answer)
        report = compare(frozen, results)
        if any(r['stop'] for r in report.values()):
            break
    return report


def save(path, data):
    with path.open('x', encoding='utf-8') as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def run(args):
    paths = [args.output.with_suffix(ext) for ext in ('.inputs.json', '.jsonl', '.scores.json')]
    if any(p.exists() for p in paths):
        raise FileExistsError('refusing to replace an earlier run')
    factory = freeze_inputs
    if args.transfer:
        from .transfer_check import freeze_inputs as factory
    frozen = factory()
    data = dict(frozen=frozen, model_sha256=digest(args.model), executable_sha256=digest(args.runner),
                settings=dict(temperature=0, seed=13, max_tokens=128),
                frozen_at=datetime.now(timezone.utc).isoformat())
    save(paths[0], dict(data, digest=fingerprint(data)))
    print('frozen', len(frozen['inputs']), frozen['digest'], flush=True)
    with paths[1].open('x', encoding='utf-8') as stream, local_runner(
            args.runner.resolve(), args.model.resolve(), slots=1) as local:
        report = collect(frozen, local, stream)
    save(paths[2], report)
    for name, r in report.items():
        print(name, r['violations'], {k: (v['numerator'], v['denominator']) for k, v in r['metrics'].items()})
    return 1 if any(r['stop'] or r['metrics']['missing']['numerator'] for r in report.values()) else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--transfer', action='store_true', help='use the separate task handoff set')
    for name in ('runner', 'model', 'output'):
        parser.add_argument('--' + name, type=Path, required=True)
    raise SystemExit(run(parser.parse_args()))
