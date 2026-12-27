"""Small stdio bridge. One local MCP session per tool call, no idle workers."""
import json
from pathlib import Path
import re
import sys
from urllib.request import Request
from contextlib import suppress

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from memory import API, CODE_OR_LOG, HTTP, NEW_BANK_NOTICE, bank_for, blocked, missing_bank_error, prose, valid_recall
from note_guard import safe_line, strip_material

ROOT = Path.cwd()
BANK = bank_for(ROOT)
URL = API + '/mcp/' + BANK + '/'
# Static, project-neutral tool metadata from this installation, available even offline.
TOOLS = json.loads((HERE / 'tools.json').read_text(encoding='utf-8'))
SCHEMAS = {t['name']: t['inputSchema'] for t in TOOLS}
assert set(SCHEMAS) == {'get_bank', 'recall', 'reflect', 'retain', 'sync_retain', 'get_operation'}
VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
DOCUMENT_ID = re.compile(r'codex-turn-[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}', re.I)
TYPES = {'string': str, 'integer': int, 'boolean': bool, 'object': dict, 'array': list, 'null': type(None)}


def matches(value, schema):
    # Only the schema constructs in tools.json. Do not treat a boolean as an integer.
    if isinstance(schema, bool):
        return schema
    if 'anyOf' in schema:
        return any(matches(value, option) for option in schema['anyOf'])
    if type(value) is not TYPES[schema['type']] or ('enum' in schema and value not in schema['enum']):
        return False
    if isinstance(value, list):
        return all(matches(item, schema['items']) for item in value)
    if isinstance(value, dict):
        properties = schema.get('properties', {})
        extra = schema.get('additionalProperties', True)
        return (all(key in value for key in schema.get('required', ()))
                and all(matches(v, properties.get(k, extra)) for k, v in value.items()))
    return True


def unsafe(value):
    if isinstance(value, str):
        return blocked(value)
    if isinstance(value, dict):
        return any(unsafe(k) or unsafe(v) for k, v in value.items())
    return isinstance(value, list) and any(unsafe(v) for v in value)


def contains_material(text):
    # A manual call forwards the exact text or fails before opening a session.
    # Apply the hook's prose filters only to free text, never to schema fields.
    return (strip_material(prose(text)) != text or
            any(CODE_OR_LOG.search(line) or not safe_line(line) for line in text.splitlines() if line.strip()))


def send(headers, method, args, number=None):
    data = dict(jsonrpc='2.0', method=method, params=args)
    if number is not None:
        data['id'] = number
    req = Request(URL, json.dumps(data).encode('utf-8'), headers)
    with HTTP.open(req, timeout=155 if method == 'tools/call' else 5) as reply:
        if method == 'initialize' and (session := reply.headers.get('MCP-Session-Id')):
            headers['MCP-Session-Id'] = session
        if number is None:
            return None
        if reply.headers.get_content_type() == 'application/json':
            response = json.load(reply)
        else:
            parts = []
            for line in reply:
                if line.startswith(b'data:'):
                    parts.append(line[5:].strip())
                elif not line.strip() and parts:
                    payload = b'\n'.join(parts)
                    parts.clear()
                    if not payload.strip():  # Empty event at stream startup.
                        continue
                    response = json.loads(payload)
                    if response.get('id') == number:
                        break
            else:
                raise RuntimeError('Missing upstream result')
        if response.get('id') != number or 'error' in response:
            raise RuntimeError('Invalid upstream result')
        return response['result']


def fail(message):
    return {'isError': True, 'content': [{'type': 'text', 'text': message}]}


def bank_result(result):
    profile = result.get('structuredContent')
    if result.get('isError', False) is False and isinstance(profile, dict):
        if profile == {'error': missing_bank_error(BANK)}:
            # The local route is known, but no server profile has been verified.
            # Never substitute the expected ID for the profile's bank_id.
            status = {'exists': False, 'expected_bank_id': BANK, 'message': NEW_BANK_NOTICE}
            return {'isError': False, 'structuredContent': status,
                    'content': [{'type': 'text', 'text': json.dumps(status, ensure_ascii=False)}]}
        if 'error' not in profile and profile.get('bank_id') == BANK:
            return result
        if profile.get('bank_id') and profile['bank_id'] != BANK:
            return fail('返回的库与当前项目不匹配，已停止核验。')
    return fail('未能核实当前项目库。查询结果不足以判断写入状态。')


def valid_recall_result(result):
    if result.get('isError', False) is not False:
        return False
    if 'structuredContent' in result:
        if not valid_recall(result['structuredContent'], BANK):
            return False
        if 'content' not in result:
            return True
        # A client may read either representation. Check the companion text too.
    # Older MCP responses may contain only JSON text. Verify every block
    # before forwarding any of them. An empty content array has no facts.
    content = result.get('content')
    if not isinstance(content, list):
        return False
    for block in content:
        if (not isinstance(block, dict) or block.get('type') != 'text'
                or not isinstance(block.get('text'), str)):
            return False
        try:
            data = json.loads(block['text'])
        except ValueError:
            return False
        if not valid_recall(data, BANK):
            return False
    return True


def tool_result(name, args, result):
    if not isinstance(result, dict):
        return fail('Invalid Hindsight tool result.')
    if name == 'get_bank':
        return bank_result(result)
    data = result.get('structuredContent')
    if isinstance(data, dict) and data.get('bank_id', BANK) != BANK:
        return fail('返回的库与当前项目不匹配，已停止核验。')
    if name == 'recall' and not valid_recall_result(result):
        return fail('召回结果与当前项目或请求状态不符。')
    if name == 'get_operation' and (not isinstance(data, dict) or data.get('operation_id') != args['operation_id']):
        return fail('无法核实返回的操作编号，请检查任务状态。')
    return result


def call(params):
    if not isinstance(params, dict):
        return fail('Expected a tool name and arguments.')
    name, args = params.get('name'), params.get('arguments', {})
    if not isinstance(name, str) or name not in SCHEMAS or not matches(args, SCHEMAS[name]):
        return fail('Only the six current-project Hindsight tools and their declared arguments are supported.')
    if any(not args[k].strip() for k in SCHEMAS[name].get('required', ())):
        return fail('Required text arguments cannot be empty.')
    if name in ('retain', 'sync_retain', 'recall', 'reflect'):
        # Only a recognized top-level document ID may bypass the long-value filter.
        doc = args.get('document_id')
        if doc is not None and not doc.strip():
            return fail('Use a nonempty document ID or omit it.')
        checked = args
        if doc and DOCUMENT_ID.fullmatch(doc):
            checked = {k: v for k, v in args.items() if k != 'document_id'}
        if (len(args.get('content', '')) > 2400 or unsafe(checked)
                or any(contains_material(args[k]) for k in ('content', 'query', 'context') if args.get(k))):
            return fail('Use a short non-sensitive project note or query.')
    try:
        if bank_for(ROOT) != BANK:
            return fail('The project root has changed. Reload this MCP server.')
    except Exception as exc:
        return fail('Cannot verify current project (' + type(exc).__name__ + '). No alternate bank used.')
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
    try:
        hello = send(headers, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                     'clientInfo': {'name': 'codex-project-memory', 'version': '1.0'}}, 1)
        headers['MCP-Protocol-Version'] = hello['protocolVersion']
        send(headers, 'notifications/initialized', {})
        result = send(headers, 'tools/call', {'name': name, 'arguments': args}, 2)
        return tool_result(name, args, result)
    except Exception as exc:
        return fail('Local Hindsight request failed (' + type(exc).__name__ + '). No alternate bank used.')
    finally:
        if headers.get('MCP-Session-Id'):
            with suppress(Exception):
                with HTTP.open(Request(URL, headers=headers, method='DELETE'), timeout=2):
                    pass  # Close this MCP transport session only.


def dispatch(msg):
    method, params = msg.get('method'), msg.get('params') or {}
    if method == 'initialize':
        v = params.get('protocolVersion')
        return {'protocolVersion': v if v in VERSIONS else VERSIONS[0], 'capabilities': {'tools': {}},
                'serverInfo': {'name': 'hindsight-codex', 'version': '1.3'}}
    if method == 'ping':
        return {}
    if method == 'tools/list':
        return {'tools': TOOLS}
    if method == 'tools/call':
        return call(params)
    raise LookupError()


if __name__ == '__main__':
    for line in sys.stdin.buffer:
        out = {'jsonrpc': '2.0', 'id': None}
        try:
            msg = json.loads(line)
            if 'id' not in msg:
                continue
            out['id'] = msg['id']
            out['result'] = dispatch(msg)
        except LookupError:
            out['error'] = {'code': -32601, 'message': 'Method not found'}
        except Exception:
            out['error'] = {'code': -32603, 'message': 'Project memory request failed'}
        print(json.dumps(out, ensure_ascii=True), flush=True)
