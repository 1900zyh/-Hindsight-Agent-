"""Host-only checks. The native CLI probe is explicit in codex_boundary.py."""
from copy import deepcopy
from http.client import HTTPMessage
import json
import unittest
from unittest.mock import Mock, call
from uuid import UUID

from memory_guard.codex_input import CodexThread, prepare_request, receipt, reference, verify_turn
from tests_guard.codex_wire import inspect_request


def message(role, text, **extra):
    return dict(type='message', role=role, content=[dict(type='input_text', text=text)], **extra)


def headers_for(thread, turn):
    headers = HTTPMessage()
    headers['Thread-Id'] = thread
    headers['Session-Id'] = thread
    headers['X-Codex-Turn-Metadata'] = json.dumps(dict(thread_id=thread, session_id=thread,
                                                     turn_id=turn, root_turn_id=turn))
    return headers


class CodexThreadTest(unittest.TestCase):
    thread, turn, other, next_turn = (str(UUID(int=i)) for i in range(1, 5))
    cwd, prompt, binding = 'fixture/project', '当前版本？', receipt('project')

    def setUp(self):
        self.host = CodexThread(self.cwd, self.binding)
        self.hook = dict(thread=self.thread, turn=self.turn, binding=self.binding,
                         cwdDigest=receipt(self.cwd), promptDigest=receipt(self.prompt))
        self.read = Mock(return_value='verified')

    def begin(self):
        marker = self.host.begin(self.prompt)
        return dict(store=False, input=[message('user', self.prompt), message('developer', marker)])

    def prepare(self, body, **changes):
        hook = dict(self.hook, **changes)
        return self.host.prepare(body, headers_for(hook['thread'], hook['turn']), hook, self.read)

    def test_native_headers_must_be_unique_and_match_hook(self):
        valid = headers_for(self.thread, self.turn)
        verify_turn(valid, thread=self.thread, turn=self.turn)
        for name, value in valid.items():
            for replacement in (None, value, self.other):
                with self.subTest(name=name, replacement=replacement):
                    headers = headers_for(self.thread, self.turn)
                    if replacement != value:
                        del headers[name]
                    if replacement is not None:
                        headers[name.lower()] = replacement
                    with self.assertRaises(ValueError):
                        verify_turn(headers, thread=self.thread, turn=self.turn)
        name = 'x-codex-turn-metadata'
        fields = json.loads(valid[name])
        for key in fields:
            missing = dict(fields)
            del missing[key]
            duplicate = valid[name][:-1] + ', ' + json.dumps(key) + ': ' + json.dumps(fields[key]) + '}'
            for raw in (json.dumps(missing), json.dumps(dict(fields, **{key: self.other})), duplicate):
                with self.subTest(field=key, raw=raw), self.assertRaises(ValueError):
                    headers = headers_for(self.thread, self.turn)
                    headers.replace_header(name, raw)
                    verify_turn(headers, thread=self.thread, turn=self.turn)

    def test_mismatched_headers_cannot_establish_the_initial_thread(self):
        body = self.begin()
        for headers in (headers_for(self.other, self.turn), headers_for(self.thread, self.next_turn)):
            with self.assertRaises(ValueError):
                self.host.prepare(body, headers, self.hook, self.read)
        self.assertIsNone(self.host.thread)
        self.read.assert_not_called()

    def test_M017_resume_rejects_other_thread_scope_and_replayed_turn_before_read(self):
        first = self.begin()
        self.prepare(first)
        self.assertEqual(self.host.thread, self.thread)
        self.host.finish()
        self.read.reset_mock()
        current = self.begin()  # Deliberately submit the same question again.
        for change in (dict(thread=self.other), dict(binding=receipt('new project')),
                       dict(cwdDigest=receipt('elsewhere')), dict(promptDigest=receipt('other'))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.prepare(current, turn=self.next_turn, **change)
        with self.assertRaises(ValueError):
            self.prepare(current)  # Previous turn ID paired with the new marker.
        with self.assertRaises(ValueError):
            self.prepare(first, turn=self.next_turn)  # Previous marker paired with the new turn ID.
        self.read.assert_not_called()
        self.prepare(current, turn=self.next_turn)
        self.read.assert_called_once_with(self.prompt, self.binding)

    def test_M017_same_turn_retries_refresh_evidence_and_cannot_switch_turn(self):
        body = self.begin()
        self.read.side_effect = ['6', '7']
        for expected in ('6', '7'):
            prepared = self.prepare(body)
            self.assertEqual(prepared['input'], [message('user', self.prompt), message('developer', expected)])
        with self.assertRaises(ValueError):
            self.prepare(body, turn=self.next_turn)
        self.assertEqual(self.read.call_args_list, [call(self.prompt, self.binding)] * 2)

    def test_finish_during_read_prevents_delivery_and_late_retries(self):
        body = self.begin()
        forward = Mock()

        def interrupted(prompt, binding):
            self.host.finish()
            return 'late result'

        self.read.side_effect = interrupted
        for _ in range(2):
            with self.assertRaises(ValueError):
                forward(self.prepare(body))
        self.read.assert_called_once_with(self.prompt, self.binding)
        forward.assert_not_called()


class CodexInputTest(unittest.TestCase):
    def setUp(self):
        self.owner = 'a' * 32
        self.old = reference(self.owner, 'b' * 32)
        self.current = reference(self.owner, 'c' * 32)
        self.prompt = message('user', 'current question')
        self.marker = message('developer', self.current)
        self.read = Mock(return_value='verified')

    def prepare(self, items, *, legacy=None, **settings):
        body = dict(dict(input=items, store=False), **settings)
        return prepare_request(body, owner=self.owner, nonce='c' * 32, prompt='current question',
                               read=self.read, legacy=legacy)

    def test_preserve_other_messages_and_recheck_each_dispatch(self):
        unrelated = [message('user', self.old), message('assistant', self.old),
                     message('developer', 'quote ' + self.old),
                     message('developer', reference('d' * 32, 'e' * 32)),
                     message('developer', 'Guard notes: driver / version = 6')]
        tools = [dict(type='function_call', name='tick'), dict(type='function_call_output', output=self.old)]
        original = unrelated + [message('developer', self.old), self.prompt, self.marker] + tools
        snapshot = deepcopy(original)
        self.read.side_effect = ['verified', 'changed', None, TimeoutError()]
        for evidence in ('verified', 'changed', None):
            result = self.prepare(original, model='fixture')
            injected = [message('developer', evidence)] if evidence else []
            self.assertEqual(result, dict(model='fixture', store=False,
                                          input=unrelated + [self.prompt] + injected + tools))
        with self.assertRaises(TimeoutError):
            self.prepare(original)
        self.assertEqual(original, snapshot)
        self.assertEqual(self.read.call_count, 4)
        self.read.assert_called_with('current question')

    def test_only_exact_attested_legacy_message_is_retired(self):
        owned = message('developer', 'old', id='msg_owned')
        same = message('developer', 'old', id='msg_unrelated')
        legacy = {'msg_owned': receipt('old')}
        turn = [same, self.prompt, self.marker]
        self.assertEqual(self.prepare([owned] + turn, legacy=legacy)['input'],
                         [same, self.prompt, message('developer', 'verified')])
        for invalid in ([], [owned, owned], [dict(owned, role='user')], [message('developer', 'bad', id='msg_owned')]):
            with self.assertRaises(ValueError):
                self.prepare(invalid + turn, legacy=legacy)
        self.read.assert_called_once()

    def test_reject_unknown_current_turn_or_corrupt_own_references_before_read(self):
        turn = [self.prompt, self.marker]
        malformed = message('developer', self.old[:-1])
        mixed = dict(self.marker, content=self.marker['content'] + self.prompt['content'])
        for invalid in ([], [self.prompt], [self.marker], [message('user', 'other'), self.marker],
                        turn + [self.marker], turn + [self.prompt], turn + [message('developer', self.old)],
                        [malformed] + turn, [self.prompt, mixed], [dict(type='item_reference')] + turn,
                        [dict(type='compaction')] + turn, turn + [dict(role='user', content='other')],
                        turn + [dict(message('user', 'other'), type='other')]):
            with self.assertRaises(ValueError):
                self.prepare(invalid)
        for settings in (dict(previous_response_id='old'), dict(conversation='old'), dict(store=True)):
            with self.assertRaises(ValueError):
                self.prepare(turn, **settings)
        self.read.assert_not_called()

    def test_M017_no_retirement_without_a_real_legacy_id(self):
        with self.assertRaises(ValueError):
            self.prepare([message('developer', 'old'), self.prompt, self.marker], legacy={None: receipt('old')})
        self.read.assert_not_called()

    def test_M017_correct_value_requires_matching_source_and_revision(self):
        row = dict(对象='driver / version', 值='7', 状态='已核验', 依据=['wire-correction'], 修订='wire-1', 更正=True)
        for wrong in (dict(依据=['wire-original']), dict(修订='wire-0'), dict(更正=False)):
            with self.assertRaisesRegex(ValueError, 'evidence mismatch'):
                inspect_request([message('developer', json.dumps(dict(row, **wrong)))], [('developer', '7')])
        del row['值']
        row['状态'] = '待核验'
        with self.assertRaisesRegex(ValueError, 'unverified evidence'):
            inspect_request([message('developer', json.dumps(row))], [('developer', 'unknown')])
