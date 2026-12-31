"""Exercise the task API independently of the bridge's own exclusion checks."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from memory_guard import Scope
from memory_guard.__main__ import dispatch
from memory_guard.privacy import PrivacyStore
from memory_guard.tasks import TaskStore
from memory_guard.turns import turn_key


class TaskExclusions(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.scope = dict(client='codex', project='synthetic')
        self.path = Scope(**self.scope).directory(self.home) / 'tasks.sqlite3'
        self.privacy = self.path.parent.parent / 'privacy.sqlite3'
        dispatch('init', self.home, self.scope)

    def store(self):
        return TaskStore(self.path, **self.scope)

    def create(self, **fields):
        changes = dict(goal='WITHDRAWN-GOAL', allowed_actions=['publish'], **fields)
        request = dict(self.scope, task_id='t', turn_id='derived', sources=['parent'],
                       event_id='create', expected_revision=0, changes=changes)
        self.assertEqual(dispatch('checkpoint', self.home, request)['status'], 'saved')

    def block(self):
        result = dispatch('ingest', self.home, dict(self.scope, turn_id='parent', record=False))
        self.assertEqual(result, {'status': 'excluded'})

    def approve(self):
        store = self.store()
        plan = store.propose('t', 'publish', session='s', turn='q', expected_revision=1)
        answer = store.confirm('t', 'publish', session='s', turn='q', version=plan['version'],
                               reply='确认', source='user', origin='live_user')
        self.assertEqual(answer['status'], 'approved')
        return plan['version']

    def test_M020_parent_exclusion_closes_task_reads_writes_and_prior_grants(self):
        self.create()
        version = self.approve()
        store = self.store()
        self.assertEqual(store.resume()['task']['goal'], 'WITHDRAWN-GOAL')
        dispatch('checkpoint', self.home, dict(self.scope, task_id='other', event_id='safe',
                 expected_revision=0, changes=dict(goal='public')))
        self.assertEqual(store.resume()['status'], 'choose')
        self.block()
        self.assertEqual(store.resume()['task']['goal'], 'public')
        self.assertIsNone(store.resume(task_id='t')['task'])
        self.assertEqual(self.store().history('t'), [])
        self.assertEqual(store.claim('t', 's')['status'], 'blocked')
        self.assertEqual(store.authorization('t', 'publish')['status'], 'blocked')
        self.assertNotIn('version', store.propose('t', 'publish', session='s', turn='q2', expected_revision=1))
        callback = Mock(return_value='unexpected')
        result = store.execute_once('t', 'publish', version=version, operation_id='op', run=callback)
        self.assertEqual(result, dict(status='blocked', executed=False))
        callback.assert_not_called()
        update = dict(self.scope, task_id='t', event_id='update', expected_revision=1, changes=dict(progress='x'))
        self.assertEqual(dispatch('checkpoint', self.home, update), {'status': 'excluded'})
        self.assertEqual(store.checkpoint('t', {'goal': 'replacement'}, event_id='new', expected_revision=0),
                         {'status': 'excluded'})
        self.assertNotIn('WITHDRAWN-GOAL', dispatch('bridge', self.home, dict(self.scope, query='继续'))['context'])

    def test_M020_cannot_store_a_reference_blocked_after_intake(self):
        self.create()
        with PrivacyStore(self.privacy, 'codex') as policy:
            ref = policy.turn_ref(turn_key('synthetic', 'derived'))
        self.block()
        result = self.store().checkpoint('new', dict(goal='blocked'), event_id='new',
                                         expected_revision=0, turn_ref=ref)
        self.assertEqual(result, {'status': 'excluded'})
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM task_events').fetchone()[0], 1)

    def test_M020_M038_degraded_cache_rechecks_privacy_even_if_the_task_file_is_gone(self):
        self.create()
        store = self.store()
        self.assertIsNotNone(store.resume()['task'])
        self.path.rename(self.path.with_suffix('.offline'))
        self.assertEqual(store.resume()['task']['goal'], 'WITHDRAWN-GOAL')
        self.block()
        result = store.resume()
        self.assertEqual(result['status'], 'degraded')
        self.assertIsNone(result['task'])
        self.assertNotIn('WITHDRAWN-GOAL', str(result))

    def test_M020_missing_or_foreign_authority_does_not_release_a_linked_task(self):
        self.create()
        version = self.approve()
        self.privacy.rename(self.privacy.with_suffix('.offline'))
        store, callback = self.store(), Mock()
        for foreign in (False, True):
            if foreign:
                with PrivacyStore(self.privacy, 'dsh'):
                    pass
            self.assertIsNone(store.resume()['task'])
            self.assertEqual(store.authorization('t', 'publish')['status'], 'blocked')
            result = store.execute_once('t', 'publish', version=version, operation_id='op', run=callback)
            self.assertEqual(result, dict(status='blocked', executed=False))
            self.assertEqual(self.privacy.exists(), foreign)
        callback.assert_not_called()

    def test_M020_exclusion_during_a_slow_probe_discards_the_snapshot(self):
        self.create(run=dict(id='r', build='b', attempt=1, status='started'))

        def probe(run):
            self.block()
            return dict(run, status='running')

        result = self.store().resume(probe=probe)
        self.assertIsNone(result['task'])
        self.assertNotIn('WITHDRAWN-GOAL', str(result))

    def test_M020_M012_exclusion_between_reservation_and_dispatch_stops_the_callback(self):
        self.create()
        version = self.approve()
        store, callback = self.store(), Mock()
        original = store._db

        @contextmanager
        def interleave(**kwargs):
            with original(**kwargs) as db:
                yield db
            if self.store().receipt('op'):
                self.block()

        with patch.object(store, '_db', interleave):
            result = store.execute_once('t', 'publish', version=version, operation_id='op', run=callback)
        self.assertEqual(result, dict(status='blocked', executed=False))
        callback.assert_not_called()
        self.assertIsNone(self.store().receipt('op'))
        self.assertFalse(self.store().reconcile('op', 'late'))

    def test_M020_exclusion_writes_are_serialized_with_dispatch_even_in_wal_mode(self):
        self.create()
        version = self.approve()
        with closing(sqlite3.connect(self.privacy)) as policy:
            self.assertEqual(policy.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')

        def publish(operation):
            with closing(sqlite3.connect(self.privacy, timeout=0)) as other:
                with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                    other.execute('BEGIN IMMEDIATE')
            return 'PRIVATE-RECEIPT'

        result = self.store().execute_once('t', 'publish', version=version, operation_id='op', run=publish)
        self.assertTrue(result['executed'])
        self.block()
        self.assertIsNone(self.store().receipt('op'))
        retry = self.store().execute_once('t', 'publish', version=version, operation_id='op', run=publish)
        self.assertEqual(retry, dict(status='blocked', executed=False))
