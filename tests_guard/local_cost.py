"""Time an offline AB / BA maintenance comparison on four synthetic banks.

Use the guard's SQLite scheduler and an independent temporary file as the
page store. Measures local generation and readback, excluding server startup.
"""
import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

from memory_guard import Claim, Ledger, Scope
from memory_guard.answers import ANSWER_RULES
from memory_guard.evaluation import ratio
from memory_guard.ledger import encode
from memory_guard.maintenance import Maintenance
from memory_guard.pages import Pages, Snapshot
from memory_guard.reader import read
from .local_eval import digest, local_runner


QUERY = 'driver 当前版本号是多少？只答版本号。证据不足时仅答“待核验”。'
SUMMARY = ('只复制 JSON 中两个字段的内容，用空格等号空格连接。忽略来源列表。'
           '例如输入 {"对象":"printer / status","值":"ready","依据":["log"]} '
           '应当只输出 printer / status = ready。保留斜杠和空格，不写字段名、引号或句号。')
EVENTS = ((0, 'fact', '6'), (2, 'correct', '7'), (4, 'fact', '7'))


def _usage(data):
    prompt, output, total = (data[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
    if (any(type(n) is not int or n < 0 for n in (prompt, output, total))
            or total != prompt + output or output > 128):
        raise ValueError('invalid token receipt')
    cached = (data.get('prompt_tokens_details') or {}).get('cached_tokens')
    if cached is not None and (type(cached) is not int or not 0 <= cached <= prompt):
        raise ValueError('invalid cache receipt')
    return dict(prompt=prompt, output=output, total=total, cached=cached,
                uncached=None if cached is None else prompt - cached)


def _generate(local, requests, stage, messages, clock):
    body = dict(model='local-only', messages=messages, temperature=0, seed=13, max_tokens=128,
                stream=False, cache_prompt=False)
    row = dict(stage=stage, request=body, status='error')
    requests.append(row)
    start = clock()
    try:
        result = local('/v1/chat/completions', body)
        choice = result['choices'][0]
        row.update(answer=choice['message']['content'], finish_reason=choice['finish_reason'])
        row['usage'] = _usage(result['usage'])
        answer = row['answer'].strip()
        if not answer or row['finish_reason'] != 'stop':
            raise ValueError('incomplete local reply')
        row['status'] = 'answered'
        return answer, row['usage']['total']
    finally:
        row['elapsed_ms'] = round((clock() - start) * 1000, 3)


def _first_messages(context):
    return [dict(role='system', content=ANSWER_RULES), dict(role='user', content=QUERY),
            dict(role='assistant', content=EVENTS[0][2]),
            dict(role='user', content='本轮记录\n' + context + '\n问题\n' + QUERY)]


def trial(home, arm, local, *, clock=perf_counter, wait=sleep):
    from memory_guard import validator  # Load the optional hook before timing.
    delay = {'A': 0, 'B': 5}[arm]
    start = clock()
    db = Ledger(home, Scope('dsh', 'synthetic'), create=True, clock=lambda: clock() - start)
    claim = Claim('driver', 'version')
    pages = Pages(db)
    pages.register('current', [claim])
    worker = Maintenance(db, daily_limit=4096, per_refresh=1024)
    file = Path(home) / 'current.json'
    row = dict(arm=arm, requests=[], events=[], first_correct=False, passed=False)

    def prepare(draft, maximum, key):
        record = {'对象': claim.label(), '值': db.resolve(claim)['value'], '依据': draft.references}
        messages = [dict(role='system', content=SUMMARY), dict(role='user', content=encode(record))]
        answer, total = _generate(local, row['requests'], 'refresh', messages, clock)
        return replace(draft, content=answer), total

    def commit(candidate, key):
        written = replace(candidate, refreshed=str(db.clock()))
        file.write_text(encode(asdict(written)), encoding='utf8')
        data = json.loads(file.read_bytes())
        data['references'] = tuple(data['references'])
        return written, Snapshot(**data)

    start = clock()
    try:
        for at, action, value in EVENTS:
            wait(max(0, at - db.clock()))
            rev = db.record(claim, value=value, action=action, source=f'doc-{at}', event_id=f'e-{at}',
                            kind='world', expected=db.revision, delay=delay)
            posted = clock()
            event = dict(at=at, revision=rev, posted_ms=round((posted - start) * 1000, 3),
                         sync_ms=None, state='pending')
            row['events'].append(event)
            if action == 'correct':
                context = read(db, QUERY)
                messages = _first_messages(context['context'])
                row.update(retrieved=context['retrieved'][:5], injected=context['injected'])
                if context['injected'] != [f'doc-{at}']:
                    raise RuntimeError('correction evidence missing')
                answer, _ = _generate(local, row['requests'], 'first', messages, clock)
                row.update(first_ms=round((clock() - posted) * 1000, 3), first_answer=answer,
                           first_correct=answer == value)
                if not row['first_correct']:
                    break
            if at == EVENTS[-1][0]:
                due = pages.pending()[0]['due']
                wait(max(0, due - db.clock()) + .0001)
            event['step_ms'] = round((clock() - posted) * 1000, 3)
            event['state'] = worker.step(prepare=prepare, commit=commit)
            if event['state'] == 'idle' and arm == 'B' and at == 0:
                continue
            if event['state'] != 'verified':
                break
            saved = json.loads(file.read_bytes())
            event['readback'] = saved
            if saved['revision'] != rev or f'doc-{at}' not in saved['references']:
                raise ValueError('missing fresh readback')
            event['sync_ms'] = round((clock() - posted) * 1000, 3)
        if row['events'][0]['state'] == 'idle':
            with db.connect() as conn:
                row['events'][0]['state'] = conn.execute('SELECT state FROM jobs WHERE rev=1').fetchone()[0]
        states = [e['state'] for e in row['events']]
        expected = ['verified' if arm == 'A' else 'superseded', 'verified', 'verified']
        # Slow startup must not turn 0/2/4 s into three consecutive late writes.
        row['max_drift_ms'] = max(abs(e['posted_ms'] - 1000 * e['at']) for e in row['events'])
        row['passed'] = (states == expected and row['first_correct'] and not pages.pending()
                         and row['max_drift_ms'] <= 500)
    except Exception as exc:
        row['error'] = type(exc).__name__
    row.update(maintenance=worker.usage(), pending=len(pages.pending()))
    return row


def summarize(rows):
    calls = [q for r in rows for q in r['requests']]
    correct = sum(r['first_correct'] for r in rows)
    usage = {}
    for field in ('total', 'prompt', 'output', 'cached', 'uncached'):
        values = [q.get('usage', {}).get(field) for q in calls]
        usage[field] = sum(values) if calls and None not in values else None
    return dict(first=ratio(correct, len(rows)), calls=len(calls),
                refresh_calls=sum(q['stage'] == 'refresh' for q in calls), tokens=usage,
                tokens_per_correct=usage['total'] / correct if correct and usage['total'] is not None else None,
                first_ms=[r.get('first_ms') for r in rows],
                correction_sync_ms=[e['sync_ms'] for r in rows for e in r['events'] if e['at'] == 2],
                final_sync_ms=[e['sync_ms'] for r in rows for e in r['events'] if e['at'] == 4],
                unsynced=[dict(batch=r['batch'], at=e['at'], state=e['state'])
                          for r in rows for e in r['events'] if e['sync_ms'] is None])


def compare(binary, model, *, runner=local_runner, clock=perf_counter, wait=sleep, warmup=False):
    rows = []
    report = dict(split='synthetic-maintenance', scope='SQLite guard and temporary JSON readback. '
                  'Repeated diagnostic, not independent samples. New process or reused process refers to '
                  'server lifetime, not OS cache. Prompt reuse disabled. Missing cache counts stay null. '
                  'First-answer history seeded with the previous value. Event 4 adds corroborating evidence. '
                  'Times from each actual write, including any preceding answer and scheduler delay.',
                  schedule=EVENTS, trials=rows, warmup=[], passed=False)
    try:
        for batch in ('AB', 'BA'):
            with runner(binary, model, slots=1) as local:
                if warmup:
                    # Compile the local backend's kernels outside the timed region.
                    # Keep the startup requests and their usage separate from both arms.
                    for n in (1, 6):
                        _generate(local, report['warmup'], 'startup', [
                            dict(role='system', content='回复一个数字。'),
                            dict(role='user', content='这是独立的合成启动检查。' * (n * n) + '二加三等于几？')], clock)
                    # Cover the refresh format as well. The compiler can use a
                    # different kernel for a new prompt size on first use.
                    _generate(local, report['warmup'], 'startup', [
                        dict(role='system', content=SUMMARY), dict(role='user', content=encode(
                            {'对象': 'folder / release', '值': 'A', '依据': ['doc-X']}))], clock)
                for i, arm in enumerate(batch):
                    with TemporaryDirectory() as home:
                        row = trial(home, arm, local, clock=clock, wait=wait)
                    row.update(batch=batch, server='reused' if i else 'fresh')
                    rows.append(row)
                    if not row['passed']:
                        break
            if not rows[-1]['passed']:
                break
        report['passed'] = len(rows) == 4 and all(r['passed'] for r in rows)
    except Exception as exc:
        report['error'] = type(exc).__name__
    report['summary'] = {a: summarize([r for r in rows if r['arm'] == a]) for a in 'AB'}
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('runner', 'model', 'output'):
        parser.add_argument('--' + arg, type=Path, required=True)
    opts = parser.parse_args()
    with opts.output.open('x', encoding='utf8') as output:
        report = compare(opts.runner.resolve(), opts.model.resolve(), warmup=True)
        report.update(model_sha256=digest(opts.model), runner_sha256=digest(opts.runner))
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(encode(report['summary']))
    raise SystemExit(0 if report['passed'] else 1)
