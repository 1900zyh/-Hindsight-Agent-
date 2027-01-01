"""Synthetic host index, separate originals and a loopback-only inference server."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from memory_guard.__main__ import dispatch
from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, turn_key


class History:
    def __init__(self, root):
        self.index, self.originals = root / 'proposals.db', root / 'originals.db'
        self.scans, self.lookups = [], []

    def create(self):
        with closing(sqlite3.connect(self.index)) as db:
            db.execute('''CREATE TABLE candidates(seq INTEGER PRIMARY KEY AUTOINCREMENT,
                          client, project, turn, key, value, quote, UNIQUE(client,project,turn,key))''')
        with closing(sqlite3.connect(self.originals)) as db:
            db.execute('CREATE TABLE originals(client, project, turn, body, version, PRIMARY KEY(client,project,turn))')

    def offer(self, turn, *, client='codex', project='alpha', key='units', value='metric',
              quote='Always use metric units.'):
        with closing(sqlite3.connect(self.index)) as db, db:
            db.execute('INSERT OR REPLACE INTO candidates VALUES(NULL,?,?,?,?,?,?)',
                       (client, project, turn, key, value, quote))

    def original(self, turn, *, client='codex', project='alpha', text='Always use metric units.', version='1'):
        with closing(sqlite3.connect(self.originals)) as db, db:
            db.execute('INSERT OR REPLACE INTO originals VALUES(?,?,?,?,?)', (client, project, turn, text, version))

    def changes(self, client, after):
        self.scans.append((client, after))
        with closing(sqlite3.connect(self.index.as_uri() + '?mode=ro', uri=True)) as db:
            rows = db.execute('''SELECT seq,project,turn,key,value,quote FROM candidates
                                 WHERE client=? AND seq>? ORDER BY seq''', (client, after))
            for seq, *fields in rows:
                yield seq, PreferenceCandidate(*fields)

    def lookup(self, client, project, turn):
        self.lookups.append((client, project, turn))
        with closing(sqlite3.connect(self.originals.as_uri() + '?mode=ro', uri=True)) as db:
            row = db.execute('SELECT body,version FROM originals WHERE client=? AND project=? AND turn=?',
                             (client, project, turn)).fetchone()
            if row:
                return HostTurn(client, client, project, turn, 'user', row[0], version=row[1])


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append((self.path, req))
        self.server.arrived.set()
        if not self.server.release.wait(10):
            self.send_error(503)
            return
        if self.path == '/preference':
            accepted = req['original'] == f"Always use {req['value']} {req['key']}."
            response = dict(accepted=accepted)
        elif self.path == '/project':
            response = dict(fragment=req['original'].partition('=')[2].strip())
        else:
            self.send_error(404)
            return
        response['total_tokens'] = self.server.usage
        body = json.dumps(response).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def worker(store, history, port):
    def request(route, payload):
        # Direct loopback socket, independent of proxy and model environment variables.
        with closing(HTTPConnection('127.0.0.1', port, timeout=12)) as conn:
            conn.request('POST', '/' + route, json.dumps(payload).encode(), {'Content-Type': 'application/json'})
            with conn.getresponse() as response:
                if response.status != 200:
                    raise OSError('Model unavailable')
                return json.loads(response.read())

    return PreferenceBatch(store, history.changes, history.lookup, request, 'project-model', max_total_tokens=64)


def query(home, client):
    return dispatch('bridge', home, dict(client=client, project='alpha', query='units'))['context']


def restart():
    """Fresh interpreter, no parent database handles or in-memory exclusions."""
    home, port = Path(sys.argv[1]), int(sys.argv[2])
    history = History(home)
    with PrivacyStore(home / 'codex' / 'privacy.sqlite3', 'codex') as store:
        replay = worker(store, history, port).run(mode='full')
        readings = [dict(context=query(home, 'codex'), values=store.preferences(), reviews=store.reviews(),
                         trace=store.trace('units')) for _ in range(2)]
    print(json.dumps(dict(replay=replay, queries=readings, lookups=history.lookups)))


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='batch-test-')))
        self.history = History(self.home)
        self.history.create()
        for client in ('codex', 'dsh'):
            dispatch('init', self.home, dict(client=client, project='alpha'))
            with self.open(client) as store:
                store.configure(model=client + '-model')
        self.server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), Model))
        self.server.calls, self.server.usage = [], 11
        self.server.arrived, self.server.release = Event(), Event()
        self.server.release.set()
        thread = Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.release.set)

    def open(self, client='codex', *, readonly=False):
        return PrivacyStore(self.home / client / 'privacy.sqlite3', client, readonly=readonly)

    def run_batch(self, client='codex', **options):
        with self.open(client, readonly=options.get('dry_run', False)) as store:
            return worker(store, self.history, self.server.server_port).run(**options)

    def add(self, turn, client='codex', project='alpha'):
        self.history.offer(turn, client=client, project=project)
        self.history.original(turn, client=client, project=project)

    def test_M018_full_scan_and_process_restart_with_unchanged_history(self):
        self.add('old')
        originals = [self.history.index, self.history.originals]
        before = [p.read_bytes() for p in originals]
        with self.open() as store:
            store.manual('units', 'imperial')
            self.assertEqual(self.run_batch()['outcomes'], ['review'])
            self.assertEqual(len(store.reviews()), 1)
            store.withdraw('units')
        self.assertEqual(self.run_batch(mode='full')['outcomes'], ['withdrawn'])
        restarted = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c',
                                    'from tests_guard.test_preference_batch import restart; restart()',
                                    str(self.home), str(self.server.server_port)], cwd=Path(__file__).resolve().parents[1],
                                   check=True, capture_output=True, timeout=20)
        data = json.loads(restarted.stdout)
        self.assertEqual(data['replay']['outcomes'], ['withdrawn'])
        self.assertEqual(data['lookups'], [])
        self.assertEqual(len(data['queries']), 2)
        for reading in data['queries']:
            self.assertNotIn('units', reading.pop('context'))
            self.assertEqual(reading, dict(values={}, reviews=[], trace=[]))
        self.assertEqual([p.read_bytes() for p in originals], before)
        self.assertEqual(len(self.server.calls), 1)

    def test_M057_background_conflict_cannot_replace_the_manual_value(self):
        with self.open() as store:
            store.manual('units', 'imperial')
        self.add('new')
        with ThreadPoolExecutor(max_workers=1) as executor:
            for mode in ('incremental', 'reanalyze'):
                result = executor.submit(self.run_batch, mode=mode).result(timeout=10)
                self.assertEqual(result['outcomes'], ['review'])
                with self.open(readonly=True) as store:
                    self.assertEqual(store.preferences(), {'units': 'imperial'})
                    self.assertEqual(store.reviews(), [dict(key='units', value='metric', projects=1, context='')])
        self.assertIn('imperial', query(self.home, 'codex'))
        self.assertEqual(len(self.server.calls), 2)
        self.assertNotIn('imperial', json.dumps(self.server.calls))

    def test_M059_incremental_range_full_reuse_and_counted_model_requests(self):
        for turn in ('old-1', 'old-2'):
            self.add(turn)
        self.assertEqual(self.run_batch()['processed'], 2)
        self.assertEqual(len(self.server.calls), 2)
        self.add('new')
        self.history.lookups.clear()
        delta = self.run_batch()
        self.assertEqual((delta['inspected'], delta['processed'], delta['calls'], delta['cursor']), (1, 1, 1, 3))
        self.assertEqual(self.history.lookups, [('codex', 'alpha', 'new')] * 4)
        self.assertEqual(len(self.server.calls), 3)
        self.history.lookups.clear()
        full = self.run_batch(mode='full')
        self.assertEqual((full['inspected'], full['processed'], full['reused'], full['calls']), (3, 0, 3, 0))
        self.assertEqual([row[2] for row in self.history.lookups], ['old-1', 'old-2', 'new'] * 2)
        self.assertEqual(len(self.server.calls), 3)
        self.history.original('old-1', version='2')
        self.history.offer('old-1')
        changed = self.run_batch()
        self.assertEqual((changed['inspected'], changed['calls'], changed['cursor']), (1, 1, 4))
        self.assertEqual(len(self.server.calls), 4)
        self.assertEqual(self.history.scans, [('codex', 0), ('codex', 2), ('codex', 0), ('codex', 3)])

    def test_M059_partial_lookup_failure_retries_only_unfinished_judgments(self):
        self.add('first')
        self.add('second')
        lookup = self.history.lookup

        def unavailable(client, project, turn):
            if turn == 'second':
                raise OSError('private-host-detail')
            return lookup(client, project, turn)

        with patch.object(self.history, 'lookup', unavailable):
            partial = self.run_batch()
        self.assertEqual(partial['outcomes'], ['active', 'lookup_failed'])
        self.assertEqual(partial['cursor'], 0)
        self.assertNotIn('private-host-detail', json.dumps(partial))
        retry = self.run_batch()
        self.assertEqual(retry['outcomes'], ['reused', 'active'])
        self.assertEqual((retry['cursor'], retry['calls'], len(self.server.calls)), (2, 1, 2))

    def test_M060_reanalyze_exact_scope_and_preflight_both_budgets(self):
        for project in ('alpha', 'beta', 'gamma'):
            self.add('shared', project=project)
        self.history.offer('removed', key='format', value='brief', quote='Always use brief format.')
        self.history.original('removed', text='Always use brief format.')
        self.assertEqual(self.run_batch()['processed'], 4)
        self.assertEqual(len(self.server.calls), 4)
        with self.open() as store:
            store.withdraw('format')
            store.configure(rules='rules-2')
            old = store.trace('units')
        self.server.calls.clear()
        plan = self.run_batch(mode='reanalyze', dry_run=True)
        self.assertEqual((plan['inspected'], plan['estimated'], plan['estimated_tokens'], plan['calls']), (4, 3, 192, 0))
        self.assertCountEqual(plan['planned_sources'], [r['source'] for r in old])
        for limits in (dict(budget=2), dict(token_budget=191)):
            paused = self.run_batch(mode='reanalyze', **limits)
            self.assertEqual((paused['reason'], paused['paused'], paused['processed']), ('budget', True, 0))
        self.assertEqual(self.server.calls, [])
        with self.open(readonly=True) as store:
            self.assertEqual(store.trace('units'), old)
        done = self.run_batch(mode='reanalyze', budget=3, token_budget=192)
        self.assertEqual(done['planned_sources'], plan['planned_sources'])
        self.assertEqual(done['outcomes'], ['active', 'active', 'active', 'withdrawn'])
        self.assertEqual((done['calls'], done['processed'], done['tokens']), (3, 3, 33))
        self.assertEqual([(r['key'], r['rules'], r['max_total_tokens']) for _, r in self.server.calls],
                         [('units', 'rules-2', 64)] * 3)
        with self.open(readonly=True) as store:
            self.assertEqual(store.trace('format'), [])
            self.assertEqual(store.preferences(), {'units': 'metric'})
            self.assertEqual([(r['source'], r['rules']) for r in store.trace('units')],
                             [(r['source'], 'rules-2') for r in old])

    def test_M060_missing_or_excess_usage_halts_requests_without_losing_progress(self):
        self.add('a')
        self.add('b')
        for usage, reason in ((None, 'unverified_usage'), (65, 'over_budget')):
            self.server.calls.clear()
            self.server.usage = usage
            result = self.run_batch(token_budget=128)
            self.assertEqual((result['reason'], result['calls'], result['cursor']), (reason, 1, 0))
            self.assertEqual(len(self.server.calls), 1)
            self.assertTrue(result['paused'])
            with self.open(readonly=True) as store:
                self.assertEqual(store.trace('units'), [])
        self.server.usage = 11
        self.assertEqual(self.run_batch(token_budget=128)['processed'], 2)

    def test_M073_paused_client_does_not_consume_work_while_peer_is_in_flight(self):
        with self.open() as store:
            store.configure(learning=False)
        self.add('same', 'dsh')
        self.server.release.clear()
        with ThreadPoolExecutor(max_workers=2) as executor:
            active = executor.submit(self.run_batch, 'dsh')
            try:
                self.assertTrue(self.server.arrived.wait(5))
                self.add('same', 'codex')
                paused = executor.submit(self.run_batch, 'codex').result(timeout=5)
                self.assertFalse(active.done())
                self.assertEqual((paused['reason'], paused['calls'], paused['cursor']), ('learning_paused', 0, 0))
                self.assertEqual(self.history.scans, [('dsh', 0)])
                self.assertEqual(self.history.lookups, [('dsh', 'alpha', 'same')] * 2)
            finally:
                self.server.release.set()
            self.assertEqual(active.result(timeout=5)['outcomes'], ['active'])
        self.assertNotIn('metric', query(self.home, 'codex'))
        self.assertIn('metric', query(self.home, 'dsh'))
        with self.open() as store:
            self.assertEqual(store.trace('units'), [])
            store.configure(learning=True)
        self.assertEqual(self.run_batch()['outcomes'], ['active'])
        self.assertEqual(self.run_batch()['inspected'], 0)
        self.assertEqual([r['model'] for _, r in self.server.calls], ['dsh-model', 'codex-model'])

    def test_M073_inflight_pause_discards_response_and_keeps_pending_work(self):
        self.add('in-flight')
        self.add('waiting')
        self.server.release.clear()
        with ThreadPoolExecutor(max_workers=1) as executor:
            running = executor.submit(self.run_batch)
            try:
                self.assertTrue(self.server.arrived.wait(5))
                with self.open() as store:
                    store.configure(learning=False)
            finally:
                self.server.release.set()
            stopped = running.result(timeout=5)
        self.assertEqual((stopped['reason'], stopped['cursor'], stopped['processed']), ('route_changed', 0, 0))
        self.assertEqual(len(self.server.calls), 1)
        with self.open() as store:
            self.assertEqual(store.trace('units'), [])
            store.configure(learning=True)
        resumed = self.run_batch()
        self.assertEqual((resumed['cursor'], resumed['processed'], len(self.server.calls)), (2, 2, 3))

    def test_M074_identical_manual_values_withdrawn_on_one_client_only(self):
        for client in ('codex', 'dsh'):
            with self.open(client) as store:
                store.manual('units', 'metric')
            self.assertIn('metric', query(self.home, client))
        with self.open() as store:
            store.withdraw('units')
        self.add('old', 'codex')
        for mode in ('incremental', 'full', 'reanalyze'):
            self.assertEqual(self.run_batch(mode=mode)['outcomes'], ['withdrawn'])
            self.assertNotIn('metric', query(self.home, 'codex'))
            self.assertIn('metric', query(self.home, 'dsh'))
        with self.open('dsh', readonly=True) as other:
            self.assertEqual(other.preferences(), {'units': 'metric'})
            self.assertEqual(other.tombstones()['withdrawn'], [])
            self.assertEqual(other.trace('units'), [])
        self.assertEqual(self.server.calls, [])

    def test_M079_preference_and_project_request_routes_observed_on_loopback(self):
        for client in ('codex', 'dsh'):
            self.add('shared', client)
            self.history.original('release', client=client, text='Build = revision-7')
        for round_no in range(2):
            if round_no:
                with self.open('dsh') as store:
                    store.configure(model='dsh-next')
                self.assertEqual(len(self.server.calls), 4)
            for client in ('codex', 'dsh'):
                with self.open(client) as store:
                    batch = worker(store, self.history, self.server.server_port)
                    self.assertEqual(batch.run(mode='reanalyze')['outcomes'], ['active'])
                    self.assertEqual(batch.extract_project('alpha', 'release'), 'revision-7')
        self.assertEqual([(path, req['model']) for path, req in self.server.calls], [
            ('/preference', 'codex-model'), ('/project', 'project-model'),
            ('/preference', 'dsh-model'), ('/project', 'project-model'),
            ('/preference', 'codex-model'), ('/project', 'project-model'),
            ('/preference', 'dsh-next'), ('/project', 'project-model')])
        for path, req in self.server.calls:
            if path == '/project':
                self.assertEqual(set(req), {'model', 'max_total_tokens', 'original'})
                self.assertEqual(req['original'], 'Build = revision-7')
            else:
                self.assertEqual(set(req), {'model', 'rules', 'max_total_tokens', 'original', 'key', 'value', 'context'})

    def test_candidate_quotes_cannot_authorize_model_requests(self):
        self.history.offer('mismatch')
        self.history.original('mismatch', text='Always use imperial units.')
        self.history.offer('missing')
        self.history.original('missing', client='dsh')
        self.assertEqual(self.run_batch()['outcomes'], ['unverified', 'unverified'])
        self.history.original('excluded', text='Build = revision-7')
        self.history.original('private', text='password=synthetic')
        with self.open() as store:
            store.block(turn_key('alpha', 'excluded'))
            batch = worker(store, self.history, self.server.server_port)
            self.assertIsNone(batch.extract_project('alpha', 'excluded'))
            self.assertIsNone(batch.extract_project('alpha', 'private'))
            self.assertEqual(store.preferences(), {})
        self.assertEqual(self.server.calls, [])


if __name__ == '__main__':
    unittest.main()
