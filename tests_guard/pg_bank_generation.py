"""Exercise bank versions with independent readers and writers on one temporary cluster."""
import asyncio
import unittest
from uuid import uuid4

from memory_guard.bank_generation import bind_generation, install_test_generation
from .pg_fixture import run_isolated
from .pg_refresh import _SCHEMA
from .pg_sources import _SOURCE_TABLES


class GenerationTest(unittest.IsolatedAsyncioTestCase):
    database = None
    evidence = []

    async def asyncSetUp(self):
        asyncio.get_running_loop().slow_callback_duration = 10
        import asyncpg
        data, settings = self.database
        async with asyncpg.create_pool(**settings, min_size=1, max_size=1) as admin:
            self.assertTrue(data.samefile(await admin.fetchval('SHOW data_directory')))
            database = 'test_' + uuid4().hex
            await admin.execute('CREATE DATABASE ' + database)
        self.pool = await asyncpg.create_pool(**dict(settings, database=database), min_size=1, max_size=5)
        self.addAsyncCleanup(self.pool.close)
        async with self.pool.acquire() as conn:
            await conn.execute(_SCHEMA + _SOURCE_TABLES)
            await conn.execute("INSERT INTO banks(bank_id) VALUES ('a'), ('b')")
            self.receipt = await install_test_generation(conn, data)
        self.a = await bind_generation(self.pool, self.receipt, 'a')
        self.b = await bind_generation(self.pool, self.receipt, 'b')

    async def versions(self):
        return await self.a(), await self.b()

    async def test_M084_all_external_source_changes(self):
        for table in ('documents', 'memory_units', 'invalidated_memory_units'):
            start = await self.a()
            id_expr = 'gen_random_uuid()' + ('::text' if table == 'documents' else '')
            await self.pool.execute(f"INSERT INTO {table}(bank_id,id) SELECT 'a',{id_expr} FROM generate_series(1,2)")
            self.assertEqual(await self.versions(), (start + 1, start))
            if table == 'memory_units':
                await self.pool.execute("UPDATE memory_units SET fact_type='observation',source_memory_ids=ARRAY[id]")
            else:
                await self.pool.execute(f"UPDATE {table} SET bank_id='a'")
            self.assertEqual(await self.versions(), (start + 2, start))
            await self.pool.execute(f"UPDATE {table} SET bank_id='b'")
            self.assertEqual(await self.versions(), (start + 3, start + 1))
            await self.pool.execute(f"UPDATE {table} SET bank_id='b'")
            await self.pool.execute(f"DELETE FROM {table}")
            self.assertEqual(await self.versions(), (start + 3, start + 3))

    async def test_M084_commits_and_rollback(self):
        import asyncpg
        async with self.pool.acquire() as conn:
            with self.assertRaisesRegex(ValueError, 'rollback'):
                async with conn.transaction():
                    await conn.execute("INSERT INTO documents(bank_id,id) VALUES('a','x')")
                    self.assertEqual(await self.versions(), (0, 0))
                    raise ValueError('rollback')
        self.assertEqual(await self.versions(), (0, 0))
        await asyncio.gather(*(self.pool.execute("INSERT INTO documents(bank_id,id) VALUES('a',$1)", str(i))
                               for i in range(8)))
        self.assertEqual(await self.versions(), (8, 0))
        with self.assertRaises(asyncpg.RaiseError):
            await self.pool.execute('TRUNCATE documents')
        self.assertEqual(await self.pool.fetchval('SELECT count(*) FROM documents'), 8)

    async def test_M084_dispatch_holds_same_bank_only(self):
        async with self.pool.acquire() as writer:
            pid = writer.get_server_pid()
            async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
                async with self.a.hold(0):
                    job = tasks.create_task(writer.execute("INSERT INTO documents(bank_id,id) VALUES('a','x')"))
                    while not await self.pool.fetchval('SELECT cardinality(pg_blocking_pids($1))', pid):
                        if job.done():
                            self.fail(f'writer unexpectedly finished: {job.result()}')
                        await asyncio.sleep(0.01)
                    await self.pool.execute("INSERT INTO documents(bank_id,id) VALUES('b','y')")
                    self.assertEqual(await self.versions(), (0, 1))
                    self.assertFalse(job.done())
        self.assertEqual(await self.versions(), (1, 1))
        with self.assertRaises(RuntimeError):
            async with self.a.hold(0):
                self.fail('stale handoff')
        self.evidence.append(dict(scenario='M084', sameBankBlocked=True, otherBankCommitted=True,
                                  resumedAfterDispatch=True, staleDispatchRejected=True))

    async def test_M084_dispatch_cancellation_releases_lock(self):
        entered = asyncio.Event()

        async def dispatch():
            async with self.a.hold(0):
                entered.set()
                await asyncio.Future()

        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            sending = tasks.create_task(dispatch())
            await entered.wait()
            sending.cancel()
        self.assertTrue(sending.cancelled())
        async with asyncio.timeout(3):
            await self.pool.execute("INSERT INTO documents(bank_id,id) VALUES('a','x')")
        self.assertEqual(await self.versions(), (1, 0))

    async def test_M084_lost_coverage_and_replaced_bank(self):
        await self.pool.execute("DELETE FROM banks WHERE bank_id='a'; INSERT INTO banks(bank_id) VALUES('a')")
        with self.assertRaises(RuntimeError):
            await self.a()
        fresh = await bind_generation(self.pool, self.receipt, 'a')
        self.assertEqual(await fresh(), 2)
        await self.pool.execute('ALTER TABLE documents DISABLE TRIGGER guard_update')
        with self.assertRaises(RuntimeError):
            await fresh()


if __name__ == '__main__':
    run_isolated(GenerationTest, __doc__)
