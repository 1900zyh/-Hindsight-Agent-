"""Synthetic host storage for the real SDK intake integration.

The JSON index and SQLite files live only below the temporary test home. This
fixture supplies an explicitly authorized host and uses real PrivacyStore and
PreferenceBatch behavior with a deterministic verdict. The JSON index is a
test fixture and supplies no production queue or durable recovery contract.
There is no network client or model.
"""
from dataclasses import asdict
import json
from pathlib import Path
import sys

repo, home, action = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, str(repo))
from memory_guard.__main__ import dispatch
from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate

index_path = home / 'host-index.json'

def load():
    return json.loads(index_path.read_text(encoding='utf-8'))

def save(index):
    index_path.write_text(json.dumps(index), encoding='utf-8')

def host_turn(value):
    value = dict(value)
    for key in ('sources', 'sensitive'):
        value[key] = tuple(value[key])
    return HostTurn(**value)

if action == 'init':
    dispatch('init', home, dict(client='dsh', project='synthetic-project'))
    save(dict(sequence=0, rows=[]))
    with PrivacyStore(home / 'dsh/privacy.sqlite3', 'dsh') as store:
        store.manual('format', 'MANUAL_KEEP')
    print(json.dumps(dict(status='initialized')))
    raise SystemExit

requests = []

def history(client, after):
    assert client == 'dsh'
    return sorted((row['seq'], PreferenceCandidate(**row['candidate']))
                  for row in load()['rows'] if row['candidate'] and row['seq'] > after)

def lookup(client, project, turn):
    assert (client, project) == ('dsh', 'synthetic-project')
    return next((host_turn(row['source']) for row in load()['rows']
                 if row['source']['turn_id'] == turn), None)

def infer(route, payload):
    assert route == 'preference' and payload['max_total_tokens'] == 8
    requests.append(route)
    if action == 'withdraw-during-infer':
        index = load()
        row, = [row for row in index['rows'] if row['candidate']]
        index['sequence'] += 1
        row['seq'] = index['sequence']
        row['source'].update(version='v2', withdrawn=True)
        save(index)
    return dict(accepted=True, total_tokens=1)

with PrivacyStore(home / 'dsh/privacy.sqlite3', 'dsh') as store:
    batch = PreferenceBatch(store, history, lookup, infer, 'synthetic-project', 8)
    report = None
    if action == 'register':
        payload = json.load(sys.stdin)
        source = host_turn(payload['source'])
        admission = payload['admission']
        assert admission['owner'] is True and admission['primary_session'] is True
        assert source.source_client == source.session_client == 'dsh'
        assert source.project == 'synthetic-project'
        assert source.turn_id == json.dumps([admission['session_id'], admission['message_id']], separators=(',', ':'))
        index = load()
        assert not any(row['source']['turn_id'] == source.turn_id for row in index['rows'])
        candidate = payload['candidate']
        if candidate is not None:
            value = PreferenceCandidate(**candidate)
            assert value.project == source.project and value.turn_id == source.turn_id
            assert value.quote == source.text
        index['sequence'] += 1
        index['rows'].append(dict(seq=index['sequence'], source=asdict(source), candidate=candidate))
        save(index)
        receipt = dict(stored=True, turn_id=source.turn_id, source_version=source.version)
    elif action == 'learn':
        report = batch.run()
        assert report['outcomes'] == ['active']
        receipt = {}
    elif action == 'withdraw-during-infer':
        report = batch.run(mode='reanalyze')
        assert report['outcomes'] == ['stale'] and report['cursor'] == 1
        assert store.trace('theme') == []
        receipt = {}
    elif action == 'inspect':
        receipt = {}
    else:
        raise AssertionError('Unknown fixture action')
    print(json.dumps(dict(receipt, status='ok', action=action, outcomes=None if report is None else report['outcomes'],
                          preferences=store.preferences(), indexRows=len(load()['rows']),
                          syntheticInferCalls=len(requests), realModelCalls=0)))
