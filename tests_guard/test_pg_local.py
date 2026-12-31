"""Offline callback checks. Pass --pg-bin to also exercise disposable PostgreSQL."""
import argparse
import json
from pathlib import Path
import sys
import unittest

from tests_guard import pg_local


def _response(answer, finish='stop'):
    return dict(choices=[dict(message=dict(content=answer), finish_reason=finish)],
                usage=dict(prompt_tokens=48, completion_tokens=21))


def simulated_local(path, payload):
    if path != '/v1/chat/completions' or payload['model'] != 'local-only' or payload['stream']:
        raise AssertionError('Wrong callback request')
    text = payload['messages'][-1]['content']
    if '核对部署记录' in text:
        return _response('2025-02-09 报表 v2 生产环境未部署。\n2025-02-10 报表 v2 生产环境已部署（当前）。')
    record, = [json.loads(line) for line in text.splitlines() if line.startswith('{')]
    if '校验反馈' in text:
        return _response(record['对象'] + ' = ' + record['值'])
    return _response(record.get('值', '待核验'))


class CallbackTests(unittest.TestCase):
    def test_M042_time_order_must_match_status(self):
        from memory_guard.validator import check_candidate
        answer = '2025-02-09 报表 v2 生产未部署。\n2025-02-10 报表 v2 生产已部署（当前）。'
        self.assertFalse(check_candidate('Progress', answer))
        self.assertTrue(check_candidate('Progress', answer.replace('09', '10')))
        self.assertTrue(all(pg_local._history_checks(answer).values()))
        for wrong in (answer.replace('未部署', '已部署'), answer.replace('当前', '历史'),
                      answer.replace('09', '10'), answer.replace('生产', '测试')):
            self.assertFalse(all(pg_local._history_checks(wrong).values()))

    def test_M086_preserve_unedited_answers_and_mark_truncation(self):
        record = dict(requests=[])
        messages = [dict(role='user', content='合成测试')]
        with self.assertRaises(RuntimeError):
            pg_local._request(lambda *args: _response(' 未完成 ', finish='length'), record, 'redraft', messages)
        item, = record['requests']
        self.assertEqual(item['status'], 'incomplete')
        self.assertEqual(item['output'], ' 未完成 ')
        self.assertEqual(item['request']['messages'], messages)
        self.assertEqual(item['usage']['completion_tokens'], 21)

    def test_M017_timeout_never_publishes_exception_details(self):
        record = dict(requests=[])

        def timeout(*args):
            raise TimeoutError('sensitive endpoint')

        with self.assertRaises(RuntimeError):
            pg_local._request(timeout, record, 'after-restore', [])
        self.assertEqual(record['requests'][0]['error'], 'TimeoutError')
        self.assertNotIn('sensitive endpoint', str(record))


if __name__ == '__main__' and '--pg-bin' in sys.argv:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', type=Path, required=True)
    result = pg_local.run(parser.parse_args().pg_bin, simulated_local, simulated=True)
    for row in result['diagnostics']:
        print('# guard-evidence ' + json.dumps(row, ensure_ascii=False))
    sys.exit(0 if result['passed'] else 1)
elif __name__ == '__main__':
    unittest.main()
