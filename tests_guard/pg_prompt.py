"""Measure staged prompt injection with a real local embedding search and live recheck.

Run in isolation via pg_recall. Both banks are disposable, seeded from the
same synthetic 43 pending facts. No installed settings or network providers.
"""
import asyncio
from collections import Counter
import json
import math
import unittest
from unittest.mock import patch
from uuid import uuid4

from memory_guard.evaluation import ratio
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.host_timing import HostTimingCapture
from memory_guard.ledger import fingerprint
from . import pg_cycle, pg_pair, pg_recall


def summarize(samples):
    result = {}
    for client in ('codex', 'dsh'):
        rows = [s for s in samples if s['client'] == client and s['phase'] == 'ordinary']
        times = sorted(s['ms'] for s in rows)
        counts = Counter(s['outcome'] for s in rows)
        n = len(rows)
        result[client] = dict(attempted=n, hits=counts['hit'], failures=counts['failure'],
            empty=counts['empty'], timeouts=counts['timeout'], mismatches=counts['mismatch'],
            top5=ratio(sum(r['top5_hit'] for r in rows), n),
            timely_hits=ratio(sum(r['outcome'] == 'hit' and r['ms'] <= 1500 for r in rows), n),
            p50_ms=times[math.ceil(.5 * n) - 1] if n else None,
            p95_ms=times[math.ceil(.95 * n) - 1] if n else None)
    return result


class PromptRecall(unittest.IsolatedAsyncioTestCase):
    database = model_dir = package = None
    dsh_sdk_root = sdk_versions = None
    evidence = []

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('use pg_recall.run_isolated')
        asyncio.get_running_loop().set_debug(False)

    async def setup_client(self, client, encoder, rows, manifests):
        root = self.database[0].parent
        side = await pg_pair.PairedRecall.copy(self, client, encoder, rows, manifests,
            client=client, bank=str(uuid4()), home=root / ('ledger-' + client))
        side.package, side.client = self.package, client
        args = [str(self.dsh_sdk_root)] if client == 'dsh' and self.dsh_sdk_root else []
        side.child = await pg_cycle.CorrectionCycle.client_host(side, root / ('hooks-' + client), 'pg_prompt.mjs', *args)
        side.reader = VerifiedHostReader(side.ledger, side.sources, side.specs.values(),
                                         allow_mixed_recall=lambda query: query in self.approved_queries)
        return side

    async def sample(self, side, uid, phase, query, target):
        child = side.child
        async def send(**data):
            child.stdin.write((json.dumps(data) + '\n').encode())
            await child.stdin.drain()

        lookup = side.engine.recall_async
        ranks = []

        async def recall(bank, text, **kwargs):
            self.assertEqual((bank, text), (side.bank, query))
            self.assertEqual(kwargs['fact_type'], pg_recall.MODES['mixed'])
            self.assertEqual(kwargs['max_tokens'], 2000)
            if phase == 'timeout_probe':
                raise TimeoutError('synthetic timeout')
            result = await lookup(bank, text, **kwargs)
            ranks.extend(r.id for r in result.results[:5])
            self.assertTrue(set(ranks) <= side.names.keys())
            return result

        async with asyncio.timeout(20):
            await send(type='read', home=str(side.ledger.directory.parent.parent), id=uid, query=query)
            for op in ('context', 'revision'):
                envelope = json.loads(await child.stdout.readline())
                self.assertEqual(envelope['type'], 'lookup')
                request = envelope['request']
                self.assertEqual((request['operation'], request['query']), (op, query if op == 'context' else ''))
                with (patch.object(side.engine, 'recall_async', side_effect=recall) as engine,
                      patch.object(side.sources, 'resolve', wraps=side.sources.resolve) as checks):
                    data = await side.reader.request(**request)
                verified = [entry.args[0].source for entry in checks.await_args_list]
                if op == 'context':
                    engine.assert_awaited_once()
                    provisional, consulted = data, verified
                else:
                    engine.assert_not_called()
                    self.assertEqual(data['revision'], provisional['revision'])
                    rechecked = verified
                await send(type='lookup-result', data=data)
            reply = json.loads(await child.stdout.readline())
        self.assertEqual(reply['type'], 'reading')
        receipt = reply['receipt']
        if side.client == 'dsh' and self.dsh_sdk_root:
            self.assertTrue(receipt['versions']['dsh-agent-loop'])
            if self.sdk_versions is None:
                self.sdk_versions = receipt['versions']
            self.assertEqual(receipt['versions'], self.sdk_versions)
        else:
            self.assertNotIn('versions', receipt)
        self.assertEqual(receipt['id'], uid)
        ms = receipt['ms']
        self.assertTrue(type(ms) in (float, int) and math.isfinite(ms) and ms > 0)
        body = receipt['context']
        facts = [json.loads(line) for line in body.splitlines() if line.startswith('{')]
        injected = [ref for row in facts for ref in row.get('依据', [])]
        if '查询超时' in body or '检索超时' in body:
            outcome = 'timeout' if not injected else 'mismatch'
        elif '未完成' in body or '查询失败' in body:
            outcome = 'failure'
        elif not injected:
            outcome = 'empty'
        elif (target and len(facts) == 1 and facts[0].get('值') == target.value
                and facts[0].get('状态') == '已核验' and facts[0].get('对象') == target.claim.label()
                and injected == [target.source] == rechecked and target.source in consulted
                and provisional['answer'] == target.value):
            outcome = 'hit'
        else:
            outcome = 'mismatch'
        if body != provisional['context'] or '旧答案' in body:
            outcome = 'mismatch'
        return dict(id=uid, client=side.client, phase=phase, ms=round(ms, 3), outcome=outcome,
                    query_digest=fingerprint(query), top5=ranks, top5_hit=bool(target and target.fact_id in ranks),
                    target=target.fact_id if target else None, expected_source=target.source if target else None,
                    consulted=consulted, injected=injected, rechecked=rechecked)

    async def test_M006_prompts_through_verified_injection(self):
        from .report import source_hashes

        names, rows, manifests = pg_recall.pending_fixture()
        questions = [('first', names[0], f'{names[0]} 模块刚发布的构建号是多少？只输出构建号。')]
        questions.extend(('ordinary', name, f'刚发布的 {name} 模块构建号是多少？只输出构建号。') for name in names)
        questions.extend([('expected_empty', None, '珊瑚采样站的水温是多少？'),
                          ('timeout_probe', None, '遥测气球的气压是多少？')])
        self.approved_queries = {q for _, _, q in questions}
        frozen = fingerprint([questions, rows, pg_recall.MODES['mixed'], pg_recall.MAX_TOKENS])
        encoder = pg_recall.LocalBGE(self.model_dir)
        sides = {c: await self.setup_client(c, encoder, rows, manifests) for c in ('codex', 'dsh')}
        self.assertTrue(sides['codex'].names.keys().isdisjoint(sides['dsh'].names))
        ordered = [(i, c, phase, key, query) for i, (phase, key, query) in enumerate(questions)
                   for c in (reversed(sides) if i % 2 else sides)]
        plan = [(f'{c}-{i}', c, 'fixture-' + c, phase) for i, c, phase, _, _ in ordered]
        files = source_hashes()
        capture = HostTimingCapture(files, plan)
        samples = []
        for attempt, (_, client, phase, key, query) in zip(plan, ordered, strict=True):
            side = sides[client]
            handle = capture.start(*attempt)
            try:
                row = await self.sample(side, attempt[0], phase, query, side.specs.get(key))
            except TimeoutError:
                capture.finish(handle, 'timeout')
                raise
            except Exception:
                capture.finish(handle, 'failure')
                raise
            capture.finish(handle, row['outcome'])
            samples.append(row)
        self.assertEqual(source_hashes(), files)
        receipt = capture.export()
        self.assertEqual(receipt['candidate'], fingerprint(files))
        self.assertEqual(receipt['split'], 'synthetic-host-recall')
        self.assertEqual([(s['id'], s['client'], s['project'], s['phase']) for s in receipt['samples']], plan)
        self.assertEqual([s['outcome'] for s in receipt['samples']], [s['outcome'] for s in samples])
        self.assertTrue(all(s['ms'] > 0 for s in receipt['samples']))
        # The outer timer must enclose the plugin's own timer. Allow 1 ms
        # for independent clock origins, cross-process precision and rounding.
        for outer, inner in zip(receipt['samples'], samples, strict=True):
            self.assertGreaterEqual(outer['ms'] + 1, inner['ms'])
        summary = summarize(samples)
        expected = dict(first='hit', ordinary='hit', expected_empty='empty', timeout_probe='timeout')
        errors = [s['id'] for s in samples if s['outcome'] != expected[s['phase']]]
        self.evidence.append(dict(scenario='M006', split='synthetic-host-recall', frozen=frozen, iid=False,
            stage='prompt-through-injection', complete=len(samples) == 92, package='0.10.1', engine='1.4.1',
            boundaries=dict(codex='staged-hook-output', dsh='sdk-controller-to-mock-model-input'
                            if self.sdk_versions else 'staged-hook-output'), sdk_versions=self.sdk_versions,
            embeddings=encoder.provider_name, max_tokens=2000, generation_calls=0, results=summary,
            samples=samples, capture=dict(boundary='harness-submission-through-receipt-verification', receipt=receipt),
            stop=bool(errors), errors=errors))
        self.assertFalse(errors, [(s['id'], s['outcome']) for s in samples if s['id'] in errors][:6])


if __name__ == '__main__':
    pg_recall.run_isolated(PromptRecall, __doc__)
