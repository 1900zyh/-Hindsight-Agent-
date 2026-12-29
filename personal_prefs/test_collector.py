"""Codex formats and incremental recovery using synthetic JSONL and registry."""
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collector, learning, prefs, project


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sessions = self.home / 'sessions'
        self.sessions.mkdir()
        self.work = self.home / 'project'
        self.work.mkdir()
        self.registry = self.home / 'state.sqlite'
        self.enterContext(patch.dict('os.environ', CODEX_HOME=str(self.home)))
        self.enterContext(patch.object(project, '_state', return_value=self.registry))
        self.enterContext(patch.object(project, 'key', return_value='a' * 64))
        self.enterContext(patch.object(prefs, 'DB', self.home / 'prefs.sqlite3'))
        self.enterContext(patch.object(learning, '_seal', lambda s: s[::-1].encode('utf8')))
        self.enterContext(patch.object(learning, '_unseal', lambda b: bytes(b).decode('utf8')[::-1]))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('network disabled')))
        learning.configure(True)
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.executescript('''CREATE TABLE project_roots(path TEXT);
                CREATE TABLE threads(id TEXT,rollout_path TEXT,cwd TEXT,source TEXT,originator TEXT,
                thread_source TEXT,updated_at REAL,attached_thread_parent_id TEXT,agent_role TEXT,
                agent_nickname TEXT,agent_path TEXT,archived INTEGER);
                CREATE TABLE thread_spawn_edges(child_thread_id TEXT);''')
            db.execute('INSERT INTO project_roots VALUES (?)', (str(self.work),))
        self.path = self.sessions / 'synthetic.jsonl'
        self.add_thread('session', self.path)

    def add_thread(self, sid, path, **changes):
        values = dict(id=sid, rollout_path=str(path), cwd=str(self.work), source='vscode',
                      originator='Codex Desktop', thread_source='user', updated_at=1,
                      attached_thread_parent_id=None, agent_role=None, agent_nickname=None,
                      agent_path=None, archived=0)
        values.update(changes)
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute('INSERT INTO threads VALUES (' + ','.join('?' for _ in values) + ')', tuple(values.values()))

    def record(self, kind, payload):
        return json.dumps(dict(timestamp=datetime.now(timezone.utc).isoformat(), type=kind, payload=payload), ensure_ascii=False)

    def lines(self, *, text='今后交付附上运行说明。', complete=True, automatic=False, sid='session'):
        rows = [self.record('session_meta', {'id': sid}),
                self.record('event_msg', {'type': 'task_started', 'turn_id': 'turn', 'is_automation': automatic}),
                self.record('turn_context', {'turn_id': 'turn'}),
                self.record('response_item', {'type': 'message', 'role': 'developer',
                     'content': [{'type': 'input_text', 'text': '机器指令'}]}),
                self.record('response_item', {'type': 'message', 'role': 'user',
                     'content': [{'type': 'input_text', 'text': text}]}),
                self.record('response_item', {'type': 'message', 'role': 'assistant',
                     'content': [{'type': 'output_text', 'text': '助手的偏好猜测'}]})]
        if complete:
            rows.append(self.record('event_msg', {'type': 'task_complete', 'turn_id': 'turn'}))
        return rows

    def write(self, rows):
        self.path.write_text('\n'.join(rows) + '\n', encoding='utf8')

    def test_collects_only_direct_user_and_releases_completed_turn(self):
        self.write(self.lines())
        counts = collector.scan_once()
        self.assertEqual((counts['threads'], counts['messages'], counts['errors']), (1, 1, 0))
        self.assertEqual(learning.status()['counts'], {'ready': 1})
        with prefs._db() as db:
            body = learning._unseal(db.execute('SELECT payload FROM learning_jobs').fetchone()[0])
        self.assertIn('交付', body)
        self.assertNotIn('机器指令', body)
        self.assertNotIn('助手', body)

    def test_partial_final_line_and_cursor_restart(self):
        rows = self.lines()
        self.path.write_text('\n'.join(rows[:-1]) + '\n' + rows[-1][:-3], encoding='utf8')
        collector.scan_once()
        self.assertEqual(learning.status()['counts'], {'waiting': 1})
        with self.path.open('a', encoding='utf8') as stream:
            stream.write(rows[-1][-3:] + '\n')
        collector.scan_once()
        self.assertEqual(learning.status()['counts'], {'ready': 1})
        collector.scan_once()
        self.assertEqual(sum(learning.status()['counts'].values()), 1)

    def test_abort_cancels_without_learning(self):
        self.write(self.lines(complete=False) + [self.record('event_msg', {'type': 'turn_aborted', 'turn_id': 'turn'})])
        collector.scan_once()
        self.assertEqual(learning.status()['counts'], {'cancelled': 1})

    def test_automation_and_machine_envelopes_are_not_learned(self):
        for text, automatic in [('# AGENTS.md instructions\n今后附上步骤。', False),
                                ('今后附上步骤。', True), ('<subagent_notification>今后附上步骤。', False)]:
            with self.subTest(text=text):
                with prefs._db(True) as db:
                    db.execute('DELETE FROM learning_jobs')
                    db.execute('DELETE FROM learning_turns')
                    db.execute('DELETE FROM learning_cursors') if db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_cursors'").fetchone() else None
                self.write(self.lines(text=text, automatic=automatic))
                collector.scan_once()
                self.assertEqual(learning.status()['counts'], {})

    def test_subagents_other_clients_and_unregistered_projects_are_excluded(self):
        self.write(self.lines())
        for index, changes in enumerate([{'source': 'dsh'}, {'originator': 'other client'},
                {'attached_thread_parent_id': 'parent'}, {'agent_role': 'helper'},
                {'agent_path': '/child'}, {'thread_source': 'automation'}, {'cwd': str(self.home / 'outside')} ]):
            self.add_thread('excluded-' + str(index), self.path, **changes)
        self.add_thread('spawned', self.path)
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute('INSERT INTO thread_spawn_edges VALUES (?)', ('spawned',))
        result = collector.scan_once()
        self.assertEqual((result['threads'], result['errors']), (1, 0))
        self.assertEqual(sum(learning.status()['counts'].values()), 1)

    def test_verified_archived_history_is_included(self):
        self.write(self.lines())
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute('UPDATE threads SET archived=1')
        self.assertEqual(collector.scan_once()['threads'], 1)

    def test_windows_extended_cwd_matches_plain_project_root(self):
        if sys.platform != 'win32':
            self.skipTest('Windows extended-length paths')
        self.write(self.lines())
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute('UPDATE threads SET cwd=?,rollout_path=?',
                       ('\\\\?\\' + str(self.work), '\\\\?\\' + str(self.path)))
        result = collector.scan_once()
        self.assertEqual((result['threads'], result['messages'], result['errors']), (1, 1, 0))

    def test_session_mismatch_and_path_outside_codex_home_are_visible_errors(self):
        self.write(self.lines(sid='mismatch'))
        self.assertEqual(collector.scan_once()['errors'], 1)
        outside = self.home / 'outside.jsonl'
        outside.write_text('x', encoding='utf8')
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute('UPDATE threads SET rollout_path=?', (str(outside),))
        self.assertEqual(collector.scan_once()['errors'], 1)
        self.assertEqual(learning.status()['counts'], {})

    def test_rotation_replays_safely_without_duplicate_job(self):
        self.write(self.lines())
        collector.scan_once()
        self.write(self.lines())
        collector.scan_once()
        self.assertEqual(sum(learning.status()['counts'].values()), 1)

    def test_old_user_event_and_response_item_are_deduplicated(self):
        rows = self.lines(complete=False)
        rows.append(self.record('event_msg', {'type': 'user_message', 'turn_id': 'turn', 'message': '今后交付附上运行说明。'}))
        rows.append(self.record('event_msg', {'type': 'task_complete', 'turn_id': 'turn'}))
        self.write(rows)
        collector.scan_once()
        self.assertEqual(learning.status()['counts'], {'ready': 1})

    def test_unknown_registry_schema_does_not_silently_claim_success(self):
        with closing(sqlite3.connect(self.registry)) as db, db:
            db.execute('DROP TABLE thread_spawn_edges')
        result = collector.scan_once()
        self.assertEqual(result['errors'], 1)
        self.assertEqual(learning.status()['meta']['scan_errors'], '1')


if __name__ == '__main__':
    unittest.main()
