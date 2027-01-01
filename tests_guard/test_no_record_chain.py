"""M020/M097. One synthetic host, a temporary outbox and no network or model.

The host supplies the opt-out flag and parent IDs. The input history is in
memory, outside the stores being audited. The transport and OS sealing service
are fixtures so the actual queued body can be inspected before and after retry.
"""
from contextlib import ExitStack
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from codex import delivery
from memory_guard.__main__ import dispatch
from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, turn_key


SCOPE = dict(client='codex', project='isolated')
PRIVATE = 'synthetic-prompt-020'
ATTACHMENT = 'synthetic-attachment-020'
DERIVED = 'periwinkle'
SENSITIVE = 'synthetic-literal-097'
HEADER = 'synthetic-header-097'
FORBIDDEN = (PRIVATE, ATTACHMENT, DERIVED, SENSITIVE, HEADER)
ALLOWED = 'Always use metric units.'


def _require(condition, reason):
    if not condition:
        raise AssertionError(reason)  # Keep even failed receipts free of payloads.


def _inspect(home, *captures):
    blobs = [json.dumps(captures).encode()]
    blobs.extend(path.read_bytes() for path in home.rglob('*') if path.is_file())
    hits = sum(marker.encode() in blob for marker in FORBIDDEN for blob in blobs)
    _require(hits == 0, 'unexpected content in controlled output or local storage')
    return hits


def _learn(path, proposals):
    # Replay even the excluded candidates as apparently valid, unflagged user
    # turns. The persisted exclusion must stop them before original lookup.
    lookups, calls, scans = [], [], {}

    def history(client, after):
        return ((seq, row) for seq, row in enumerate(proposals, 1) if seq > after)

    def lookup(client, project, turn):
        lookups.append(turn)
        row = next(item for item in proposals if item.turn_id == turn)
        return HostTurn(client, client, project, turn, 'user', row.quote)

    def infer(route, payload):
        calls.append((route, deepcopy(payload)))
        return dict(accepted=True, total_tokens=8)

    for mode in ('incremental', 'full', 'reanalyze'):
        with PrivacyStore(path, 'codex') as policy:
            batch = PreferenceBatch(policy, history, lookup, infer, 'fixture', 64)
            report = batch.run(mode=mode)
            expected = 'reused' if mode == 'full' else 'active'
            _require(report['outcomes'] == ['excluded', expected, 'excluded'], 'unexpected learning decision')
            _require(report['cursor'] == 3 and not report['paused'], 'incomplete batch')
            scans[mode] = report['calls']
    # New judgments recheck before/after analysis and before return. Reuse
    # checks intake and return. Excluded originals must never reach lookup.
    _require(lookups == ['ordinary'] * 10, 'excluded original reached lookup')
    _require(len(calls) == 2 and all(route == 'preference' and req['original'] == ALLOWED
                                     for route, req in calls), 'unexpected inference input')
    return scans, calls


def run_drill():
    """Return counts only, after all checks and temporary-directory cleanup."""
    proposals = [PreferenceCandidate('isolated', 'private', 'borders', PRIVATE, f'Always use {PRIVATE} borders.'),
                 PreferenceCandidate('isolated', 'ordinary', 'units', 'metric', ALLOWED),
                 PreferenceCandidate('isolated', 'reference', 'theme', DERIVED, f'Always use {DERIVED} theme.')]
    outbound, logs, accepted = [], [], []
    offline = True

    def request(bank, endpoint, data=None, timeout=None):
        outbound.append((bank, endpoint, deepcopy(data)))
        if offline:
            raise TimeoutError(SENSITIVE)
        if endpoint.startswith('operations/'):
            return dict(operation_id=endpoint.split('/')[1], operation_type='batch_retain',
                        status='completed' if accepted else 'not_found')
        accepted.append(deepcopy(data))
        return {'success': True, 'bank_id': bank, 'async': True, 'items_count': 1,
                'operation_id': data['operation_id']}

    def log(event, bank, **fields):
        logs.append((event, bank, fields))

    # Use inspectable serialization in this disposable fixture only. Neither
    # the user's DPAPI profile nor a live Codex state directory is accessed.
    with TemporaryDirectory(prefix='guard-no-record-') as tmp, \
            patch.object(delivery, '_seal', lambda body, *_: json.dumps(body)), \
            patch.object(delivery, '_unseal', lambda record, *_: json.loads(record['sealed'])):
        home = Path(tmp).resolve()
        path = home / 'codex' / 'privacy.sqlite3'
        outbox = delivery.Delivery(home, 'fixture', request, log)
        facts = []
        for n, row in enumerate(proposals, 1):
            turn = turn_key(row.project, row.turn_id)
            private = row.turn_id == 'private'
            parents = ['private'] if row.turn_id == 'reference' else []
            attachment = PRIVATE + ' ' + ATTACHMENT if private else 'safe excerpt ' + SENSITIVE
            prompt = ('本轮不要记录。' if private else '') + row.quote
            packet = dict(content=prompt, attachments=[dict(text=attachment)], headers={'X-Api-Key': HEADER},
                          document_id='codex-turn-' + UUID(int=n).hex)
            fact = dict(SCOPE, turn_id=row.turn_id, claim=dict(subject='sample', attribute=row.key),
                        event_id='event-' + row.turn_id, source='source-' + row.turn_id, kind='world',
                        value=prompt, fragment=attachment, sensitive=[SENSITIVE])
            facts.append(fact)
            # Give the parent list and record flag only at intake. Later
            # paths must rely on stable IDs across store reopenings.
            result = dispatch('ingest', home, dict(fact, record=not private, sources=parents))
            with PrivacyStore(path, 'codex') as policy:
                queued = policy.guard(turn, packet, channel='queue', sensitive=[SENSITIVE])
                if row.turn_id != 'ordinary':
                    _require(result == {'status': 'excluded'} and queued is None, 'unwanted intake or queue entry')
                    for channel in ('stop', 'model', 'diagnostics', 'retry', 'backfill'):
                        _require(policy.guard(turn, packet, channel=channel) is None, 'excluded route reopened')
                    continue
                _require(result == {'revision': 1} and queued is not None, 'ordinary turn was lost')
                with ExitStack() as locks:
                    body, record = outbox.prepare(queued, str(UUID(int=n)), locks)
                    outbox.send(body, record)

        pending = list(outbox.queue.glob('*.json'))
        attempts = len(outbound)
        _require(len(pending) == 1 and attempts == 2 and not accepted, 'outage was not exercised')
        queued_body = json.loads(json.loads(pending[0].read_bytes())['sealed'])
        item, = queued_body['items']
        _require(item['content'] == ALLOWED and item['attachments'] == [{'text': 'safe excerpt [redacted]'}]
                 and item['headers'] == {'X-Api-Key': '[redacted]'}, 'unexpected queued content')
        hits = _inspect(home, queued_body, outbound, logs)

        offline = False
        reopened = delivery.Delivery(home, 'fixture', request, log)
        with PrivacyStore(path, 'codex') as policy:
            def allowed():
                return policy.guard(turn_key('isolated', 'ordinary'), True, channel='retry') is True

            for _ in range(2):  # Missing operation, then independent completion poll.
                reopened.check(allowed, float('inf'))
        sent = [data for _, route, data in outbound if route == 'memories']
        _require(sent == [queued_body] * 3 and accepted == [queued_body], 'wrong retry payload or count')
        remaining = len(list(reopened.queue.glob('*.json')))
        _require(remaining == 0 and not list(reopened.pending.iterdir()), 'queue not drained')
        _require('submission_unknown' in [event for event, *_ in logs], 'outage diagnostic missing')

        backfill = [dispatch('ingest', home, fact) for fact in facts]
        _require(backfill == [{'status': 'excluded'}, {'revision': 1}, {'status': 'excluded'}], 'backfill mismatch')
        scans, inference = _learn(path, proposals)
        with PrivacyStore(path, 'codex', readonly=True) as policy:
            prefs = policy.preferences()
            _require(prefs == {'units': 'metric'} and not policy.reviews(), 'wrong preferences after restart')
            derived = len(policy.trace('theme'))
            _require(not policy.trace('borders') and derived == 0, 'excluded preference evidence')
            trace, = policy.trace('units')
            _require(trace['turn'] == policy.turn_ref(turn_key('isolated', 'ordinary')), 'wrong preference source')
            diagnostics = policy.diagnostics()
        saved = dispatch('resolve', home, dict(SCOPE, claim=facts[1]['claim']))
        bridge = dispatch('bridge', home, dict(SCOPE, query='units'))
        retained = (saved['status'] == 'verified' and saved['value'] == ALLOWED and ALLOWED in bridge['context']
                    and saved['event'] == facts[1]['event_id'] and saved['revision'] == 1
                    and saved['evidence'] == bridge['injected'] == [facts[1]['source']])
        _require(retained, 'ordinary record did not survive replay')
        hits += _inspect(home, outbound, logs, accepted, inference, prefs, diagnostics, saved, bridge)
        return dict(cases=['M020', 'M097'], transport='in_process', offline_attempts=attempts,
                    queued=len(pending), queue_after=remaining, accepted=len(accepted),
                    excluded_backfills=backfill.count({'status': 'excluded'}), learning_calls=scans,
                    preferences=len(prefs), derived_preferences=derived, retained=retained, marker_hits=hits)


class NoRecordChainTests(unittest.TestCase):
    def test_M020_M097_outage_replay_and_learning(self):
        receipt = run_drill()
        self.assertEqual(receipt['learning_calls'], dict(incremental=1, full=0, reanalyze=1))
        self.assertEqual(receipt['marker_hits'], 0)
        self.assertTrue(receipt['retained'])


if __name__ == '__main__':
    unittest.main()
