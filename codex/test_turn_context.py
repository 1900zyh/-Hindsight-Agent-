"""Offline fixtures for matching resumed Codex turns and counting actions."""
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from turn_context import commentary_for, context_for


class TurnContextTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.home / 'thread_history_1.sqlite'
        self.db = sqlite3.connect(self.file)
        self.addCleanup(self.db.close)
        self.db.executescript('''
            CREATE TABLE thread_turns(thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER,
                                      status TEXT, first_user_item_id TEXT);
            CREATE TABLE thread_items(thread_id TEXT, turn_id TEXT, item_id TEXT,
                                      item_type TEXT, item_json TEXT, rollout_ordinal INTEGER);
        ''')

    def turn(self, turn, n, status='interrupted', user=False, session='local'):
        self.db.execute('INSERT INTO thread_turns VALUES (?,?,?,?,?)',
                        (session, turn, n, status, 'input-id' if user else None))

    def item(self, turn, key, kind='commandExecution', session='local', ordinal=0, **fields):
        self.db.execute('INSERT INTO thread_items VALUES (?,?,?,?,?,?)',
                        (session, turn, key, kind, json.dumps(fields), ordinal))

    def context(self, turn='last'):
        self.db.commit()
        return context_for(self.home, 'local', turn)

    def test_two_interruptions_order_and_scope(self):
        self.turn('older', 1, user=True)
        self.turn('request', 4, user=True)
        self.turn('resume', 10)
        self.turn('last', 30, 'inProgress')
        self.turn('unrelated', 19, 'completed', user=True, session='other')
        self.turn('future', 44, 'completed', user=True)
        for turn in ('request', 'resume', 'last'):
            self.item(turn, turn, exitCode=0)
        for turn in ('older', 'future'):
            self.item(turn, turn, exitCode=4)
        self.item('last', 'unrelated', session='other', exitCode=4)
        ids, actions = self.context()
        self.assertEqual(ids, ['resume', 'request'])
        self.assertEqual(actions, '命令执行 3 次（成功 3 次）')

    def test_never_cross_user_message_even_if_turn_flag_lags(self):
        self.turn('previous', 1, user=True)
        self.turn('last', 4, 'completed')
        self.item('last', 'fresh', 'userMessage', content='not selected')
        self.item('previous', 'cmd', exitCode=0)
        self.item('last', 'patch', 'fileChange', status='completed')
        self.assertEqual(self.context(), ([], '文件变更 1 次（完成 1 次）'))

    def test_prior_user_message_alone_identifies_the_origin(self):
        self.turn('older', 1, user=True)
        self.turn('request', 5)
        self.item('request', 'user', 'userMessage')
        self.turn('last', 7, 'completed')
        self.assertEqual(self.context(), (['request'], ''))

    def test_unindexed_user_item_is_a_boundary_only_in_the_active_span(self):
        self.turn('request', 10, user=True)
        self.turn('resume', 20)
        self.turn('last', 30, 'completed')
        self.item('request', 'first', 'userMessage', ordinal=11)
        self.item('request', 'progress', 'agentMessage', ordinal=12, phase='commentary', text='old')
        self.item('older', 'old', 'userMessage', ordinal=8)
        self.item('future', 'next', 'userMessage', ordinal=33)
        self.item('other', 'another', 'userMessage', session='other', ordinal=18)
        self.assertEqual(self.context(), (['resume', 'request'], ''))
        self.item('intervening', 'new', 'userMessage', ordinal=15)
        self.assertEqual(self.context(), ([], ''))
        self.assertEqual(commentary_for(self.home, 'local', 'last', ['resume', 'request']), [])
        self.turn('intervening', 14)
        self.assertEqual(self.context(), (['resume', 'intervening'], ''))

    def test_legacy_items_without_order_still_allow_verified_recovery(self):
        self.turn('older', 1, 'completed', user=True)
        self.turn('request', 5)
        self.turn('last', 9, 'completed')
        self.item('older', 'first', 'userMessage')
        self.item('request', 'second', 'userMessage')
        self.item('last', 'cmd', exitCode=0)
        self.item('unknown', 'orphan', 'userMessage', session='other')
        self.db.execute('ALTER TABLE thread_items DROP COLUMN rollout_ordinal')
        self.assertEqual(self.context(), (['request'], '命令执行 1 次（成功 1 次）'))
        self.assertEqual(commentary_for(self.home, 'local', 'last', ['request']), [])
        self.db.execute("UPDATE thread_items SET thread_id='local' WHERE item_id='orphan'")
        self.assertEqual(self.context(), ([], ''))

    def test_unordered_orphan_user_item_blocks_recovery_until_indexed(self):
        self.turn('request', 10, user=True)
        self.turn('last', 20, 'completed')
        self.item('unknown', 'orphan', 'userMessage', ordinal=None)
        self.assertEqual(self.context(), ([], ''))
        self.turn('unknown', 5, 'completed')
        self.assertEqual(self.context(), (['request'], ''))

    def test_unidentified_turn_blocks_recovery(self):
        self.turn('request', 1, user=True)
        self.turn(None, 3, 'completed', user=True)
        self.turn('last', 4, 'inProgress')
        self.assertEqual(self.context(), ([], ''))

    def test_missing_action_metadata_does_not_discard_a_verified_chain(self):
        self.turn('request', 1, user=True)
        self.turn('last', 4, 'completed')
        self.item('last', 'progress', 'agentMessage', ordinal=5, phase='commentary', text='checked')
        self.db.execute('ALTER TABLE thread_items DROP COLUMN item_id')
        self.assertEqual(self.context(), (['request'], ''))
        self.assertEqual(commentary_for(self.home, 'local', 'last', ['request']), ['checked'])

    def test_completed_or_ambiguous_predecessor_stops_recovery(self):
        self.turn('origin', 3, user=True)
        self.turn('next', 10)
        self.turn('last', 11, 'inProgress')
        for state in ('failed', 'completed', 'inProgress', None):
            self.db.execute("UPDATE thread_turns SET status=? WHERE turn_id='next'", (state,))
            self.assertEqual(self.context(), ([], ''))
        self.db.execute("UPDATE thread_turns SET status='interrupted' WHERE turn_id='next'")
        self.turn('tie', 3, user=True)
        self.assertEqual(self.context(), ([], ''))

    def test_chain_length_limit_never_returns_partial_chain(self):
        for n in range(9):
            self.turn(str(n), n, user=n == 0)
        self.turn('last', 9, 'inProgress')
        self.assertEqual(self.context(), ([], ''))
        self.db.execute("DELETE FROM thread_turns WHERE turn_id='8'")
        self.assertEqual(self.context()[0], [str(i) for i in reversed(range(8))])

    def test_deduplication_and_only_constant_labels_and_counts(self):
        self.turn('origin', 1, user=True)
        self.turn('last', 2, 'inProgress')
        for t in ('origin', 'last'):
            self.item(t, 'cmd', command='forbidden body', output='forbidden body', exitCode=1)
        self.item('last', 'cmd2', exitCode=0)
        self.item('last', 'cmd3', exitCode=False, status='inProgress')
        self.item('last', 'change', 'fileChange', status='declined')
        self.item('last', 'agent', 'subAgentActivity', agentThreadId='forbidden body')
        self.item('last', 'tool', 'mcpToolCall', status='completed', tool='forbidden body')
        for kind in ('agentMessage', 'reasoning', 'functionCallOutput', 'unknown'):
            self.item('last', kind, kind, status='failed', text='forbidden body')
        self.db.commit()
        before = self.file.read_bytes()
        ids, summary = self.context()
        self.assertEqual(ids, ['origin'])
        self.assertEqual(summary, '命令执行 3 次（成功 1 次，失败或中止 1 次）、文件变更 1 次（失败或中止 1 次）、'
                                  'MCP 工具调用 1 次（完成 1 次）、子任务活动 1 次')
        self.assertEqual(self.file.read_bytes(), before)

    def test_no_history_missing_current_and_stale_schema(self):
        self.assertEqual(context_for(self.home / 'missing', 'local', 'last'), ([], ''))
        self.turn('request', 4, user=True)
        self.turn('last', 7, 'completed', session='other')
        self.assertEqual(self.context(), ([], ''))
        self.turn('last', 7, 'completed')
        self.assertEqual(self.context(), (['request'], ''))
        (self.home / 'thread_history_2.sqlite').write_bytes(b'not a database')
        self.assertEqual(self.context(), ([], ''))

    def test_progress_uses_only_public_current_chain_messages(self):
        self.turn('old', 1, 'completed', user=True)
        self.turn('request', 10, user=True)
        self.turn('last', 20, 'inProgress')
        for turn, session, index, text in [('last', 'local', 21, '已核对目录。'),
                                          ('request', 'local', 11, '正在检查版式。'),
                                          ('last', 'other', 22, 'cross-session'),
                                          ('old', 'local', 2, 'older-turn')]:
            self.item(turn, str(index), 'agentMessage', session, index,
                      phase='commentary', text=text)
        for kind in ('reasoning', 'userMessageIgnored', 'mcpToolCall', 'functionCallOutput'):
            self.item('last', kind, kind, ordinal=25, phase='commentary', text='excluded')
        for i, (phase, text) in enumerate((('final_answer', 'final'), ('analysis', 'other'),
                                           ('commentary', ['invalid']), ('commentary', 'a' * 1601),
                                           ('commentary', 42), (None, 'no phase'))):
            self.item('last', str(30 + i), 'agentMessage', ordinal=30 + i, phase=phase, text=text)
        self.db.commit()
        self.assertEqual(commentary_for(self.home, 'local', 'last', ['request']),
                         ['正在检查版式。', '已核对目录。'])
        for wrong in ([], ['old'], ['request', 'old']):
            self.assertEqual(commentary_for(self.home, 'local', 'last', wrong), [])
        self.item('last', 'fresh', 'userMessage', ordinal=49)
        self.db.commit()
        self.assertEqual(commentary_for(self.home, 'local', 'last', ['request']), [])
        self.assertEqual(commentary_for(self.home, 'local', 'last', []), ['已核对目录。'])

    def test_progress_only_latest_twelve_in_order(self):
        self.turn('last', 1, 'inProgress', user=True)
        for i in reversed(range(20)):
            self.item('last', str(i), 'agentMessage', ordinal=i + 5, phase='commentary', text=str(i))
        for i, text in enumerate((' ', '\n\t', '\u3000')):
            self.item('last', str(i + 30), 'agentMessage', ordinal=i + 30, phase='commentary', text=text)
        self.db.commit()
        self.assertEqual(commentary_for(self.home, 'local', 'last', []), [str(i) for i in range(8, 20)])

    def test_malformed_unicode_does_not_discard_other_progress(self):
        self.turn('last', 1, 'completed', user=True)
        for i, line in enumerate(('before', '\udccc', 'after')):
            self.item('last', str(i), 'agentMessage', ordinal=i + 2, phase='commentary', text=line)
        self.db.commit()
        self.assertEqual(commentary_for(self.home, 'local', 'last', []), ['before', 'after'])

    def test_missing_columns_lock_and_unverified_turn_no_progress(self):
        self.turn('last', 1, 'completed', user=True)
        self.item('last', 'one', 'agentMessage', ordinal=5, phase='commentary', text='sample')
        self.db.commit()
        self.assertEqual(commentary_for(self.home, 'local', 'missing', []), [])
        self.db.execute('BEGIN EXCLUSIVE')
        try:
            self.assertEqual(commentary_for(self.home, 'local', 'last', []), [])
        finally:
            self.db.rollback()
        self.db.execute('ALTER TABLE thread_items DROP COLUMN rollout_ordinal')
        self.db.commit()
        self.assertEqual(commentary_for(self.home, 'local', 'last', []), [])


if __name__ == '__main__':
    unittest.main()
