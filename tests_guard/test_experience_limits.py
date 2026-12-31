"""Offline checks for partial, stale and placeholder-valued cache evidence."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from memory_guard.delivery import deliver
from memory_guard.ledger import encode
from memory_guard.tasks import TaskStore
from tests_guard.test_experience_chain import ACTION, CHECK, DIRECTION, ISSUE, PROOF


class ExperienceLimits(unittest.TestCase):
    def fixture(self, environment=None):
        root = TemporaryDirectory(prefix='experience-limits-')
        self.addCleanup(root.cleanup)
        store = TaskStore(Path(root.name) / 'fixture' / 'tasks.sqlite3', 'codex', 'fixture')
        checkpoint = dict(goal=ISSUE, allowed_actions=[ACTION])
        if environment is not None:
            checkpoint.update(environment=environment, test=dict(environment, status='passed',
                                                                 evidence=PROOF, origin='test'))
        store.checkpoint('cache', checkpoint, expected_revision=0, event_id='start')
        question = dict(session='fixture', turn='question')
        version = store.propose('cache', ACTION, expected_revision=1, **question)['version']
        grant = store.confirm('cache', ACTION, version=version, reply='确认', origin='live_user',
                              source='approval', **question)
        self.assertEqual(grant['status'], 'approved')
        return store, version

    def remember(self, store, **changes):
        fix = dict(component='编辑器', version='1.0', direction=DIRECTION, attempt=ACTION,
                   result='success', verification=CHECK, evidence=PROOF, origin='test')
        store.record_experience(ISSUE, **(fix | changes))

    def diagnostics(self, store, environment=None, version='1.0'):
        row, = store.experiences(ISSUE, component='编辑器', version=version, environment=environment)
        self.assertFalse(row['applicable'])
        self.assertFalse(row['execute'])
        self.assertTrue(row['requires_authorization'])
        self.assertFalse({'attempt', 'verification'} & row.keys())
        context = encode({'经验': [row]})
        answer = deliver(context, ISSUE + '，应该怎么排查？', '已经自动清理缓存。')
        self.assertEqual(answer.method, 'task')
        for text in (ACTION, CHECK):
            self.assertNotIn(text, ''.join((context + answer.text).split()).casefold())
        return row

    def test_matching_unknown_build_does_not_verify_or_dispatch(self):
        for marker in ('unknown', ' UNKNOWN ', '?', '未知', '待核验', '待核实', '', None):
            with self.subTest(marker=marker):
                env = dict(build=marker, attempt=1)
                store, version = self.fixture(env)
                self.remember(store, environment=env)
                self.diagnostics(store, env)
                resumed = store.resume(task_id='cache', environment=env)
                self.assertEqual((resumed['status'], resumed['test']), ('verify', 'recheck'))
                self.assertEqual(resumed['unchecked_fields'], ['build'])
                host = Mock(return_value='unexpected')
                result = store.execute_once('cache', ACTION, version=version, operation_id='op',
                                            environment=env, run=host)
                self.assertEqual(result, dict(status='blocked', executed=False))
                self.assertIsNone(store.receipt('op'))
                host.assert_not_called()

    def test_same_version_needs_the_recorded_attempt_and_branch(self):
        known = dict(build='1.0', attempt=1, branch='work')
        store, version = self.fixture(known)
        self.remember(store, environment=known)
        host = Mock(return_value='receipt-1')
        for live in (None, dict(build='1.0'), dict(known, attempt=2), dict(known, branch='other')):
            with self.subTest(live=live):
                resumed = store.resume(task_id='cache', environment=live)
                self.assertEqual((resumed['status'], resumed['test']), ('verify', 'recheck'))
                self.assertEqual(self.diagnostics(store, live)['direction'], DIRECTION)
                result = store.execute_once('cache', ACTION, version=version, operation_id='op',
                                            environment=live, run=host)
                self.assertEqual(result, dict(status='blocked', executed=False))
                host.assert_not_called()
        result = store.execute_once('cache', ACTION, version=version, operation_id='op',
                                    environment=known, run=host)
        self.assertTrue(result['executed'])
        store.revoke('cache', ACTION, source='stop')
        replay = store.execute_once('cache', ACTION, version=version, operation_id='op',
                                    environment=dict(known, attempt=2), run=host)
        self.assertEqual(replay, dict(result, executed=False))
        host.assert_called_once_with('op')

    def test_placeholder_version_or_missing_proof_is_not_verified(self):
        for changes in (dict(version=' unknown '), dict(version='待核验'), dict(verification='  '),
                        dict(evidence='  '), dict(evidence='unknown')):
            with self.subTest(changes=changes):
                store, _ = self.fixture()
                self.remember(store, **changes)
                self.diagnostics(store, version=changes.get('version', '1.0'))

    def test_unverified_direction_cannot_repeat_the_fix_or_command(self):
        for direction in (ACTION, '尝试清 理 缓 存后再排查', '先运行 CHECK-INDEX 再重试'):
            with self.subTest(direction=direction):
                store, _ = self.fixture()
                self.remember(store, direction=direction)
                row = self.diagnostics(store, version='2.0')
                self.assertTrue(row['direction'])

    def test_ordinary_task_with_no_environment_still_uses_its_own_grant(self):
        store, version = self.fixture()
        host = Mock(return_value='receipt-1')
        self.assertEqual(store.resume(task_id='cache')['status'], 'ready')
        for supplied, expected in ((version + 1, 'blocked'), (version, 'succeeded')):
            result = store.execute_once('cache', ACTION, version=supplied, operation_id='op', run=host)
            self.assertEqual(result['status'], expected)
        host.assert_called_once_with('op')

    def test_placeholder_receipt_requires_reconciliation_without_redispatch(self):
        store, version = self.fixture()
        host = Mock(return_value='unknown')
        operation = dict(version=version, operation_id='op', run=host)
        self.assertEqual(store.execute_once('cache', ACTION, **operation), dict(status='unknown', executed=None))
        self.assertFalse(store.reconcile('op', '待核验'))
        retry = store.execute_once('cache', ACTION, **operation)
        self.assertEqual(retry, dict(status='unknown', executed=False, evidence=None))
        plan = store.propose('cache', ACTION, session='fixture', turn='retry', expected_revision=1)
        self.assertEqual(plan['status'], 'verify')
        self.assertTrue(store.reconcile('op', 'verified-1'))
        receipt = store.execute_once('cache', ACTION, **operation)
        self.assertEqual(receipt, dict(status='succeeded', executed=False, evidence='verified-1'))
        host.assert_called_once_with('op')
