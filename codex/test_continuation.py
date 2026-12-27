"""Isolated Stop handling when Codex resumes with a different turn ID."""
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_memory as fixture

memory = fixture.memory
ACTIONS = '执行命令 3 次，其中失败 1 次。'


class ContinuationTests(unittest.TestCase):
    def setUp(self):
        self.hook = h = fixture.HookTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.addCleanup(h.tearDown)
        self.enterContext(patch.object(memory, 'HOME', h.cwd / 'empty-home'))
        self.chain = {}
        self.enterContext(patch.object(memory, 'context_for', create=True,
                                       side_effect=lambda home, session_id, turn_id:
                                       self.chain.get(turn_id, ([], ''))))

    def tearDown(self):
        # Hook failures are logged and swallowed. A failed hook is not a safe skip.
        events = [c.args[0] for c in memory.log.call_args_list]
        self.assertNotIn('Stop_error', events)
        self.assertNotIn('UserPromptSubmit_error', events)

    def test_verified_resume_combines_request_result_and_actions_once(self):
        h = self.hook
        h.submit('请核对页眉。', turn='a')
        self.chain['b'] = (['a'], ACTIONS)
        h.stop('已调整字体。', turn='b')
        note = h.only_note()
        for part in ('页眉', '调整字体', ACTIONS):
            self.assertIn(part, note)
        h.request.reset_mock()
        h.stop('重复结束。', turn='b')
        h.stop('迟到的结束事件。', turn='a')
        h.request.assert_not_called()
        self.assertEqual(h.only_note(), note)

    def test_two_interruptions_before_final_stop(self):
        h = self.hook
        h.submit('请核对尾注。', turn='a')
        self.chain['c'] = (['b', 'a'], ACTIONS)
        h.stop('已修复编号。', turn='c')
        note = h.only_note()
        self.assertIn('尾注', note)
        self.assertIn('修复编号', note)

    def test_concurrent_resume_owns_source_once(self):
        from concurrent.futures import ThreadPoolExecutor
        h = self.hook
        h.submit('请核对尾注。', turn='a')
        self.chain['b'] = (['a'], ACTIONS)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: h.stop('已校正编号。', turn='b'), range(4)))
        self.assertIn('尾注', h.only_note())
        h.stop(turn='a')
        self.assertEqual(len(h.posts), 1)

    def test_resume_honors_prior_opt_out(self):
        h = self.hook
        h.submit('请核对页眉。', turn='a')
        h.submit('本轮不记。', turn='a')
        h.request.reset_mock()
        self.chain['b'] = (['a'], ACTIONS)
        h.stop(turn='b')
        h.stop(turn='a')
        h.request.assert_not_called()

    def test_other_session_cannot_consume_interrupted_request(self):
        h = self.hook
        h.submit('请核对页眉。', turn='a', session='original')
        h.request.reset_mock()
        self.chain['b'] = (['a'], ACTIONS)
        h.stop(turn='b', session='other')
        h.request.assert_not_called()
        h.stop(turn='b', session='original')
        self.assertIn('页眉', h.only_note())

    def test_other_project_cannot_consume_interrupted_request(self):
        h = self.hook
        h.submit('请核对目录。', turn='a')
        h.request.reset_mock()
        self.chain['b'] = (['a'], ACTIONS)
        with patch.object(memory, 'bank_for', return_value='codex-other-' + '1' * 20):
            h.stop(turn='b')
        h.request.assert_not_called()
        h.stop(turn='b')
        self.assertIn('目录', h.only_note())

    def test_action_metadata_alone_never_authorizes_recovery(self):
        h = self.hook
        h.submit('请核对页眉。', turn='a')
        h.request.reset_mock()
        self.chain['b'] = ([], ACTIONS)
        h.stop(turn='b')
        h.request.assert_not_called()
        h.stop(turn='a')
        self.assertIn('页眉', h.only_note())

    def test_verified_chain_with_missing_source_does_not_pick_an_unrelated_turn(self):
        h = self.hook
        h.submit('核对更早的目录。', turn='unrelated')
        h.request.reset_mock()
        self.chain['b'] = (['a'], ACTIONS)
        h.stop(turn='b')
        h.request.assert_not_called()
        h.stop(turn='unrelated')
        self.assertIn('更早的目录', h.only_note())

    def test_completed_turn_cannot_be_recovered(self):
        h = self.hook
        h.submit(turn='a')
        h.stop(turn='a')
        h.request.reset_mock()
        self.chain['b'] = (['a'], ACTIONS)
        h.stop(turn='b')
        h.request.assert_not_called()
        self.assertEqual(len(h.posts), 1)

    def test_expired_source_is_not_recovered(self):
        h = self.hook
        h.submit(turn='a')
        h.request.reset_mock()
        self.chain['b'] = (['a'], ACTIONS)
        with patch.object(memory, 'time', wraps=time) as clock:
            clock.time.return_value = time.time() + 2 * 86400
            h.stop(turn='b')
        h.request.assert_not_called()

    def test_normal_turn_uses_own_request_and_action_counts(self):
        h = self.hook
        h.submit('检查旧目录。', turn='a')
        h.submit('核对页码。', turn='b')
        self.chain['b'] = ([], ACTIONS)
        h.stop('已调整字号。', turn='b')
        note = h.only_note()
        for part in ('页码', '调整字号', ACTIONS):
            self.assertIn(part, note)
        self.assertNotIn('旧目录', note)

    def test_late_user_boundary_stops_merge_before_queueing(self):
        h = self.hook
        h.submit('核对旧页码。', turn='a')
        self.chain['b'] = (['a'], ACTIONS)
        h.request.reset_mock()
        def projection_caught_up(*args):
            self.chain['b'] = ([], '')
            return []
        with patch.object(memory, 'commentary_for', side_effect=projection_caught_up):
            h.stop('已调整字号。', turn='b')
        h.request.assert_not_called()
        h.stop(turn='a')
        self.assertIn('旧页码', h.only_note())

if __name__ == '__main__':
    unittest.main()
