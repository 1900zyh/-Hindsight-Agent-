"""Offline tests for the Codex project bridge. No live routing, sessions or banks."""
from http.client import HTTPMessage
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


BANK = 'codex-demo-' + '1' * 20
OTHER = 'codex-demo-' + '2' * 20
MISSING = {'error': f"Bank '{BANK}' not found"}
HERE = Path(__file__).resolve().parent

# The bridge resolves its project and binds its HTTP client at import time.
with patch.object(sys, 'path', [str(HERE), *sys.path]), patch.dict(sys.modules):
    sys.modules.pop('memory', None)
    sys.modules.pop('project_mcp', None)
    import memory
    with patch.object(memory, 'bank_for', return_value=BANK), patch.object(memory, 'HTTP'):
        import project_mcp as bridge


class ProjectBankTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(memory, 'HTTP', bridge.HTTP))
        self.route = self.enterContext(patch.object(bridge, 'bank_for', return_value=BANK))
        self.send = self.enterContext(patch.object(bridge, 'send'))
        self.addCleanup(bridge.HTTP.open.assert_not_called)

    def get_bank(self, reply):
        self.send.reset_mock()
        self.send.side_effect = [{'protocolVersion': '2025-06-18'}, None, reply]
        result = bridge.call({'name': 'get_bank', 'arguments': {}})
        calls = self.send.call_args_list
        self.assertEqual([c.args[1] for c in calls],
                         ['initialize', 'notifications/initialized', 'tools/call'])
        self.assertEqual(calls[-1].args[2], {'name': 'get_bank', 'arguments': {}})
        return result

    def test_missing_is_a_read_only_status(self):
        for flags in ({}, {'isError': False}):
            with self.subTest(flags=flags):
                result = self.get_bank({'structuredContent': MISSING, **flags})
                self.assertIs(result.get('isError', False), False)
                data = result['structuredContent']
                self.assertIs(data['exists'], False)
                self.assertEqual(data['expected_bank_id'], BANK)
                self.assertNotIn('bank_id', data)
                self.assertRegex(result['content'][0]['text'], r'首次|第一次')

    def test_existing_profile_preserved(self):
        profile = {'bank_id': BANK, 'name': 'Demo', 'mission': '', 'disposition': {}}
        reply = {'isError': False, 'structuredContent': profile}
        self.assertEqual(self.get_bank(reply), reply)

    def test_unverified_responses_fail_closed(self):
        for reply in (
            {'structuredContent': {'bank_id': OTHER}},
            {'structuredContent': {'error': f"Bank '{OTHER}' not found"}},
            {'structuredContent': {'error': 'Not Found'}},
            {'structuredContent': {'error': 'Service unavailable'}},
            {'structuredContent': {**MISSING, 'bank_id': BANK}},
            {'structuredContent': {**MISSING, 'extra': True}},
            {'isError': True, 'structuredContent': {'bank_id': BANK}},
            {'isError': True, 'structuredContent': MISSING},
            {'isError': None, 'structuredContent': MISSING},
            {'content': [{'type': 'text', 'text': MISSING['error']}]},
            {'structuredContent': None}, {}, None,
            HTTPError('http://example.invalid/', 404, 'Not Found', {}, None),
            TimeoutError(), RuntimeError('Invalid upstream result'),
        ):
            with self.subTest(reply=reply):
                result = self.get_bank(reply)
                self.assertIs(result.get('isError'), True)
                self.assertNotIn('structuredContent', result)
                self.assertNotIn(OTHER, str(result))

    def test_no_project_override_or_rerouting(self):
        tools = bridge.dispatch({'method': 'tools/list'})['tools']
        self.assertCountEqual([t['name'] for t in tools],
                              ['get_bank', 'recall', 'reflect', 'retain', 'sync_retain', 'get_operation'])
        for tool in tools:
            name, schema = tool['name'], tool['inputSchema']
            args = {key: prop['default'] for key, prop in schema['properties'].items() if 'default' in prop}
            args.update({key: 'example' for key in schema.get('required', ())})
            with self.subTest(name=name):
                self.assertTrue(bridge.matches(args, schema))
                for key in ('bank_id', 'bank'):
                    self.assertTrue(bridge.call({'name': name, 'arguments': {**args, key: OTHER}})['isError'])
        self.route.return_value = OTHER
        self.assertTrue(bridge.call({'name': 'get_bank'})['isError'])
        self.send.assert_not_called()

    def test_required_arguments_are_nonempty_strings(self):
        for name, field in [('retain', 'content'), ('sync_retain', 'content'), ('recall', 'query'),
                            ('reflect', 'query'), ('get_operation', 'operation_id')]:
            for args in [{}, {field: None}, {field: []}, {field: '  '}, {field: 1}]:
                with self.subTest(name=name, args=args):
                    self.assertTrue(bridge.call({'name': name, 'arguments': args})['isError'])
        for params in (None, ['get_bank'], {'name': []}, {'name': 'get_bank', 'arguments': []},
                       {'name': 'get_bank', 'arguments': None}, {'name': 'get_bank', 'arguments': False}):
            with self.subTest(params=params):
                self.assertTrue(bridge.dispatch({'method': 'tools/call', 'params': params})['isError'])
        self.send.assert_not_called()

    def test_invalid_optional_arguments_rejected_before_session(self):
        for name, args in [('recall', {'query': '进度', 'max_tokens': True}),
                           ('reflect', {'query': '进度', 'include_trace': 1}),
                           ('recall', {'query': '进度', 'tags_match': 'other'}),
                           ('retain', {'content': '完成排版', 'tags': [None]}),
                           ('retain', {'content': '完成排版', 'document_id': '  '}),
                           ('retain', {'content': '完成排版', 'metadata': {'topic': 1}}),
                           ('sync_retain', {'content': '完成排版', 'observation_scopes': ['test']})]:
            with self.subTest(name=name, args=args):
                self.assertTrue(bridge.call({'name': name, 'arguments': args})['isError'])
        self.send.assert_not_called()

    def test_valid_arguments_are_forwarded_unchanged(self):
        uid = '41234567-89ab-41cd-8888-abcdef123456'
        turn = 'codex-turn-' + 'a1' * 16
        for name, args in [('retain', {'content': '完成排版', 'document_id': uid, 'tags': None}),
                           ('sync_retain', {'content': '完成排版', 'document_id': turn,
                                            'observation_scopes': [['theme']]}),
                           ('retain', {'content': '完成排版', 'document_id': None, 'metadata': {'k': 'v'}}),
                           ('retain', {'content': '支持密码登录和验证码登录。\r\n\r\n保留 Git 提交历史。',
                                       'context': 'decisions', 'timestamp': '2024-01-15T10:30:00Z'}),
                           ('recall', {'query': '排版', 'max_tokens': 150, 'include_chunks': False}),
                           ('recall', {'query': 'git status 是什么意思？\n请说明原因。'}),
                           ('reflect', {'query': 'How does authentication work?', 'context': '配置文件怎么改？'}),
                           ('reflect', {'query': '排版', 'response_schema': {'type': 'object'}}),
                           ('get_operation', {'operation_id': uid})]:
            with self.subTest(name=name):
                request = {'name': name, 'arguments': args}
                reply = {'isError': False, 'content': []}
                if name == 'get_operation':
                    reply['structuredContent'] = {'operation_id': uid, 'status': 'completed'}
                self.send.side_effect = [{'protocolVersion': '2025-06-18'}, None, reply]
                self.assertEqual(bridge.call(request), reply)
                self.assertEqual(self.send.call_args.args[2], request)

    def test_reject_pasted_material_and_personal_values_before_opening_a_session(self):
        for name, args in [('retain', {'content': '已完成。\n工具输出如下\n样例花园。'}),
                           ('sync_retain', {'content': 'User: example\nAssistant: example'}),
                           ('retain', {'content': '以后用中文。', 'context': '姓名：样例花园'}),
                           ('recall', {'query': '校对标题。\nGet-ChildItem -Force'}),
                           ('recall', {'query': 'def make_note():\n    return None'}),
                           ('reflect', {'query': '检查状态', 'context': 'stdout:\nexample'}),
                           ('reflect', {'query': '安全检查\n~~~\nsample\n~~~'})]:
            with self.subTest(name=name, args=args):
                self.assertIs(bridge.call({'name': name, 'arguments': args})['isError'], True)
        self.send.assert_not_called()

    def test_ordinary_english_requests_and_questions_are_not_code(self):
        for text in ('Select an auth method.', 'Function call argument rules?',
                     'Private browsing supported?', 'Return the summary in Chinese.'):
            with self.subTest(text=text):
                request = {'name': 'recall', 'arguments': {'query': text}}
                reply = {'content': [], 'structuredContent': {'results': []}}
                self.send.side_effect = [{'protocolVersion': '2025-06-18'}, None, reply]
                self.assertEqual(bridge.call(request), reply)
                self.assertEqual(self.send.call_args.args[2], request)

    def test_mismatched_bank_is_not_forwarded_by_any_tool(self):
        for name, args in [('retain', {'content': '完成排版'}), ('sync_retain', {'content': '完成排版'}),
                           ('recall', {'query': '排版'}), ('reflect', {'query': '排版'}),
                           ('get_operation', {'operation_id': 'first'})]:
            with self.subTest(name=name):
                reply = {'structuredContent': {'bank_id': OTHER, 'operation_id': 'first'},
                         'content': [{'type': 'text', 'text': OTHER}]}
                self.send.side_effect = [{'protocolVersion': '2025-06-18'}, None, reply]
                result = bridge.call({'name': name, 'arguments': args})
                self.assertIs(result['isError'], True)
                self.assertNotIn(OTHER, str(result))

    def test_mismatched_individual_result_is_not_forwarded(self):
        req = {'name': 'recall', 'arguments': {'query': '测试进展'}}
        payload = {'bank_id': BANK, 'results': [{'text': '模拟内容', 'bank_id': OTHER}]}
        self.send.side_effect = [{'protocolVersion': '2025-06-18'}, None, {'structuredContent': payload}]
        result = bridge.call(req)
        self.assertTrue(result['isError'])
        self.assertNotIn('模拟内容', str(result))

    def recall(self, reply):
        self.send.side_effect = [{'protocolVersion': '2025-06-18'}, None, reply]
        return bridge.call({'name': 'recall', 'arguments': {'query': '测试进展'}})

    def test_recall_accepts_structured_and_legacy_json_results(self):
        data = {'results': [{'text': '模拟进度', 'metadata': {'bank_id': 'label'}}]}
        text = {'type': 'text', 'text': json.dumps(data, ensure_ascii=False)}
        for reply in ({'content': []}, {'structuredContent': {'results': []}},
                      {'structuredContent': data, 'content': [text]}, {'content': [text]},
                      {'isError': False, 'content': [text, text]}):
            with self.subTest(reply=reply):
                self.assertEqual(self.recall(reply), reply)

    def test_valid_structured_result_cannot_mask_a_foreign_text_block(self):
        bad = {'results': [{'text': '无关内容', 'bank_id': OTHER}]}
        block = {'type': 'text', 'text': json.dumps(bad, ensure_ascii=False)}
        result = self.recall({'structuredContent': {'results': []}, 'content': [block]})
        self.assertTrue(result['isError'])
        self.assertNotIn('无关内容', str(result))

    def test_unverified_structured_recall_never_falls_back_to_text(self):
        valid_text = {'type': 'text', 'text': json.dumps({'results': []})}
        for data in (None, [], [{'bank_id': OTHER}], {}, {'success': False}, {'error': 'offline'},
                     {'results': None}, {'results': [], 'success': False}, {'results': [], 'isError': True}):
            with self.subTest(data=data):
                result = self.recall({'structuredContent': data, 'content': [valid_text]})
                self.assertIs(result['isError'], True)
                self.assertNotIn('structuredContent', result)
                self.assertNotIn(OTHER, str(result))

    def test_unverified_text_recall_never_forwards_partial_results(self):
        valid_text = {'type': 'text', 'text': json.dumps({'results': [{'text': 'sample fact'}]})}
        for invalid in (None, [], {}, {'type': 'image'}, {'type': 'text', 'text': 7},
                        {'type': 'text', 'text': 'not JSON'}, {'type': 'text', 'text': 'null'},
                        {'type': 'text', 'text': json.dumps({'bank_id': OTHER, 'results': []})},
                        {'type': 'text', 'text': json.dumps({'results': [{'bank_id': OTHER}]})}):
            with self.subTest(block=invalid):
                result = self.recall({'content': [valid_text, invalid]})
                self.assertIs(result['isError'], True)
                self.assertNotIn(OTHER, str(result))
                self.assertNotIn('sample fact', str(result))
        for reply in ({}, {'content': None}, {'content': ''}, {'isError': True, 'content': [valid_text]}):
            with self.subTest(reply=reply):
                result = self.recall(reply)
                self.assertIs(result['isError'], True)
                self.assertNotIn('sample fact', str(result))

    def test_registry_failure_prevents_upstream_call(self):
        self.route.side_effect = ValueError('unavailable')
        self.assertTrue(bridge.call({'name': 'get_bank'})['isError'])
        self.send.assert_not_called()

    def test_operation_requires_matching_id_even_if_bank_is_omitted(self):
        request = {'name': 'get_operation', 'arguments': {'operation_id': 'first'}}
        for data in ({'operation_id': 'other'}, {'bank_id': BANK}, {}, None, []):
            with self.subTest(data=data):
                self.send.side_effect = [{'protocolVersion': '2025-06-18'}, None, {'structuredContent': data}]
                result = bridge.call(request)
                self.assertIs(result['isError'], True)
                self.assertNotIn('structuredContent', result)

    def test_id_exemption_is_exact_and_scoped_to_the_document_id(self):
        turn = 'codex-turn-' + 'ab' * 16
        for extra in ({'document_id': 'Q' * 48}, {'document_id': turn + 'a'},
                      {'document_id': turn, 'content': turn}, {'document_id': turn, 'tags': ['X' * 40]},
                      {'document_id': turn, 'metadata': {'document_id': turn}}):
            with self.subTest(extra=extra):
                args = {'content': '完成排版', **extra}
                self.assertTrue(bridge.call({'name': 'retain', 'arguments': args})['isError'])
        self.send.assert_not_called()


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(bridge, 'bank_for', return_value=BANK))
        self.open = self.enterContext(patch.object(bridge.HTTP, 'open'))
        self.profile = {'structuredContent': {'bank_id': BANK}}

    @staticmethod
    def response(number, result, *, session=None, events=False):
        data = json.dumps({'jsonrpc': '2.0', 'id': number, 'result': result}).encode()
        if events:
            data = (b'id: start\ndata:\n\n: ping\n\n'
                    b'data: {"jsonrpc":"2.0","method":"notifications/progress"}\n\n'
                    b'data: ' + data + b'\n\n')
        reply = io.BytesIO(data)
        reply.headers = HTTPMessage()
        reply.headers['Content-Type'] = 'text/event-stream' if events else 'application/json'
        if session:
            reply.headers['MCP-Session-Id'] = session
        return reply

    def test_client_versions_and_offline_tools(self):
        for version in ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05', 'unknown'):
            response = bridge.dispatch({'method': 'initialize', 'params': {'protocolVersion': version}})
            self.assertEqual(response['protocolVersion'], version if version != 'unknown' else '2025-11-25')
            self.assertEqual(response['serverInfo']['version'], '1.3')
        self.assertEqual(len(bridge.dispatch({'method': 'tools/list'})['tools']), 6)
        self.open.assert_not_called()

    def test_stateless_json_omits_session_header_and_delete(self):
        self.open.side_effect = [self.response(1, {'protocolVersion': '2025-06-18'}), io.BytesIO(),
                                 self.response(2, self.profile)]
        self.assertEqual(bridge.call({'name': 'get_bank'}), self.profile)
        requests = [c.args[0] for c in self.open.call_args_list]
        self.assertEqual([json.loads(r.data)['method'] for r in requests],
                         ['initialize', 'notifications/initialized', 'tools/call'])
        for req in requests:
            self.assertFalse(req.has_header('Mcp-session-id'))
            self.assertEqual(req.full_url, bridge.API + '/mcp/' + BANK + '/')

    def test_stream_ignores_empty_events_and_closes_session_even_on_failure(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                self.open.reset_mock()
                self.open.side_effect = [self.response(1, {'protocolVersion': '2025-06-18'}, session='demo'),
                                         io.BytesIO(), TimeoutError() if failure else
                                         self.response(2, self.profile, events=True), io.BytesIO()]
                result = bridge.call({'name': 'get_bank'})
                if failure:
                    self.assertIs(result['isError'], True)
                else:
                    self.assertEqual(result, self.profile)
                requests = [c.args[0] for c in self.open.call_args_list]
                self.assertEqual([r.get_method() for r in requests], ['POST', 'POST', 'POST', 'DELETE'])
                for req in requests[1:]:
                    self.assertEqual(req.get_header('Mcp-session-id'), 'demo')
                    self.assertEqual(req.get_header('Mcp-protocol-version'), '2025-06-18')


if __name__ == '__main__':
    unittest.main()
