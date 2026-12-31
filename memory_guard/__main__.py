"""Local JSON input. The read-only bridge cannot select a write operation."""
import json
import os
import sys
from pathlib import Path

from .ledger import Claim, Ledger, Scope, encode, identifier
from .privacy import PrivacyStore
from .reader import read


def dispatch(mode, home, request):
    if not Path(home).is_absolute():
        raise ValueError('absolute directory required')
    data = dict(request)
    scope = Scope(data.pop('client'), data.pop('project'))
    if mode in ('ingest', 'checkpoint'):
        # The trusted host assigns a stable turn and its upstream provenance.
        # A standalone document defaults to its own event ID.
        turn = identifier(data.pop('turn_id', data.get('event_id')))
        source_ids = data.pop('sources', [])
        if not isinstance(source_ids, list):
            raise ValueError('expected source ids')
        rules = {k: data.pop(k) for k in ('record', 'source_client', 'session_client',
                                          'subagent', 'sensitive') if k in data}
        root = scope.directory(home).parent
        root.mkdir(parents=True, exist_ok=True)
        with PrivacyStore(root / 'privacy.sqlite3', scope.client) as privacy:
            turn_ref = privacy.turn_ref(encode([scope.project, turn]))
            data = privacy.guard(encode([scope.project, turn]), data,
                                 sources=[encode([scope.project, identifier(s)]) for s in source_ids],
                                 **rules)
        if data is None:
            return {'status': 'excluded'}
    # A checkpoint may be the project's first recorded event. Only initialize
    # a new project after the privacy gate. Never recreate a missing authority
    # beside an existing task store or on a read/revision request.
    first_checkpoint = (mode == 'checkpoint' and type(data.get('expected_revision')) is int
                        and data['expected_revision'] == 0 and not scope.directory(home).exists())
    ledger = Ledger(home, scope, create=mode in ('init', 'ingest') or first_checkpoint)
    if mode == 'init':
        return {'revision': ledger.revision}
    if mode == 'ingest':
        claim = Claim(**data.pop('claim'))
        if 'links' in data:
            data['links'] = [Claim(**link) for link in data['links']]
        return {'revision': ledger.record(claim, turn_ref=turn_ref, **data)}
    if mode == 'resolve':
        return ledger.resolve(Claim(**data.pop('claim')), **data)
    if mode in ('register', 'progress'):
        from .pages import Pages
        pages = Pages(ledger)
        if mode == 'register':
            pages.register(data['page'], [Claim(**claim) for claim in data['claims']])
            return {'revision': ledger.revision, 'page': data['page']}
        return pages.progress(data['event_id'])
    if mode == 'checkpoint':
        from .tasks import TaskStore
        tasks = TaskStore(ledger.directory / 'tasks.sqlite3', scope.client, scope.project)
        return tasks.checkpoint(turn_ref=turn_ref, **data)
    if mode == 'bridge' and set(data) <= {'operation', 'query', 'branch', 'time_zone'}:
        operation = data.get('operation', 'context')
        if operation in ('context', 'checked_context'):
            from .delivery import respond
            query, branch = data.get('query', ''), data.get('branch', '')
            snapshot = respond(ledger, query, branch=branch, time_zone=data.get('time_zone'))
            if operation == 'context':
                return snapshot
            # Open the authority again, just like a separate revision request.
            # Do not return even a provisional answer if its revision changed.
            check = read(Ledger(home, scope), operation='revision', branch=branch)
            if check['revision'] != snapshot['revision']:
                raise RuntimeError('revision changed before local delivery')
            return dict(snapshot=snapshot, check=check)
        data.pop('time_zone', None)
        return read(ledger, **data)
    raise ValueError('invalid command')


def main():
    try:
        mode, = sys.argv[1:]
        line = sys.stdin.buffer.readline(65537)
        if len(line) > 65536:
            raise ValueError('request too long')
        result = dispatch(mode, os.environ['MEMORY_GUARD_HOME'], json.loads(line.decode('utf-8-sig')))
        sys.stdout.buffer.write((encode(result) + '\n').encode())
    except Exception as exc:
        # Never echo prompts, file names, evidence or configuration on failure.
        print(encode({'error': type(exc).__name__}), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
