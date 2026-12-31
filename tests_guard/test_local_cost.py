"""Synthetic clock and provider only. No downloaded model or server needed."""
from contextlib import contextmanager
import json
import unittest

from tests_guard.local_cost import compare


class CostTest(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.servers = 0
        self.answer = '7'
        self.summary = None
        self.usage = dict(prompt_tokens=10, completion_tokens=2, total_tokens=12,
                          prompt_tokens_details=dict(cached_tokens=3))

    def wait(self, delay):
        self.now += delay

    def generate(self, endpoint, body):
        self.assertEqual(endpoint, '/v1/chat/completions')
        self.assertFalse(body['cache_prompt'])
        self.assertEqual(body['max_tokens'], 128)
        messages = body['messages']
        if len(messages) == 2:
            record = json.loads(messages[-1]['content'])
            text = self.summary or record['对象'] + ' = ' + record['值']
            self.wait(.2)
        else:
            self.assertEqual(messages[-2]['content'], '6')
            self.assertIn('doc-2', messages[-1]['content'])
            text = self.answer
            self.wait(.1)
        return dict(usage=self.usage, choices=[dict(finish_reason='stop', message=dict(content=text))])

    @contextmanager
    def runner(self, binary, model, *, slots):
        self.assertEqual(slots, 1)
        self.servers += 1
        yield self.generate

    def exercise(self):
        return compare(None, None, runner=self.runner, clock=lambda: self.now, wait=self.wait)

    def test_crossed_order_real_dispatch_independent_banks_and_readback(self):
        report = self.exercise()
        self.assertTrue(report['passed'], report)
        self.assertEqual(self.servers, 2)
        rows = report['trials']
        self.assertEqual([r['arm'] for r in rows], list('ABBA'))
        self.assertEqual([r['server'] for r in rows], ['fresh', 'reused'] * 2)
        for r in rows:
            self.assertEqual(r['maintenance']['charged'], 36 if r['arm'] == 'A' else 24)
            self.assertEqual(r['events'][1]['readback']['references'], ['doc-2'])
            self.assertEqual(r['events'][2]['readback']['references'], ['doc-2', 'doc-4'])
            self.assertEqual(r['events'][2]['readback']['content'], 'driver / version = 7')
            self.assertEqual(r['pending'], 0)
        a, b = report['summary']['A'], report['summary']['B']
        self.assertEqual((a['calls'], b['calls']), (8, 6))
        self.assertEqual((a['refresh_calls'], b['refresh_calls']), (6, 4))
        self.assertEqual((a['tokens_per_correct'], b['tokens_per_correct']), (48, 36))
        self.assertEqual(a['tokens'], dict(total=96, cached=24, uncached=56, prompt=80, output=16))
        self.assertEqual(b['correction_sync_ms'], [300, 300])
        self.assertEqual(b['first_ms'], [100, 100])
        self.assertEqual(a['unsynced'], [])
        self.assertEqual([r['state'] for r in b['unsynced']], ['superseded', 'superseded'])
        self.assertAlmostEqual(b['final_sync_ms'][0] - a['final_sync_ms'][0], 5000)

    def test_bad_first_answer_stops_and_keeps_unsynced_attempt(self):
        self.answer = '6'
        report = self.exercise()
        self.assertFalse(report['passed'])
        self.assertEqual(len(report['trials']), 1)
        a = report['summary']['A']
        self.assertEqual(a['first']['denominator'], 1)
        self.assertEqual(a['first']['numerator'], 0)
        self.assertIsNone(a['tokens_per_correct'])
        self.assertEqual(a['tokens']['total'], 24)
        self.assertEqual(a['unsynced'], [dict(batch='AB', at=2, state='pending')])

    def test_bad_summary_stays_pending_and_missing_cache_is_unknown(self):
        self.summary = 'unsupported claim'
        del self.usage['prompt_tokens_details']
        report = self.exercise()
        self.assertFalse(report['passed'])
        self.assertEqual(report['trials'][0]['pending'], 1)
        a = report['summary']['A']
        self.assertEqual(a['unsynced'][0]['state'], 'unverified_text')
        self.assertIsNone(a['tokens']['cached'])
        self.assertIsNone(a['tokens']['uncached'])

    def test_bad_receipt_keeps_budget_reserved_and_no_cost_estimate(self):
        self.usage['total_tokens'] = 1
        report = self.exercise()
        self.assertFalse(report['passed'])
        self.assertEqual(report['trials'][0]['maintenance']['uncertain'], 1)
        self.assertIsNone(report['summary']['A']['tokens']['total'])
