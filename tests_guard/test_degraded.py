"""Exercise the actual new-process Python bridge without a running host or model."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from memory_guard import Ledger, Scope
from memory_guard.__main__ import dispatch
from memory_guard.reader import stream
from memory_guard.tasks import TaskStore


class CheckpointTimeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.env = {k: v for k, v in os.environ.items() if k.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        self.env.update(MEMORY_GUARD_HOME=str(self.home), PYTHONNOUSERSITE='1')

    def init(self, client='codex', project='sample'):
        self.scope = dict(client=client, project=project)
        self.db = Ledger(self.home, Scope(**self.scope), create=True)
        self.policy = self.db.directory.parent / 'privacy.sqlite3'
        self.tasks = self.db.directory / 'tasks.sqlite3'

    def save(self, task='UI-158', *, base=0, stamp=1700000000, **changes):
        if not changes:
            changes = dict(goal='SECRET GOAL', progress='SECRET STATUS', next_step='SECRET STEP',
                           evidence=['SECRET PROOF'], allowed_actions=['SECRET RELEASE'])
        event = task + '-' + str(base)
        with patch('memory_guard.tasks.time.time', return_value=stamp):
            result = dispatch('checkpoint', self.home, dict(self.scope, changes=changes, task_id=task,
                              event_id=event, expected_revision=base, sources=['parent-' + event]))
        self.assertEqual(result['status'], 'saved')
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat(timespec='seconds')

    def bridge(self, query='继续', **kwargs):
        data = dict(self.scope, query=query, **kwargs)
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'memory_guard', 'bridge'],
                                cwd=Path(__file__).resolve().parent.parent, env=self.env,
                                input=json.dumps(data).encode(), capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_M017_checked_context_reopens_before_returning_either_result(self):
        from memory_guard.delivery import respond
        self.init()
        self.save()
        pair = self.bridge(operation='checked_context')
        self.assertEqual(pair['snapshot'], self.bridge())
        self.assertEqual(pair['check'], dict(context='', revision=pair['snapshot']['revision']))
        opened = []

        def amend(ledger, *args, **kwargs):
            opened.append(ledger)
            answer = respond(ledger, *args, **kwargs)
            self.save(base=1, progress='updated')
            return answer

        def verify(ledger, **kwargs):
            from memory_guard.reader import read
            opened.append(ledger)
            return read(ledger, **kwargs)

        request = dict(self.scope, query='继续', operation='checked_context')
        with patch('memory_guard.delivery.respond', amend), patch('memory_guard.__main__.read', verify):
            with self.assertRaisesRegex(RuntimeError, 'revision changed'):
                dispatch('bridge', self.home, request)
        self.assertEqual(len(opened), 2)
        self.assertIsNot(opened[0], opened[1])
        self.assertIn('updated', self.bridge(operation='checked_context')['snapshot']['context'])

    def test_M038_M077_reopen_missing_file_time_only_no_writes_or_dispatch(self):
        for client in ('codex', 'dsh'):
            with self.subTest(client=client):
                self.init(client)
                self.assertNotIn('降级', self.bridge()['context'])
                self.assertFalse(self.tasks.exists())
                stamp = self.save(stamp=1700000000 if client == 'codex' else 1710000000)
                self.assertIn('SECRET STATUS', self.bridge()['context'])
                offline = self.tasks.rename(self.tasks.with_suffix('.offline'))
                before = {p: p.read_bytes() for p in (self.db.path, self.policy, offline)}
                self.assertNotIn(b'SECRET', before[self.db.path])
                self.assertNotIn(b'UI-158', before[self.db.path])
                for query in ('继续', '继续任务 UI-158，进度如何？'):
                    result = self.bridge(query)
                    for field in ('context', 'answer'):
                        text = result[field]
                        for expected in ('降级', '只读', '不会自动执行', '待核验', stamp):
                            self.assertIn(expected, text)
                        self.assertNotRegex(text, 'SECRET|UI-158|parent-')
                    self.assertIn('"允许执行":false', result['context'])
                    self.assertEqual(result['injected'], [])
                self.assertNotIn(stamp, self.bridge('继续 UI-180，当前进度如何？')['context'])
                callback = Mock()
                call = TaskStore(self.tasks, **self.scope).execute_once('UI-158', 'SECRET RELEASE',
                        operation_id='check', version=1, run=callback)
                self.assertFalse(call['executed'])
                callback.assert_not_called()
                self.assertEqual({p: p.read_bytes() for p in before}, before)
                self.assertFalse(self.tasks.exists())
                offline.rename(self.tasks)
                resumed = self.bridge()
                self.assertNotIn('降级', resumed['answer'])
                self.assertIn('"允许执行":false', resumed['context'])
                self.assertIn('SECRET STATUS', resumed['context'])
                self.assertIsNone(TaskStore(self.tasks, **self.scope).receipt('check'))

    def test_M020_M038_a_revoked_ancestor_hides_even_the_write_time(self):
        self.init()
        self.save()
        stamp = self.save(base=1, stamp=1700100000, progress='PROGRESS')
        self.tasks.rename(self.tasks.with_suffix('.offline'))
        snapshot = self.bridge()
        self.assertIn(stamp, snapshot['context'])
        dispatch('ingest', self.home, dict(self.scope, turn_id='parent-UI-158-0', record=False))
        self.assertNotIn(stamp, self.bridge()['context'])
        self.assertNotIn(stamp, next(stream(self.db, snapshot, [snapshot['context']])))

    def test_M038_M064_missing_authority_multiple_tasks_and_scope(self):
        self.init()
        public = self.save()
        other = self.save('API-19', stamp=1710000000, goal='SECRET', branch='work')
        self.tasks.rename(self.tasks.with_suffix('.offline'))
        self.assertIn(public, self.bridge()['answer'])
        for query, branch in [('继续', 'work'), ('继续 API-19 任务', ''), ('继续 UI-15 任务', '')]:
            answer = self.bridge(query, branch=branch)['context']
            for value in (public, other):
                self.assertNotIn(value, answer)
        self.assertIn(other, self.bridge('继续 API-19 任务', branch='work')['answer'])
        self.policy.rename(self.policy.with_suffix('.offline'))
        self.assertNotIn(public, self.bridge()['answer'])
        self.assertFalse(self.policy.exists())

    def test_M038_stale_or_corrupted_receipt_never_reports_an_unverified_time(self):
        self.init()
        stamp = self.save()
        with closing(sqlite3.connect(self.tasks)) as conn, conn:
            conn.execute("UPDATE task_events SET snapshot='{}'")
        self.assertIn(stamp, self.bridge()['answer'])
        with closing(sqlite3.connect(self.db.path)) as conn, conn:
            conn.execute('UPDATE checkpoint_times SET verified=1800')
        result = self.bridge()
        self.assertIn('降级', result['answer'])
        self.assertNotRegex(result['context'], '1970|2023|SECRET')

    def test_M038_M032_completed_tasks_are_not_candidates(self):
        self.init()
        stamp = self.save()
        self.save(base=1, status='completed')
        self.assert_opaque_sources(2)
        self.tasks.rename(self.tasks.with_suffix('.offline'))
        result = self.bridge()
        self.assertNotIn(stamp, result['context'])
        self.assertNotIn('降级', result['answer'])

    def test_M038_preserve_nondefault_journal_without_reusing_an_older_check(self):
        self.init()
        stamp = self.save()
        with closing(sqlite3.connect(self.tasks)) as conn:
            self.assertEqual(conn.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        self.save(base=1, progress='new progress')
        self.assert_opaque_sources(2)
        with closing(sqlite3.connect(self.tasks)) as conn:
            self.assertEqual(conn.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        self.assertIn('new progress', self.bridge()['context'])
        self.tasks.rename(self.tasks.with_suffix('.offline'))
        self.assertNotIn(stamp, self.bridge()['context'])

    def assert_opaque_sources(self, count):
        with self.db.connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM checkpoint_times').fetchone())
            rows = db.execute('SELECT * FROM checkpoint_sources').fetchall()
        self.assertEqual(len(rows), count)
        for row in rows:
            self.assertEqual(len(row), 3)
            for value in row:
                self.assertRegex(value, r'^[a-f0-9]{64}$')
        data = self.db.path.read_bytes()
        for marker in (b'SECRET', b'UI-158', b'parent-', b'new progress'):
            self.assertNotIn(marker, data)

    def test_M038_M093_lock_or_failed_receipt_cannot_disclose_partial_progress(self):
        self.init()
        stamp = self.save()
        with patch('memory_guard.checkpoint_time.save', side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.save(base=1, progress='uncommitted', stamp=1710000000)
        self.assertNotIn('uncommitted', self.bridge()['context'])
        with closing(sqlite3.connect(self.tasks)) as conn:
            conn.execute('BEGIN EXCLUSIVE')
            result = self.bridge()
            self.assertIn(stamp, result['answer'])
            self.assertNotIn('SECRET', result['context'])
        self.assertIn('SECRET STATUS', self.bridge()['context'])
