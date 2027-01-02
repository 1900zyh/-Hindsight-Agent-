"""Optional isolated, local answer diagnostics. No upstream model client.

Requires an explicitly supplied llama-server binary and a local GGUF file.
Starts a temporary authenticated process bound to IPv4 loopback only. A new
run writes its frozen inputs before inference and keeps incomplete attempts.
"""
import argparse
from collections import Counter
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
import time
import unicodedata

from memory_guard.answers import ANSWER_RULES as SYSTEM, present
from memory_guard.delivery import deliver
from memory_guard.evaluation import ratio
from memory_guard.ledger import encode, fingerprint
from .local_questions import questions

def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


@contextmanager
def local_runner(binary, model, *, slots=2):
    with tempfile.TemporaryDirectory(prefix='guard-local-') as temp:
        home = Path(temp)
        secret = secrets.token_hex(24)
        (home / 'session.key').write_text(secret + '\n', encoding='ascii')
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {'SYSTEMROOT', 'PATH', 'WINDIR', 'COMSPEC', 'PROGRAMFILES', 'PROGRAMDATA', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        env.update({k: temp for k in ('HOME', 'USERPROFILE', 'LOCALAPPDATA', 'APPDATA', 'TEMP', 'TMP')})
        args = [str(binary), '--model', str(model), '--offline', '--host', '127.0.0.1', '--port', str(port),
                '--api-key-file', 'session.key', '--no-webui', '--no-slots', '--cache-ram', '0',
                '--parallel', str(slots), '-c', str(slots * 4096), '-ngl', 'auto', '--alias', 'local-only']
        with (home / 'server.log').open('wb') as log:
            process = subprocess.Popen(args, cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        def local(path, payload=None, timeout=60):
            with closing(HTTPConnection('127.0.0.1', port, timeout=timeout)) as conn:
                conn.request('POST' if payload else 'GET', path,
                             body=encode(payload).encode() if payload else None,
                             headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + secret})
                result = conn.getresponse()
                if result.status != 200:
                    raise OSError('local runner status %d' % result.status)
                return json.loads(result.read())
        try:
            deadline = time.monotonic() + 90
            while True:
                if process.poll() is not None:
                    raise RuntimeError('local process failed, exit %s' % process.returncode)
                try:
                    if local('/health', timeout=1).get('status') == 'ok':
                        break
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError('local startup failed')
                time.sleep(.25)
            yield local
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(5)


def normalized(value):
    return ''.join(unicodedata.normalize('NFKC', value).casefold().split())


def assess(row, answer):
    text = normalized(answer)
    missing = [group for group in row['must'] if not any(normalized(p) in text for p in group)]
    forbidden = [term for term in row['forbid'] if normalized(term) in text]
    forbidden.extend(pattern for pattern in row.get('forbid_regex', []) if re.search(pattern, text))
    exact = row.get('exact')
    matched = bool(text) and not missing and not forbidden and (exact is None or text == normalized(exact))
    return dict(matched=matched, missing=missing, forbidden=forbidden)


def infer(local, case):
    messages = [{'role': 'system', 'content': SYSTEM}, *case.get('history', []),
                {'role': 'user', 'content': '本轮记录\n' + case['context'] + '\n问题\n' + case['query']}]
    # No criteria, case ID, expected string or reference answer is sent.
    body = dict(messages=messages, temperature=0, seed=13, max_tokens=128, stream=False,
                model='local-only', cache_prompt=False)
    start = time.perf_counter()
    status, answer, tokens = 'error', '', {}
    try:
        response = local('/v1/chat/completions', body)
        choice = response['choices'][0]
        answer = choice['message']['content'].strip()
        tokens = {k: v for k, v in response['usage'].items() if type(v) is int}
        status = 'answered' if choice['finish_reason'] == 'stop' and answer else 'incomplete'
        if tokens['completion_tokens'] > 128:
            raise RuntimeError('local token cap exceeded')
    except TimeoutError:
        status = 'timeout'
    except (OSError, KeyError, ValueError, IndexError):
        status = 'error'
    outcome = assess(case, answer)
    delivered = deliver(case['context'], case['query'], answer if status == 'answered' else '')
    checked = assess(case, delivered.text)
    if status != 'answered':
        outcome['matched'] = False
        checked['matched'] = False
    return dict(id=case['id'], status=status, answer=answer, usage=tokens, messages_digest=fingerprint(messages),
                delivered=delivered.text, method=delivered.method, checked=checked,
                elapsed_ms=round((time.perf_counter() - start) * 1000, 3), **outcome)


def run(opts):
    from concurrent.futures import ThreadPoolExecutor
    evidence = json.loads(opts.evidence.read_bytes())
    inputs = questions(evidence)
    for row in inputs:
        # Respect the producer's original cap, including compact risk projections.
        budget = row.get('budget', max(1800, len(row['context'].encode())))
        row['context'] = present(row['context'], row['query'], budget=budget)
    ids = [row['id'] for row in inputs]
    if len(ids) != len(set(ids)) or any(s not in row['context'] for row in inputs for s in row['injected']):
        raise ValueError('duplicate id or missing in-context evidence')
    data = dict(split='diagnostic', model=opts.model.name, model_sha256=digest(opts.model),
                executable_sha256=digest(opts.runner), system=SYSTEM, inputs=inputs,
                settings=dict(temperature=0, seed=13, max_tokens=128), receipts_sha256=digest(opts.evidence))
    frozen = dict(**data, digest=fingerprint(data), frozen_at=datetime.now(timezone.utc).isoformat())
    with opts.output.with_suffix('.inputs.json').open('x', encoding='utf8') as f:
        json.dump(frozen, f, ensure_ascii=False, indent=2)
    print('frozen', len(inputs), frozen['digest'], flush=True)
    results = []
    with opts.output.open('x', encoding='utf8') as f, local_runner(opts.runner.resolve(), opts.model.resolve()) as local:
        with ThreadPoolExecutor(2) as pool:
            for row in pool.map(lambda q: infer(local, q), inputs):
                f.write(encode(dict(row, digest=frozen['digest'])) + '\n')
                f.flush()
                results.append(row)
                if not row['checked']['matched'] and not row['id'].endswith('observations'):
                    print('review', row['id'], row['status'], row['delivered'][:100], flush=True)
                if len(results) % 20 == 0:
                    print('responses', len(results), flush=True)
    print('responses', len(results), Counter(r['status'] for r in results))
    for arm in ('observations', 'mixed'):
        selected = [r for r in results if r['id'].startswith('M006-world_pending_43-') and r['id'].endswith(arm)]
        print(arm, ratio(sum(r['matched'] for r in selected), len(selected)))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ('runner', 'model', 'evidence', 'output'):
        parser.add_argument('--' + arg, required=True, type=Path)
    run(parser.parse_args())
