"""One offline task, two independent sessions, and a counting fake receiver."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from memory_guard.tasks import TaskStore


def run_drill():
    """Return a deterministic receipt without session IDs, paths, or timestamps."""
    check = unittest.TestCase()
    task, action = target = ('sample', 'preview')
    applied = []

    def apply_then_disconnect(operation):
        # Every invocation counts, including duplicates. Only the reply is lost.
        applied.append((operation, f'ack-{len(applied) + 1}'))
        raise TimeoutError('reply lost after commit')

    with TemporaryDirectory() as home, ThreadPoolExecutor(max_workers=2) as pool:
        def reopen():
            return TaskStore(Path(home) / 'tasks.sqlite3', 'codex', 'synthetic')

        sessions = {'a': reopen(), 'b': reopen()}
        host = reopen()
        for base in range(7):
            host.checkpoint(task, dict(progress=base, allowed_actions=[action]),
                            expected_revision=base, event_id=f'seed-{base}')
        start = Barrier(2, timeout=10)

        def update(session):
            store = sessions[session]
            snapshot = store.resume(task_id=task, session=session)
            check.assertFalse(snapshot['execute'])
            revision = snapshot['task']['revision']
            check.assertEqual(revision, 7)
            start.wait()
            return store.checkpoint(task, dict(progress=session), session=session,
                                    expected_revision=revision, event_id='update-' + session)

        writes = list(pool.map(update, sessions))
        outcomes = sorted(row['status'] for row in writes)
        check.assertEqual(outcomes, ['conflict', 'saved'])
        history = host.history(task)[-2:]
        check.assertEqual([(row['base'], row['revision']) for row in history], [(7, 8), (7, None)])
        check.assertEqual(history[1]['conflicts'], ['progress'])
        check.assertCountEqual([row['patch']['progress'] for row in history], sessions)
        current = host.resume(task_id=task)['task']
        check.assertEqual(current['progress'], history[0]['patch']['progress'])
        revision = current['revision']
        check.assertEqual(revision, 8)

        def plan(session, turn):
            result = sessions[session].propose(*target, session=session, turn=turn, expected_revision=revision)
            check.assertEqual(result['status'], 'pending')
            return dict(session=session, turn=turn, version=result['version'], reply='确认')

        def dispatch(session, version, operation):
            return sessions[session].execute_once(*target, version=version, session=session,
                                                  operation_id=operation, run=apply_then_disconnect)

        initial = plan('a', 'first')
        grant = host.confirm(*target, **initial, source='approval-1', origin='live_user')
        check.assertEqual(grant['status'], 'approved')
        prepared = {session: store.authorization(*target) for session, store in sessions.items()}
        for entry in prepared.values():
            check.assertEqual(entry, dict(grant, source='approval-1'))

        # A has committed its reservation, while B has only read the grant.
        # Release both only once revocation has committed through a third connection.
        def withdraw():
            check.assertEqual(host.receipt('old-a')['status'], 'unknown')
            check.assertEqual(applied, [])
            check.assertEqual(host.revoke(*target, source='withdraw'), dict(status='revoked', count=1))
            check.assertEqual(host.authorization(*target), dict(status='blocked'))

        gate = Barrier(2, action=withdraw, timeout=10)
        original = sessions['a']._db
        waiting_for_reservation = True

        @contextmanager
        def pause_after_reservation(**options):
            nonlocal waiting_for_reservation
            with original(**options) as db:
                yield db
            if waiting_for_reservation:
                waiting_for_reservation = False
                gate.wait()

        def attempt(session):
            if session == 'b':
                gate.wait()
            return dispatch(session, prepared[session]['version'], 'old-' + session)

        with patch.object(sessions['a'], '_db', pause_after_reservation):
            denied = list(pool.map(attempt, sessions))
        check.assertEqual(denied, [dict(status='blocked', executed=False)] * 2)
        check.assertEqual(host.receipt('old-a')['status'], 'blocked')
        check.assertIsNone(host.receipt('old-b'))
        after_revoke = len(applied)
        check.assertEqual(after_revoke, 0)

        fresh = plan('b', 'second')
        version = fresh['version']
        check.assertGreater(version, grant['version'])
        archive = host.confirm(*target, **fresh, source='archive-reply', origin='archive')
        check.assertEqual(archive, dict(status='blocked'))
        check.assertEqual(host.authorization(*target), dict(status='blocked'))
        check.assertEqual(dispatch('b', version, 'new'), dict(status='blocked', executed=False))
        check.assertIsNone(host.receipt('new'))
        check.assertEqual(applied, [])
        approved = host.confirm(*target, **fresh, source='approval-2', origin='live_user')
        check.assertEqual(approved, dict(status='approved', version=version, revision=revision))
        check.assertEqual(dispatch('a', grant['version'], 'stale'), dict(status='blocked', executed=False))
        check.assertIsNone(host.receipt('stale'))

        first = dispatch('b', version, 'new')
        check.assertEqual(first, dict(status='unknown', executed=None))
        check.assertEqual(applied, [('new', 'ack-1')])
        sessions['a'] = reopen()
        binding = dict(task=task, action=action, operation='new', version=version)
        check.assertEqual(sessions['a'].receipt('new'), dict(binding, status='unknown', evidence=None))
        retry = dispatch('a', version, 'new')
        check.assertEqual(retry, dict(status='unknown', executed=False, evidence=None))
        check.assertEqual(dispatch('a', version, 'different'), dict(status='blocked', executed=False))
        check.assertIsNone(host.receipt('different'))
        proposal = host.propose(*target, session='a', turn='retry', expected_revision=revision)
        check.assertEqual(proposal, dict(status='verify'))

        # Query the receiver by the original operation ID before attesting success.
        matches = [ack for operation, ack in applied if operation == 'new']
        check.assertEqual(len(matches), 1, 'expected one receiver commit for the original operation')
        proof = matches[0]
        reconciled = host.reconcile('new', proof)
        check.assertTrue(reconciled)
        check.assertFalse(host.reconcile('new', 'replacement'))
        replay = dispatch('a', version, 'new')
        check.assertEqual(replay, dict(status='succeeded', executed=False, evidence=proof))
        check.assertEqual(reopen().receipt('new'), dict(binding, status='succeeded', evidence=proof))
        check.assertEqual(host.authorization(*target)['status'], 'used')
        check.assertEqual(applied, [('new', 'ack-1')])
        return dict(synthetic=True, sessions=len(sessions), writes=outcomes, revision=revision,
                    prepared_version=grant['version'], revoked_attempts=[row['status'] for row in denied],
                    effects_after_revoke=after_revoke, archive_confirmation=archive['status'],
                    fresh_version=version, first=first, retry=retry, reconciled=reconciled,
                    replay=replay, effects_after_retry=len(applied))


class DualSessionTests(unittest.TestCase):
    def test_M012_M030_M037_revoke_both_then_reconcile_one_lost_reply(self):
        receipt = run_drill()
        self.assertEqual((receipt['effects_after_revoke'], receipt['effects_after_retry']), (0, 1))
