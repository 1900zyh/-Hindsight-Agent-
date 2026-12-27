"""Offline tests for first use of a project bank and asynchronous submission."""
import io
import json
from pathlib import Path
import sys
import unittest
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_memory as fixture

BANK, PREFERENCE, memory = fixture.BANK, fixture.PREFERENCE, fixture.memory
OTHER = 'codex-other-11111111111111111111'
MISSING = json.dumps({'detail': f"Bank '{BANK}' not found"}).encode()


class FirstWriteTests(unittest.TestCase):
    def setUp(self):
        # Reuse the isolated hook fixture without inheriting its test methods.
        self.hook = h = fixture.HookTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.addCleanup(h.tearDown)
        self.error = (404, MISSING)
        self.receipt_changes = {}

        def request(bank, endpoint, data=None, timeout=None):
            if self.error and bank == BANK and endpoint == 'memories/recall':
                code, body = self.error
                exc = HTTPError('local', code, 'fixture', {}, io.BytesIO(body))
                self.addCleanup(exc.close)
                raise exc
            response = h.fake_request(bank, endpoint, data, timeout)
            return response | self.receipt_changes if endpoint == 'memories' else response

        h.request.side_effect = request

    def test_first_read_preserves_preference_until_stop(self):
        h = self.hook
        context = h.submit(PREFERENCE)['hookSpecificOutput']['additionalContext']
        for text in (BANK, '自动建库', '待确认', '候选约定'):
            self.assertIn(text, context)
        self.assertNotIn(PREFERENCE, context)
        memory.log.assert_called_once_with('empty', BANK)
        self.assertEqual(h.request.call_count, 1)
        self.assertEqual(h.posts, [])
        h.stop(memory.NEW_BANK_NOTICE)
        h.stop()
        self.assertEqual(h.only_note(), '用户明确提出：' + PREFERENCE)
        self.assertIs(h.posts[0]['async'], True)
        op = h.posts[0]['operation_id']
        memory.log.assert_any_call('submitted', BANK, operation=op)
        self.assertEqual((memory.STATE / 'pending' / BANK / op).read_bytes(), b'')
        self.assertNotIn(PREFERENCE, str(memory.log.call_args_list))

    def test_first_ordinary_request_is_retained_without_the_bank_notice(self):
        h = self.hook
        context = h.submit('请检查排版。')['hookSpecificOutput']['additionalContext']
        self.assertNotIn('候选约定', context)
        self.assertEqual(h.request.call_count, 1)
        self.assertFalse(h.posts)
        h.stop(memory.NEW_BANK_NOTICE)
        note = h.only_note()
        self.assertIn('排版', note)
        for fragment in ('暂未创建', '自动建库', '查询了库状态', '保存结果待确认'):
            self.assertNotIn(fragment, note)
        self.assertEqual(h.request.call_count, 2)

    def test_empty_results_from_existing_bank_have_no_first_write_notice(self):
        self.error = None
        self.assertEqual(self.hook.submit(PREFERENCE), {})
        memory.log.assert_called_with('recall', BANK, count=0)
        self.hook.stop('收到。')
        self.assertEqual(self.hook.only_note(), '用户明确提出：' + PREFERENCE)

    def test_retraction_replaces_the_candidate_and_opt_out_suppresses_the_turn(self):
        h = self.hook
        h.submit(PREFERENCE)
        h.submit('刚才说错了，取消上条要求。')
        h.stop('收到。')
        note = h.only_note()
        self.assertNotIn('中文', note)
        self.assertRegex(note, '取消|撤销|撤回|更正|说错')
        h.posts.clear()
        h.submit(PREFERENCE, turn='b')
        h.request.reset_mock()
        h.submit('这轮不记。', turn='b')
        h.submit(PREFERENCE, turn='b')
        h.stop(turn='b')
        h.request.assert_not_called()
        self.assertEqual(h.posts, [])

    def test_unverified_target_blocks_both_notice_and_write(self):
        h = self.hook
        cases = [(401, MISSING), (403, MISSING), (404, b'{"detail":"Not Found"}'),
                 (404, MISSING.replace(BANK.encode(), OTHER.encode())),
                 (404, b'not json'), (404, MISSING + b' ' * 1024)]
        for i, error in enumerate(cases):
            with self.subTest(case=i):
                self.error = error
                h.request.reset_mock()
                self.assertEqual(h.submit(PREFERENCE, turn=str(i)), {})
                self.assertEqual(memory.log.call_args.args[0], 'UserPromptSubmit_error')
                h.submit(PREFERENCE, turn=str(i))
                h.stop(turn=str(i))
                self.assertEqual(h.request.call_count, 1)
        self.assertFalse(h.posts)

    def test_invalid_submission_receipts_never_start_tracking(self):
        h = self.hook
        cases = [{'bank_id': OTHER}, {'operation_id': 'wrong'}, {'async': False},
                 {'success': False}, {'items_count': 2}, {'items_count': True}, {'items_count': 1.0}]
        for i, invalid in enumerate(cases):
            with self.subTest(invalid=invalid):
                self.receipt_changes = invalid
                h.submit(PREFERENCE, turn=str(i))
                h.stop(turn=str(i))
                self.assertEqual(memory.log.call_args.args[0], 'submission_rejected')
                self.assertFalse((memory.STATE / 'pending').exists())

    def test_two_timeouts_track_only_the_original_operation(self):
        h = self.hook
        h.submit(PREFERENCE)
        attempts = []

        def lose_response(bank, endpoint, data=None, timeout=None):
            attempts.append((bank, endpoint, data['operation_id'], data['items'][0]['document_id']))
            raise TimeoutError()

        h.request.side_effect = lose_response
        h.stop()
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        self.assertEqual(attempts[0][:2], (BANK, 'memories'))
        op = attempts[0][2]
        events = memory.log.call_args_list
        self.assertNotIn('submitted', [c.args[0] for c in events])
        self.assertIn((('submission_unknown', BANK), op),
                      [(c.args, c.kwargs.get('operation')) for c in events])
        marker = memory.STATE / 'pending' / BANK / op
        self.assertEqual(list(marker.parent.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b'')

        h.request.reset_mock()
        h.request.side_effect = h.fake_request
        h.stop()
        memory.check_submission(BANK)
        memory.check_submission(BANK)
        self.assertEqual(h.request.call_count, 1)
        self.assertEqual(h.request.call_args.args, (BANK, 'operations/' + op))
        memory.log.assert_any_call('operation_completed', BANK, operation=op)
        self.assertFalse(marker.exists())

    def submit_preference(self):
        h = self.hook
        h.submit(PREFERENCE)
        h.stop('收到。')
        op = h.posts[0]['operation_id']
        return op, memory.STATE / 'pending' / BANK / op

    def test_status_must_match_pending_retain(self):
        h = self.hook
        op, marker = self.submit_preference()
        accepted = {'operation_id': op, 'operation_type': 'batch_retain', 'status': 'completed'}
        for invalid in ({'operation_id': 'wrong'}, {'bank_id': OTHER},
                        {'operation_type': 'reflect'}, {'operation_type': None}):
            with self.subTest(invalid=invalid):
                h.request.side_effect = [accepted | invalid]
                memory.check_submission(BANK)
                memory.log.assert_called_with('tracking_error', BANK, operation=op, error='InvalidReceipt')
                self.assertTrue(marker.exists())
        h.request.side_effect = [accepted | {'status': 'processing'}, accepted]
        memory.check_submission(BANK)
        self.assertTrue(marker.exists())
        memory.check_submission(BANK)
        memory.log.assert_called_with('operation_completed', BANK, operation=op)
        self.assertFalse(marker.exists())
        self.assertEqual(len(h.posts), 1)

    def test_not_found_needs_matching_id_but_no_operation_type(self):
        h = self.hook
        op, marker = self.submit_preference()
        h.request.side_effect = [{'status': 'not_found', 'operation_id': value} for value in ('wrong', op)]
        memory.check_submission(BANK)
        self.assertTrue(marker.exists())
        memory.check_submission(BANK)
        memory.log.assert_called_with('operation_not_found', BANK, operation=op)
        self.assertFalse(marker.exists())

    def test_legacy_failed_operation_does_not_resubmit(self):
        op, marker = self.submit_preference()
        # Older hooks left only an empty marker, without explicit replay state.
        (memory.STATE / 'outbox' / BANK / (op + '.json')).unlink()
        h = self.hook
        h.request.reset_mock()
        h.request.side_effect = [{'status': 'failed', 'operation_id': op, 'operation_type': 'batch_retain'}]
        memory.check_submission(BANK)
        memory.check_submission(BANK)
        memory.log.assert_called_with('operation_failed', BANK, operation=op)
        self.assertFalse(marker.exists())
        self.assertEqual(h.request.call_count, 1)
        self.assertEqual(h.request.call_args.args, (BANK, 'operations/' + op))


if __name__ == '__main__':
    unittest.main()
