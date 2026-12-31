"""Host-only checks. The native CLI probe is explicit in codex_boundary.py."""
from copy import deepcopy
import json
import unittest
from unittest.mock import Mock

from memory_guard.codex_input import prepare_request, receipt, reference
from tests_guard.codex_wire import inspect_request


def message(role, text, **extra):
    return dict(type='message', role=role, content=[dict(type='input_text', text=text)], **extra)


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
