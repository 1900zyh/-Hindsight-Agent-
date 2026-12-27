"""Offline, observable recovery behavior of the Codex hook across turns."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from http.client import IncompleteRead
import io
import json
import os
from pathlib import Path
import sys
from threading import Event
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_memory as fixture

BANK, memory = fixture.BANK, fixture.memory
OTHER = 'codex-other-11111111111111111111'
RECALL = 'memories/recall'
SUBJECT = '金盏菊排版'
RESULT = '青石目录校对'


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.hook = h = fixture.HookTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.addCleanup(h.tearDown)
        http = self.enterContext(patch.object(memory.HTTP, 'open', side_effect=AssertionError('offline')))
        self.addCleanup(http.assert_not_called)
        self.clock = self.enterContext(patch.object(time, 'time', return_value=time.time()))
        self.calls = []
        self.responses = {}
        h.request.side_effect = self.request

    def request(self, bank, endpoint, data=None, timeout=None):
        # Assertion failures inside the hook are caught by the hook, so collect
        # calls and verify them from the test, including the bank and payload.
        self.calls.append((bank, endpoint, deepcopy(data)))
        response = self.responses.get(endpoint)
        if isinstance(response, BaseException):
            raise response
        if response is not None:
            return response
        return self.hook.fake_request(bank, endpoint, data, timeout)

    def tearDown(self):
        for text in (SUBJECT, RESULT):
            self.assertNotIn(text, str(memory.log.call_args_list))

    def reject(self, code):
        error = HTTPError('offline', code, 'fixture', {}, io.BytesIO(b'{"detail":"Not Found"}'))
        self.addCleanup(error.close)
        return error

    def original(self, failure=TimeoutError, turn='original'):
        self.hook.submit('请核对' + SUBJECT + '。', turn=turn)
        self.calls.clear()
        if failure:
            self.responses['memories'] = failure() if failure is TimeoutError else self.reject(failure)
        self.hook.stop('已完成' + RESULT + '。', turn=turn)
        self.assertEqual(len(self.calls), 2 if failure is TimeoutError else 1)
        bank, endpoint, self.body = self.calls[0]
        self.assertEqual((bank, endpoint), (BANK, 'memories'))
        self.assertEqual(self.calls[-1], self.calls[0])
        self.assertIn(SUBJECT, self.body['items'][0]['content'])
        self.assertIn(RESULT, self.body['items'][0]['content'])
        self.op = self.body['operation_id']
        self.status = 'operations/' + self.op
        self.retry = self.status + '/retry'
        self.responses.clear()
        self.calls.clear()

    def later(self, status, turn='next', **changes):
        self.clock.return_value += 60
        self.calls.clear()
        receipt = {'status': status, 'operation_id': self.op}
        if status != 'not_found':
            receipt['operation_type'] = 'batch_retain'
        self.responses[self.status] = receipt | changes
        self.hook.submit('继续检查字体。', turn=turn)
        self.assertEqual(self.calls[0][:2], (BANK, RECALL))
        self.assertNotIn(SUBJECT, str(self.calls[0]))
        return self.calls[1:]

    def test_lost_acknowledgement_completed_is_not_resent(self):
        self.original()
        self.assertEqual(self.later('completed'), [(BANK, self.status, None)])
        self.assertFalse(self.later('not_found', 'again'))

    def test_truncated_reply_retries_same_request_then_tracks_without_guessing(self):
        self.hook.submit()
        self.calls.clear()
        self.responses['memories'] = IncompleteRead(b'{')
        self.hook.stop()
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0], self.calls[1])
        op = self.calls[0][2]['operation_id']
        memory.log.assert_any_call('submission_unknown', BANK, operation=op, error='IncompleteRead')
        self.calls.clear()
        self.hook.submit(turn='confirm')
        self.assertEqual(self.calls[1:], [(BANK, 'operations/' + op, None)])
        memory.log.assert_any_call('operation_completed', BANK, operation=op)

    def test_lost_acknowledgement_not_found_reuses_original_document_and_operation(self):
        self.original()
        calls = self.later('not_found')
        self.assertEqual(calls, [(BANK, self.status, None), (BANK, 'memories', self.body)])
        self.assertEqual(self.later('completed', 'confirmed'), [(BANK, self.status, None)])
        self.assertFalse(self.later('not_found', 'again'))

    def test_failed_async_write_retries_the_server_job_without_resending_content(self):
        self.original(None)
        self.responses[self.retry] = {'success': True, 'operation_id': self.op}
        calls = self.later('failed')
        self.assertEqual(calls, [(BANK, self.status, None), (BANK, self.retry, {})])
        self.assertEqual(self.later('completed', 'confirmed'), [(BANK, self.status, None)])
        self.assertFalse(self.later('failed', 'again'))

    def test_unconfirmed_receipt_does_not_replay(self):
        self.original()
        for i, (status, changes) in enumerate((('processing', {}), ('not_found', {'operation_id': 'wrong'}),
                                               ('failed', {'operation_type': 'reflect'}),
                                               ('failed', {'bank_id': OTHER}))):
            with self.subTest(status=status, changes=changes):
                self.assertEqual(self.later(status, str(i), **changes), [(BANK, self.status, None)])
        self.assertEqual(self.later('completed'), [(BANK, self.status, None)])

    def test_cancelled_operation_is_not_replayed(self):
        self.original(None)
        self.assertEqual(self.later('cancelled'), [(BANK, self.status, None)])
        self.assertFalse(self.later('not_found', 'again'))

    def test_malformed_status_cannot_trigger_replay_or_discard_the_only_copy(self):
        self.original()
        invalid = [('not_found', {'child_operations': [{'status': 'cancelled'}]}),
                   ('not_found', {'child_operations': {}}),
                   ('not_found', {'result_metadata': []}),
                   ('failed', {'child_operations': [{}]}),
                   ('failed', {'child_operations': [None]})]
        for i, (status, fields) in enumerate(invalid):
            with self.subTest(status=status, fields=fields):
                memory.log.reset_mock()
                self.assertEqual(self.later(status, str(i), **fields), [(BANK, self.status, None)])
                memory.log.assert_any_call('tracking_error', BANK, operation=self.op, error='InvalidReceipt')
        self.assertEqual(self.later('not_found'), [(BANK, self.status, None), (BANK, 'memories', self.body)])

    def test_canceled_operation_is_not_replayed(self):
        self.original(None)
        self.assertEqual(self.later('canceled'), [(BANK, self.status, None)])
        self.assertFalse(self.later('not_found', 'again'))

    def test_contradictory_status_preserves_copy_until_consistent_confirmation(self):
        self.original()
        path = memory.STATE / 'outbox' / BANK / (self.op + '.json')
        before = path.read_bytes()
        conflicts = [('completed', {'success': False}),
                     ('completed', {'child_operations': [{'status': 'completed', 'bank_id': OTHER}]}),
                     ('completed', {'child_operations': [{'status': 'failed'}]}),
                     ('completed', {'child_operations': [{'status': 'processing'}]}),
                     ('failed', {'child_operations': [{'status': 'queued'}, {'status': 'failed'}]}),
                     ('not_found', {'result_metadata': {'unit_ids_count': 2}})]
        for n, (status, fields) in enumerate(conflicts):
            with self.subTest(status=status, fields=fields):
                memory.log.reset_mock()
                self.assertEqual(self.later(status, str(n), **fields), [(BANK, self.status, None)])
                memory.log.assert_any_call('tracking_error', BANK, operation=self.op, error='InvalidReceipt')
                self.assertNotIn('operation_completed', [c.args[0] for c in memory.log.call_args_list])
                self.assertEqual(path.read_bytes(), before)
        children = [{'status': 'completed', 'bank_id': BANK}, {'status': 'completed'}]
        self.assertEqual(self.later('completed', child_operations=children), [(BANK, self.status, None)])
        memory.log.assert_any_call('operation_completed', BANK, operation=self.op)
        self.assertFalse(path.exists())

    def test_inconsistent_parent_cannot_revive_cancelled_child(self):
        self.original()
        child = [{'status': 'cancelled'}]
        self.assertEqual(self.later('completed', child_operations=child), [(BANK, self.status, None)])
        memory.log.assert_any_call('tracking_error', BANK, operation=self.op, error='InvalidReceipt')
        path = memory.STATE / 'outbox' / BANK / (self.op + '.json')
        self.assertTrue(json.loads(path.read_bytes())['sealed'])
        self.assertEqual(self.later('not_found', 'missing'), [(BANK, self.status, None)])
        self.assertFalse(self.later('failed', 'again'))

    def test_unexpected_status_on_submission_requires_confirmation(self):
        for n, status in enumerate(('failed', 'not_found', 'cancelled', 'canceled', 'unknown', 'queued')):
            with self.subTest(status=status):
                memory.log.reset_mock()

                def with_status(bank, endpoint, data=None, timeout=None):
                    reply = self.request(bank, endpoint, data, timeout)
                    return reply | {'status': status} if endpoint == 'memories' else reply

                self.hook.request.side_effect = with_status
                self.original(None, 'ack-' + str(n))
                path = memory.STATE / 'outbox' / BANK / (self.op + '.json')
                events = [c.args[0] for c in memory.log.call_args_list]
                self.assertEqual('submitted' in events, status == 'queued')
                if status in ('cancelled', 'canceled'):
                    self.assertFalse(path.exists())
                    self.assertFalse(self.later('not_found', 'cancel-' + str(n)))
                else:
                    self.assertEqual('sealed' in json.loads(path.read_bytes()), status != 'queued')
                    self.assertEqual(self.later('completed', 'finish-' + str(n)), [(BANK, self.status, None)])

    def test_retry_receipt_with_negative_status_is_not_success(self):
        self.original(None)
        for n, status in enumerate(('failed', 'not_found', 'canceled')):
            with self.subTest(status=status):
                self.responses[self.retry] = {'success': True, 'operation_id': self.op, 'status': status}
                self.assertEqual(self.later('failed', str(n)), [(BANK, self.status, None), (BANK, self.retry, {})])
                self.assertNotIn('operation_retried', [c.args[0] for c in memory.log.call_args_list])
        self.assertFalse(self.later('failed', 'again'))

    def test_explicit_cancellation_from_retry_stops_future_attempts(self):
        self.original(None)
        self.responses[self.retry] = {'operation_id': self.op, 'status': 'cancelled', 'success': False}
        self.assertEqual(self.later('failed'), [(BANK, self.status, None), (BANK, self.retry, {})])
        self.assertFalse(self.later('failed', 'again'))

    def test_wrong_target_is_rejected_before_ambiguous_submission_status(self):
        for n, change in enumerate(({'operation_id': 'wrong'}, {'bank_id': OTHER})):
            with self.subTest(change=change):
                self.original(turn='wrong-' + str(n))
                self.responses['memories'] = {'success': True, 'operation_id': self.op, 'async': True,
                                              'bank_id': BANK, 'items_count': 1, 'status': 'failed'} | change
                self.assertEqual(self.later('not_found', 'first-' + str(n)),
                                 [(BANK, self.status, None), (BANK, 'memories', self.body)])
                memory.log.assert_any_call('submission_rejected', BANK, operation=self.op)
                self.assertFalse(self.later('not_found', 'again-' + str(n)))

    def test_cancelled_child_prevents_retry_of_failed_parent(self):
        for status in ('cancelled', 'canceled'):
            with self.subTest(status=status):
                self.original(None, status)
                children = [{'status': 'failed'}, {'status': status}]
                self.assertEqual(self.later('failed', status + '-check', child_operations=children),
                                 [(BANK, self.status, None)])
                self.assertFalse(self.later('failed', status + '-again'))

    def test_expired_unknown_submission_never_contacts_the_operation(self):
        self.original()
        self.clock.return_value += 7 * 86400
        self.assertFalse(self.later('not_found'))
        memory.log.assert_any_call('tracking_expired', BANK, operation=self.op)
        self.assertFalse(self.later('not_found', 'again'))

    def test_expiry_during_status_check_prevents_replay(self):
        self.original()
        self.clock.return_value += 7 * 86400 - 60.1

        def advance_clock(bank, endpoint, data=None, timeout=None):
            if endpoint == self.status:
                self.clock.return_value += 0.2
            return self.request(bank, endpoint, data, timeout)

        self.hook.request.side_effect = advance_clock
        self.assertEqual(self.later('not_found'), [(BANK, self.status, None)])
        memory.log.assert_any_call('tracking_expired', BANK, operation=self.op)
        self.assertFalse(self.later('not_found', 'again'))

    def test_at_most_three_replays_even_if_each_response_is_lost(self):
        self.original()
        self.responses['memories'] = TimeoutError()
        for n in range(3):
            self.assertEqual(self.later('not_found', 'retry-' + str(n)),
                             [(BANK, self.status, None), (BANK, 'memories', self.body)])
        self.assertEqual(self.later('not_found', 'limit'), [(BANK, self.status, None)])
        memory.log.assert_any_call('recovery_exhausted', BANK, operation=self.op)
        self.assertFalse(self.later('not_found', 'again'))

    def test_replay_is_exclusive_across_concurrent_submits(self):
        self.original()
        self.clock.return_value += 60
        self.responses[self.status] = {'status': 'not_found', 'operation_id': self.op}
        entered, release = Event(), Event()

        def block_first_replay(bank, endpoint, data=None, timeout=None):
            if endpoint == 'memories' and not entered.is_set():
                entered.set()
                if not release.wait(5):
                    raise TimeoutError()
            return self.request(bank, endpoint, data, timeout)

        self.hook.request.side_effect = block_first_replay
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.hook.submit, '检查页眉。', turn='first')
            try:
                self.assertTrue(entered.wait(3))
                second = pool.submit(self.hook.submit, '校正尾注。', turn='second')
                second.result(timeout=3)
            finally:
                release.set()
            first.result(timeout=3)
        self.assertEqual([c[1] for c in self.calls].count(RECALL), 2)
        self.assertEqual([c for c in self.calls if c[1] != RECALL],
                         [(BANK, self.status, None), (BANK, 'memories', self.body)])
        self.assertNotIn('UserPromptSubmit_error', [c.args[0] for c in memory.log.call_args_list])

    def test_new_prompt_cannot_race_a_first_send_waiting_for_its_reply(self):
        self.hook.submit()
        self.calls.clear()

        def during_send(bank, endpoint, data=None, timeout=None):
            reply = self.request(bank, endpoint, data, timeout)
            if endpoint == 'memories':
                self.hook.submit(turn='in-flight')
            return reply

        self.hook.request.side_effect = during_send
        self.hook.stop()
        self.assertEqual([c[1] for c in self.calls], ['memories', RECALL])
        op = self.calls[0][2]['operation_id']
        self.hook.submit(turn='after-ack')
        self.assertEqual(self.calls[-1], (BANK, 'operations/' + op, None))

    def test_wrong_document_cannot_authorize_replay_or_complete_the_job(self):
        self.original()
        metadata = {'document_id': 'codex-turn-' + 'a' * 32}
        for status in ('not_found', 'failed', 'completed'):
            with self.subTest(status=status):
                self.assertEqual(self.later(status, status, result_metadata=metadata),
                                 [(BANK, self.status, None)])
        self.assertEqual(self.later('not_found'), [(BANK, self.status, None), (BANK, 'memories', self.body)])

    def test_wrong_acknowledgement_on_replay_never_reports_submission(self):
        self.original()
        self.responses['memories'] = {'operation_id': self.op, 'bank_id': OTHER,
                                      'success': True, 'async': True, 'items_count': 1}
        self.assertEqual(self.later('not_found'), [(BANK, self.status, None), (BANK, 'memories', self.body)])
        memory.log.assert_any_call('submission_rejected', BANK, operation=self.op)
        self.assertNotIn('submitted', [c.args[0] for c in memory.log.call_args_list])
        self.assertFalse(self.later('not_found', 'again'))

    def test_retry_acknowledgement_must_confirm_success_bank_and_operation(self):
        self.original(None)
        valid = {'success': True, 'operation_id': self.op, 'bank_id': BANK}
        for n, bad in enumerate(({'operation_id': 'wrong'}, {'bank_id': OTHER}, {'success': False})):
            with self.subTest(change=bad):
                memory.log.reset_mock()
                self.responses[self.retry] = valid | bad
                self.assertEqual(self.later('failed', 'check-' + str(n)),
                                 [(BANK, self.status, None), (BANK, self.retry, {})])
                memory.log.assert_any_call('tracking_error', BANK, operation=self.op, error='InvalidRetryReceipt')
                self.assertNotIn('operation_retried', [c.args[0] for c in memory.log.call_args_list])
        self.assertEqual(self.later('completed'), [(BANK, self.status, None)])

    def test_damaged_records_rotate_without_postponing_their_expiry(self):
        self.check_damaged_records([b'{', b'{"created":null}'])

    def test_excessively_nested_records_cannot_starve_newer_work(self):
        self.check_damaged_records([b'[' * 5000 + b']' * 5000] * 2)

    def test_oversized_records_cannot_consume_checks_for_other_jobs(self):
        record = {'created': time.time(), 'replays': 0, 'document': 'codex-turn-' + 'b' * 32}
        self.check_damaged_records([json.dumps(record).encode() + b' ' * (1024 * 1024)] * 2)

    def test_one_inaccessible_file_does_not_block_other_operations(self):
        self.original(None)
        broken = memory.STATE / 'outbox' / BANK / (str(uuid.uuid4()) + '.json')
        broken.write_bytes(b'{}')
        stat = Path.stat

        def unreadable(path, *args, **kwargs):
            if path == broken:
                raise PermissionError('fixture')
            return stat(path, *args, **kwargs)

        with patch.object(Path, 'stat', unreadable):
            self.assertEqual(self.later('completed'), [(BANK, self.status, None)])
        self.assertEqual(broken.read_bytes(), b'{}')

    def check_damaged_records(self, payloads):
        self.original(None)
        queue = memory.STATE / 'outbox' / BANK
        old = time.time() - 2 * 86400
        # Put two broken records before the valid job in a two-check budget.
        damaged = []
        for payload in payloads:
            path = queue / (str(uuid.uuid4()) + '.json')
            path.write_bytes(payload)
            os.utime(path, (old, old))
            damaged.append(path)
        marker = memory.STATE / 'pending' / BANK / self.op
        os.utime(marker, (old + 3600, old + 3600))
        self.assertFalse(self.later('completed', 'damaged'))
        for path in damaged:
            memory.log.assert_any_call('tracking_error', BANK, operation=path.stem, error='InvalidQueue')
        self.assertEqual(self.later('completed', 'healthy'), [(BANK, self.status, None)])
        self.clock.return_value += 6 * 86400
        self.assertFalse(self.later('not_found', 'expired'))
        for path in damaged:
            self.assertFalse(path.exists())
            memory.log.assert_any_call('tracking_expired', BANK, operation=path.stem)

    def test_only_expired_operation_temporaries_in_this_project_are_removed(self):
        root = memory.STATE / 'outbox'
        keep = [root / BANK / (str(uuid.uuid4()) + '.tmp'), root / BANK / 'other.tmp',
                root / OTHER / (str(uuid.uuid4()) + '.tmp')]
        expired = root / BANK / (str(uuid.uuid4()) + '.tmp')
        old = time.time() - 8 * 86400
        for path in [expired, *keep]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')
            if path != keep[0]:
                os.utime(path, (old, old))
        self.hook.submit('检查页码。')
        self.assertEqual([c[:2] for c in self.calls], [(BANK, RECALL)])
        self.assertFalse(expired.exists())
        for path in keep:
            self.assertEqual(path.read_bytes(), b'fixture')

    def check_degraded_storage(self, event):
        # Inspect the disposable state at the actual send, before receipt handling
        # could erase an inadvertently unprotected copy. Check again after Stop.
        snapshots = []

        def capture():
            snapshots.append([p.read_bytes() for p in memory.STATE.rglob('*') if p.is_file()])

        def inspect_send(bank, endpoint, data=None, timeout=None):
            if endpoint == 'memories':
                capture()
            return self.request(bank, endpoint, data, timeout)

        self.hook.request.side_effect = inspect_send
        self.original(None)
        capture()
        self.assertEqual(len(snapshots), 2)
        self.assertIn(event, [c.args[0] for c in memory.log.call_args_list])
        memory.log.assert_any_call('submitted', BANK, operation=self.op)
        for files in snapshots:
            for data in files:
                for text in (SUBJECT, RESULT):
                    self.assertNotIn(text.encode(), data)
                    self.assertNotIn(json.dumps(text)[1:-1].encode(), data)

    def test_unavailable_protection_does_not_block_send_or_create_plaintext(self):
        with patch.dict(sys.modules, {'win32crypt': None}):
            self.check_degraded_storage('protection_error')

    def test_queue_creation_failure_does_not_block_send_or_create_plaintext(self):
        memory.STATE.mkdir(parents=True, exist_ok=True)
        (memory.STATE / 'outbox').write_bytes(b'fixture')
        self.check_degraded_storage('tracking_error')

    def test_unavailable_marker_directory_does_not_disable_a_healthy_queue(self):
        memory.STATE.mkdir(parents=True, exist_ok=True)
        (memory.STATE / 'pending').write_bytes(b'fixture')
        self.original(None)
        memory.log.assert_any_call('submitted', BANK, operation=self.op)
        # Even in this degraded state two long-running jobs must rotate.
        queue = memory.STATE / 'outbox' / BANK
        current = queue / (self.op + '.json')
        now = time.time()
        os.utime(current, (now - 60, now - 60))
        for _ in range(2):
            op = str(uuid.uuid4())
            old = queue / (op + '.json')
            old.write_bytes(current.read_bytes())
            os.utime(old, (now - 120, now - 120))
            self.responses['operations/' + op] = {'status': 'processing', 'operation_id': op,
                                                  'operation_type': 'batch_retain'}
        self.assertEqual(len(self.later('completed', 'first')), 2)
        self.assertIn((BANK, self.status, None), self.later('completed', 'second'))
        self.assertFalse(current.exists())
        self.assertEqual((memory.STATE / 'pending').read_bytes(), b'fixture')

    def test_opt_out_during_status_check_skips_decryption_and_replay(self):
        self.original()

        def opt_out_during_check(bank, endpoint, data=None, timeout=None):
            if endpoint == self.status:
                self.hook.submit('这轮不记。', turn='private')
            return self.request(bank, endpoint, data, timeout)

        with patch('delivery._unseal') as unseal:
            self.hook.request.side_effect = opt_out_during_check
            self.assertEqual(self.later('not_found', 'private'), [(BANK, self.status, None)])
            unseal.assert_not_called()
        self.hook.request.side_effect = self.request
        self.assertEqual(self.later('not_found'), [(BANK, self.status, None), (BANK, 'memories', self.body)])

    def test_opt_out_suspends_recovery_until_a_normal_turn(self):
        self.original()
        self.clock.return_value += 60
        self.hook.submit('这轮不要记录。', turn='private')
        self.hook.submit('继续。', turn='private')
        self.hook.stop(turn='private')
        self.assertFalse(self.calls)
        self.assertEqual(self.later('not_found'), [(BANK, self.status, None), (BANK, 'memories', self.body)])

    def test_unverified_recall_cannot_trigger_recovery(self):
        self.original()
        for code in (401, 403, 404):
            with self.subTest(code=code):
                self.responses[RECALL] = self.reject(code)
                self.assertFalse(self.later('not_found', str(code)))
                self.hook.stop(turn=str(code))
                self.assertEqual(len(self.calls), 1)
        self.responses.pop(RECALL)
        self.assertEqual(self.later('completed'), [(BANK, self.status, None)])

    def test_permanent_write_rejections_are_not_queued(self):
        for code in (401, 403, 404, 422):
            with self.subTest(code=code):
                self.original(code, str(code))
                self.assertFalse(self.later('not_found', 'next-' + str(code)))

    def test_other_project_cannot_read_or_replay_pending_write(self):
        self.original()
        self.clock.return_value += 60
        self.responses[RECALL] = {'results': []}
        with patch.object(memory, 'bank_for', return_value=OTHER):
            self.hook.submit('检查另一张图。', turn='other')
        self.assertEqual([c[:2] for c in self.calls], [(OTHER, RECALL)])
        self.assertNotIn(SUBJECT, str(self.calls))
        self.assertEqual(self.later('not_found'), [(BANK, self.status, None), (BANK, 'memories', self.body)])


if __name__ == '__main__':
    unittest.main()
