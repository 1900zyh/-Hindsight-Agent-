"""Offline tests for Codex activity and the read-only dashboard summary."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

if __package__:
    from . import activity, detect, prefs
else:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import activity, detect, prefs


AT = 1_700_000_000_000


def line(at=AT, event='prompt', reason='checked', ms=10, **extra):
    return json.dumps(dict(at=at, event=event, reason=reason, ms=ms, **extra)).encode() + b'\n'


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root / '本地 #1'
        self.db = self.folder / 'fixture.sqlite3'
        self.log = self.folder / 'activity.jsonl'
        self.enterContext(patch.object(prefs, 'DB', self.db))
        self.enterContext(patch.object(Path, 'home', return_value=self.root))
        network = self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))
        self.addCleanup(network.assert_not_called)
        self.clock = Mock()
        self.clock.time.return_value = AT / 1000
        self.clock.monotonic.return_value = 10.125
        self.enterContext(patch.object(activity, 'time', self.clock))

    def test_record_writes_fixed_fields_and_only_known_codes(self):
        for event, reason in [('private-fixture', 'loaded'), ('prompt', 'private-fixture'),
                              ('sync', ValueError('private-fixture')), ('load', None), ('stop', {})]:
            self.assertFalse(activity.record(event, reason, 10))
        self.assertFalse(self.log.exists())
        for i, (event, reason, result) in enumerate((('load', 'loaded', 'ok'), ('stop', 'candidate', 'ok'),
                                                    ('prompt', 'protected', 'skipped'), ('sync', 'pending', 'error'),
                                                    ('prompt', 'model_error', 'error'))):
            self.clock.time.return_value = AT / 1000 + i
            self.assertTrue(activity.record(event, reason, 10))
            expected = dict(at=AT + 1000 * i, event=event, result=result, reason=reason, ms=125)
            self.assertEqual(activity.recent(1), [expected])
            self.assertEqual(json.loads(self.log.read_bytes().splitlines()[-1]), expected)
        self.assertNotIn(b'private-fixture', self.log.read_bytes())
        self.assertFalse(self.db.exists())

    def test_recent_discards_invalid_and_extra_fields(self):
        self.folder.mkdir()
        self.log.write_bytes(line() + b'{"bad":\n[]\nnull\n\xff\n' + line(at=True) + line(at=0) +
                             line(at=10**16) + line(ms=True) + line(ms=-1) + line(ms=90_000_000) +
                             line(event='private-fixture') + line(reason='private-fixture') +
                             line(reason='no_match', extra='x' * 256) + line(at=AT + 2, reason='candidate'))
        self.log.write_bytes(self.log.read_bytes() + line(at=AT + 1, event='stop', reason='timeout', result='ok', prompt='private-fixture'))
        rows = activity.recent()
        self.assertEqual([row['at'] for row in rows], [AT + 2, AT + 1, AT])
        self.assertEqual(rows[1], dict(at=AT + 1, event='stop', reason='timeout', ms=10, result='error'))
        self.assertNotIn('private-fixture', str(rows))
        self.assertEqual(activity.recent(2), rows[:2])
        self.assertEqual(activity.recent(-1), [])
        self.assertEqual(activity.describe({'reason': 'private-fixture'}), '未知状态')
        self.assertIn('超时', activity.describe(rows[1]))

    def test_recent_limits_file_tail_and_result_size(self):
        self.folder.mkdir()
        self.log.write_bytes(line(at=AT + 9999) + b'x' * activity._LIMIT + b'\n' +
                             b''.join(line(at=AT + i) for i in range(150)))
        self.assertEqual([r['at'] for r in activity.recent(300)], list(range(AT + 149, AT + 49, -1)))
        self.assertEqual(len(activity.recent()), 20)

    def test_partial_last_line_does_not_consume_the_next_event(self):
        self.folder.mkdir()
        previous = line(at=AT - 1, reason='protected')
        for raw in (previous.rstrip(), previous + b'{"event":', b'{' * activity._LIMIT):
            with self.subTest(size=len(raw)):
                self.log.write_bytes(raw)
                self.assertTrue(activity.record('stop', 'candidate', 10))
                self.assertLessEqual(self.log.stat().st_size, activity._LIMIT)
                self.assertEqual(activity.recent(1)[0]['reason'], 'candidate')
                if len(raw) < activity._LIMIT:
                    self.assertEqual(activity.recent()[1]['reason'], 'protected')

    def test_rotation_keeps_recent_complete_rows(self):
        self.folder.mkdir()
        self.assertLessEqual(activity._LIMIT, 64 * 1024)
        data = b''.join(line(at=AT - i, reason='paused') for i in range(1000))
        self.log.write_bytes(data)
        self.assertGreater(len(data), activity._LIMIT)
        self.assertTrue(activity.record('stop', 'no_match', 10))
        after = self.log.read_bytes()
        self.assertLessEqual(len(after), activity._LIMIT)
        rows = [json.loads(row) for row in after.splitlines()]
        self.assertEqual(rows[-1]['reason'], 'no_match')
        self.assertEqual(rows[-2]['at'], AT - 999)
        self.assertGreater(len(rows), 2)
        self.assertNotIn(AT, [row['at'] for row in rows[:-1]])

    def test_shared_log_file_is_not_read_or_appended(self):
        self.folder.mkdir()
        other = self.root / 'other.log'
        data = line(reason='protected')
        other.write_bytes(data)
        try:
            self.log.hardlink_to(other)
        except OSError:
            self.skipTest('Test filesystem does not support hardlinks')
        self.assertEqual(activity.recent(), [])
        self.assertFalse(activity.record('prompt', 'checked', 10))
        self.assertEqual(other.read_bytes(), data)

    def test_empty_snapshot_does_not_initialize_a_database(self):
        self.assertEqual(activity.snapshot(), dict(version=1, updatedAt=AT, enabled=True, active=0,
                                                   candidate=0, pending=0, localOnly=0, progress=[], recent=[]))
        self.assertFalse(self.folder.exists())

    def test_snapshot_of_legacy_store_is_read_only(self):
        self.folder.mkdir()
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript('''CREATE TABLE settings(id INTEGER, enabled INTEGER);
                              INSERT INTO settings VALUES(1, 0);
                              CREATE TABLE items(status TEXT);
                              INSERT INTO items VALUES('active');
                              CREATE TABLE outbox(id TEXT);
                              PRAGMA user_version=1;''')
        before = self.db.read_bytes()
        state = activity.snapshot()
        self.assertEqual((state['active'], state['localOnly'], state['enabled']), (1, 0, False))
        self.assertEqual(self.db.read_bytes(), before)

    def test_progress_shows_only_ten_closest_to_confirmation(self):
        with prefs._db(True) as db:
            for index in range(12):
                entry = (str(index), f'topic-{index}', '通用', 'custom', 'private-fixture',
                         'candidate', 0, 75, 'test', '2026-01-01')
                db.execute('INSERT INTO items VALUES (?,?,?,?,?,?,?,?,?,?)', entry)
                for project in range(2 if index % 2 else 1):
                    db.execute('INSERT INTO evidence VALUES (?,?)', (str(index), str(project)))
        state = activity.snapshot()
        self.assertEqual(state['candidate'], 12)
        self.assertEqual(state['progress'], [2] * 6 + [1] * 4)
        self.assertNotIn('private-fixture', repr(state))


    def test_no_titles_paths_identifiers_or_messages_in_summary_or_log(self):
        local = prefs.save('截图保存到 ./example-local', '虚拟目录', local_only=True)
        remote = prefs.save('蓝色纸张示例', '虚拟图册')
        weak = '我喜欢简短回答'
        for turn, project in enumerate(('a', 'a', 'b')):
            self.assertTrue(prefs.stage('session-fixture', str(turn), project * 64, detect.scan(weak)))
            prefs.finish('session-fixture', str(turn))
        self.assertTrue(activity.record('stop', 'candidate', 10))
        self.assertEqual(activity.snapshot(), dict(version=1, updatedAt=AT, enabled=True, active=2,
                                                  candidate=1, pending=1, localOnly=1, progress=[2],
                                                  recent=[dict(at=AT, event='stop', result='ok', ms=125,
                                                               label='候选已更新')]))
        text = repr(activity.snapshot()) + self.log.read_text('utf-8')
        for private in (local, remote, weak, '虚拟目录', 'example-local', '蓝色纸张示例', '虚拟图册',
                        'session-fixture', str(self.root), 'a' * 64, detect.TEMPLATES['response_length', 'brief']):
            self.assertNotIn(private, text)
        prefs.set_enabled(False)
        self.assertFalse(activity.snapshot()['enabled'])

    def test_busy_log_lock_does_not_block_preference_writes(self):
        with patch.object(activity.syncer, '_try_lock', side_effect=OSError('private-fixture')):
            self.assertFalse(activity.record('prompt', 'checked', 10))
            prefs.save('模拟局部偏好', '测试', local_only=True)
        self.assertFalse(self.log.exists())
        self.assertEqual(activity.snapshot()['localOnly'], 1)

    def test_sync_failure_retry_and_recovery(self):
        prefs.save('示例样式', '测试')
        with patch.object(prefs.syncer, 'sync', side_effect=OSError('private-fixture')):
            with self.assertRaises(OSError):
                prefs.sync()
        failed = activity.snapshot()
        self.assertEqual((failed['pending'], failed['recent'][0]['result']), (1, 'error'))
        self.assertNotIn('private-fixture', repr(failed))
        self.assertNotIn(b'private-fixture', self.log.read_bytes())
        self.clock.time.return_value += 1
        with patch.object(prefs.syncer.bank, 'upsert', return_value=True) as mirror:
            self.assertEqual(prefs.sync(), 0)
        mirror.assert_called_once()
        retried = activity.snapshot()
        self.assertEqual((retried['pending'], retried['recent'][0]['label']), (0, '同步完成'))
        self.assertEqual(retried['recent'][1]['result'], 'error')


if __name__ == '__main__':
    unittest.main()
