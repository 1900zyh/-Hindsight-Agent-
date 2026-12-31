"""M099. Measure delayed trace expiry separately from immediate deletion.

Use only the disposable Hindsight 1.4.1 cluster created below. The test ages
selected synthetic traces, then calls the engine's real retention routine.
The default interval is read from configuration, not timed on a live service.
"""
from datetime import timedelta
import json
import unittest

from . import pg_erasure, pg_reprocess


class Expiry(pg_erasure.OnlineErasure):
    evidence = []

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('Run this module with --pg-bin and a temporary cluster')
        # Reuse the erasure exercise without its policy overrides. Resolve
        # the actual defaults with .env loading and external hosts disabled.
        from hindsight_api.config import clear_config_cache, get_config
        from hindsight_api.engine.maintenance import MaintenanceLoop
        clear_config_cache()
        self.addCleanup(clear_config_cache)
        self.cfg = get_config()
        self.assertTrue(self.cfg.llm_trace_enabled)
        self.assertEqual(self.cfg.llm_trace_detail, 'full')
        self.assertFalse(self.cfg.llm_trace_delete_with_document)
        self.assertEqual(self.cfg.llm_trace_retention_days, 1)
        self.assertEqual(self.cfg.retention_sweep_interval_seconds, 3600)
        self.profile, self.metadata, self.linked = 'full_trace_default', False, False
        await pg_reprocess.Reprocess.asyncSetUp(self)
        # Stop only this test engine's periodic worker. Drive a fresh loop
        # explicitly to keep the observations between sweeps deterministic.
        await self.engine._maintenance_loop.stop()
        self.loop = MaintenanceLoop(self.engine)

    async def rows(self):
        return {r['id']: r['body'] for r in await self.db.fetch(
            'SELECT id, to_jsonb(r)::text AS body FROM llm_requests r')}

    async def age(self, ids, hours):
        # Match both the synthetic IDs and their unique content marker. An
        # independent, read-only connection verifies the committed state.
        async with self.writer.transaction():
            changed = await self.writer.fetch('''UPDATE llm_requests r SET started_at=now()-$1::interval
                WHERE id=ANY($2::uuid[]) AND strpos(to_jsonb(r)::text, $3)>0 RETURNING id''',
                                              timedelta(hours=hours), list(ids), self.marker)
            self.assertCountEqual([r['id'] for r in changed], ids)

    async def test_M099_default_trace_expiry(self):
        import asyncpg
        data, settings = self.database
        self.writer = await asyncpg.connect(**settings)
        self.addAsyncCleanup(self.writer.close)
        self.assertTrue(data.samefile(await self.writer.fetchval('SHOW data_directory')))
        self.assertFalse(await self.rows())
        self.marker = 'AGE9917X'
        await self.exercise(self.marker)
        immediate = self.evidence.pop()
        self.assertTrue(immediate['stop'])
        self.assertEqual(immediate['traceRetentionDays'], self.cfg.llm_trace_retention_days)
        original = await self.rows()
        target = {k for k, v in original.items() if self.marker in v}
        self.assertEqual(len(target), immediate['after']['llm_requests'])
        assigned = sorted(k for k in target if json.loads(original[k])['bank_id'] == self.bank)
        unassigned = sorted(k for k in target if json.loads(original[k])['bank_id'] is None)
        self.assertEqual(len(target), len(assigned) + len(unassigned))
        self.assertGreaterEqual(min(len(assigned), len(unassigned)), 2)
        keep = {k: v for k, v in original.items() if k not in target}
        self.assertTrue(keep)
        # A sweep before expiry cannot satisfy a request for immediate erasure.
        await self.loop._run_retention(self.cfg)
        self.assertEqual(await self.rows(), original)
        young = {assigned[0], unassigned[0]}
        await self.age(young, 23)
        await self.age(target - young, 25)
        aged = await self.rows()
        self.assertEqual(aged.keys(), original.keys())
        await self.loop._run_retention(self.cfg)
        first = await self.rows()
        self.assertEqual(first, {**keep, **{k: aged[k] for k in young}})
        await self.age(young, 25)
        await self.loop._run_retention(self.cfg)
        self.assertEqual(await self.rows(), keep)
        count, after = await self.marker_counts(self.marker)
        self.assertEqual(count, immediate['tablesScanned'])
        self.assertFalse(after)
        self.assertEqual((await self.engine.get_bank_stats(self.bank, request_context=self.request))[
            'total_documents'], 1)
        self.evidence.append(dict(scenario='M099', engine='1.4.1', providers='scripted',
            policy='default_trace_expiry', immediateDeletionPassed=False, stop=immediate['stop'],
            traceRetentionDays=self.cfg.llm_trace_retention_days,
            configuredIntervalSeconds=self.cfg.retention_sweep_interval_seconds,
            timing='Simulated started_at ages and explicit built-in retention sweeps',
            afterDeletion=dict(assigned=len(assigned), unassigned=len(unassigned)),
            afterEarlySweep=len(target), ageHours=[23, 25],
            firstSweepRetained=dict(assigned=1, unassigned=1),
            firstSweepExpired=dict(assigned=len(assigned) - 1, unassigned=len(unassigned) - 1),
            afterExpiry=after, tablesScanned=count, unrelatedTracesUnchanged=len(keep)))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([Expiry('test_M099_default_trace_expiry')])


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(Expiry, __doc__)
