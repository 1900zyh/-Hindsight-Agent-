"""M006. Alternate two recall policies across independent synthetic DSH copies.

Each copy has its own PostgreSQL database, bank, read-only engine pool and
SQLite evidence ledger. Only the temporary server and local BGE CPU encoder
are shared. Extraction is bypassed by seeding the same synthetic world facts.
The host answers from verified sources without a generative model or a key.
"""
import asyncio
from collections import Counter
import json
from math import ceil
from time import perf_counter
import unittest

from memory_guard.delivery import deliver
from memory_guard.evaluation import ratio
from memory_guard.ledger import fingerprint
from memory_guard.reader import stream_verified
from memory_guard.retrieval import Hit, RecallGate
from . import pg_recall


def _summary(rows):
    n = len(rows)
    stages = Counter(r['failure'] for r in rows)
    slots = sum(len(r['raw_top5_ids']) for r in rows)

    def p95(field):
        times = sorted(r[field] for r in rows if r[field] is not None)
        return times[ceil(.95 * len(times)) - 1] if times else None

    return dict(samples=n, top5=ratio(sum(r['hit'] for r in rows), n),
                injected=ratio(sum(r['adopted_source'] for r in rows), n),
                answer=ratio(sum(r['correct'] for r in rows), n),
                abstained=ratio(sum(r['abstained'] for r in rows), n),
                timeouts=ratio(sum(r['status'] == 'timeout' for r in rows), n),
                empty=ratio(sum(r['status'] == 'empty' for r in rows), n),
                noisy_slots=ratio(sum(r['noise'] for r in rows), slots),
                unrelated_injections=sum(r['unrelated_injections'] for r in rows),
                failures={k: ratio(stages[k], n) for k in ('not_retrieved', 'not_injected', 'stale_adopted', 'other')},
                recall_p95_ms=p95('recall_ms'), elapsed_p95_ms=p95('elapsed_ms'))


class PairedRecall(unittest.IsolatedAsyncioTestCase):
    database = model_dir = None
    evidence = []

    async def copy(self, name, encoder, rows, manifests, *, client='dsh', bank=None, home=None):
        data, settings = self.database
        db_name = {'observations': 'baseline', 'mixed': 'candidate', 'codex': 'codex', 'dsh': 'dsh'}[name]
        import asyncpg
        admin = await asyncpg.connect(**settings)
        try:
            self.assertTrue(data.samefile(await admin.fetchval('SHOW data_directory')))
            await admin.execute('CREATE DATABASE ' + db_name + ' TEMPLATE template0')
        finally:
            await admin.close()
        side = pg_recall.RecallExperiment()
        side.database = data, dict(settings, database=db_name)
        side.client, side.bank_name = client, bank or 'paired-' + db_name
        side.embeddings = encoder
        # All fixture cleanups run on the same event loop, even on a failed setup.
        side.addCleanup = self.addCleanup
        side.addAsyncCleanup = self.addAsyncCleanup
        await side.asyncSetUp()
        self.assertEqual(await side.db.fetchval('SELECT current_database()'), db_name)
        documents = {row[0]: f'{db_name}-{i}' for i, row in enumerate(rows, 1)}
        await side.seed(rows, documents=documents)
        self.assertEqual((side.pending, side.counts), (43, {'world': 43}))
        await side.register(manifests, home=home)
        async with side.engine._backend.acquire() as conn:
            self.assertEqual(await conn.fetchval('SELECT current_database()'), db_name)
            self.assertEqual(await conn.fetchval('SELECT count(*) FROM banks'), 1)
            self.assertEqual(await conn.fetchval('SELECT bank_id FROM banks'), side.bank)
        return side

    async def measure(self, side, mode, query):
        # The expected value and target source are available only to the scorer.
        started = perf_counter()
        snapshot = dict(raw_top5_ids=[], ordered_ids=[], injected=[], recall_ms=None,
                        projection_ms=None, context='', method=None, answer='', status='timeout')
        try:
            async with asyncio.timeout(10):
                ranked = await side.recall(query, mode)
                units = [Hit(*side.rows[label][:2]) for label in ranked['ranked']]
                snapshot.update(raw_top5_ids=[h.id for h in units[:5]], ordered_ids=[h.id for h in units],
                                recall_ms=ranked['recall_ms'], tokens=ranked['tokens'], truncated=ranked['truncated'])
                clock = perf_counter()
                sources = side.specs.values()
                gate = RecallGate(side.ledger, side.sources, sources)
                view = await gate.project(units, query, overlay=False)
                self.assertEqual(view['raw_top5_ids'], snapshot['raw_top5_ids'])
                self.assertFalse(view['amendments'])
                self.assertLessEqual(len(view['context'].encode()), 1800)
                ids = [key for line in view['context'].split('\n') if line.startswith('{')
                       for key in json.loads(line).get('依据', [])]
                self.assertEqual(ids, view['injected'])
                self.assertEqual(ids, view['live_sources'])
                snapshot.update(injected=ids, context=view['context'],
                                projection_ms=round((perf_counter() - clock) * 1000, 3))
                answer = deliver(view['context'], query)
                sent, = [text async for text in stream_verified(side.ledger, view, [answer.text], side.sources, sources)]
                state = 'ok' if units else 'empty'
                if view['source_failures']:
                    state = 'timeout' if 'timeout' in view['source_failures'].values() else 'partial'
                snapshot.update(answer=sent, method=answer.method, status=state)
        except TimeoutError:
            pass  # Retain the attempt, including any evidence collected up to the timeout.
        snapshot['elapsed_ms'] = round((perf_counter() - started) * 1000, 3)
        return snapshot

    @staticmethod
    def grade(result, target, expected):
        hit = target.fact_id in result['raw_top5_ids']
        injected = target.source in result['injected']
        correct = result['status'] == 'ok' and result['answer'] == expected and injected
        failure = None
        if not correct:
            if target.fact_id not in result['ordered_ids']:
                failure = 'not_retrieved'
            elif not injected:
                failure = 'not_injected'
            else:
                failure = 'other'  # No superseded build is present in this fixture.
        result.update(target_id=target.fact_id, target_source=target.source, hit=hit,
                      noise=sum(k != target.fact_id for k in result['raw_top5_ids']),
                      unrelated_injections=sum(k != target.source for k in result['injected']),
                      adopted_source=injected, abstained=result['answer'] == '待核验', correct=correct, failure=failure)

    async def asyncSetUp(self):
        # Exclude local encoder initialization from asyncio's 100 ms diagnostic
        # and keep the name and status on one line for the suite receipt reader.
        asyncio.get_running_loop().set_debug(False)
        if not self.database:
            self.skipTest('run this module with --pg-bin <directory>')

    async def test_M006_two_databases_same_43_questions(self):
        modules, rows, manifests = pg_recall.pending_fixture()
        self.assertEqual(len(set(modules)), 43)
        questions = [(f'刚发布的 {name} 模块构建号是多少？只输出构建号。', f'R{301+i}')
                     for i, name in enumerate(modules)]
        frozen = fingerprint([rows, questions, pg_recall.AS_OF.isoformat(), pg_recall.MODES, pg_recall.MAX_TOKENS])
        encoder = pg_recall.LocalBGE(self.model_dir)
        sides = {k: await self.copy(k, encoder, rows, manifests) for k in pg_recall.MODES}
        original, candidate = sides['observations'], sides['mixed']
        self.assertNotEqual(original.ledger.path, candidate.ledger.path)
        self.assertNotEqual(original.bank, candidate.bank)
        self.assertTrue(original.names.keys().isdisjoint(candidate.names))
        self.assertTrue(set(original.documents.values()).isdisjoint(candidate.documents.values()))
        self.assertTrue({s.source for s in original.specs.values()}.isdisjoint(s.source for s in candidate.specs.values()))
        with self.assertRaises(ValueError):
            RecallGate(original.ledger, original.sources, candidate.specs.values())
        catalog, warmup = {}, {}
        for mode, side in sides.items():
            warmup[mode] = (await side.recall('模块清单', mode))['recall_ms']
            catalog[mode] = dict(database=side.database[1]['database'], bank=side.bank,
                pending=side.pending, observations=side.counts.get('observation', 0),
                facts={s.fact_id: dict(document=s.document_id, source=s.source, fragment=fingerprint(s.line))
                       for s in side.specs.values()})
        runs = []
        for index, (query, expected) in enumerate(questions):
            order = list(sides) if index % 2 == 0 else list(reversed(sides))
            pair = dict(query=query, expected=expected, order=order)
            for mode in order:
                side = sides[mode]
                result = await self.measure(side, mode, query)
                self.assertTrue(set(result['ordered_ids']) <= side.names.keys())
                self.assertTrue(set(result['injected']) <= {s.source for s in side.specs.values()})
                self.grade(result, side.specs[modules[index]], expected)
                pair[mode] = result
            runs.append(pair)
        metrics = {k: _summary([p[k] for p in runs]) for k in sides}
        self.evidence.append(dict(scenario='M006', engine='MemoryEngine.recall_async 1.4.1',
            embeddings=encoder.provider_name, reranker='rrf', max_tokens=pg_recall.MAX_TOKENS,
            as_of=pg_recall.AS_OF.isoformat(), modes=pg_recall.MODES, frozen=frozen, iid=False,
            genai_calls=0, answer_provider='program', warmup_ms=warmup, catalog=catalog,
            scope='Two independent PostgreSQL databases on one temporary cluster. Shared local BGE. '
                  'Pre-extracted synthetic originals. No graph or temporal search. No answer model. '
                  'Recall includes engine tracing. Elapsed includes projection, delivery and final source recheck.',
            runs=runs, metrics=metrics))
        for mode, summary in metrics.items():
            self.assertEqual(summary['samples'], 43)
            self.assertEqual(summary['timeouts']['numerator'], 0)
            self.assertEqual(summary['unrelated_injections'], 0)
            for key in ('top5', 'injected', 'answer'):
                self.assertEqual(summary[key], ratio(43 if mode == 'mixed' else 0, 43))
        for pair in runs:
            self.assertEqual(pair['observations']['status'], 'empty')
            self.assertEqual(pair['observations']['answer'], '待核验')
            self.assertEqual(pair['observations']['failure'], 'not_retrieved')
            self.assertEqual(pair['mixed']['injected'], [pair['mixed']['target_source']])
            self.assertEqual(pair['mixed']['method'], 'record')


if __name__ == '__main__':
    pg_recall.run_isolated(PairedRecall, __doc__)
