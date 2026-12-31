"""Test actual PostgreSQL trace-policy rejection and rollback with synthetic data."""
from dataclasses import asdict
import unittest
from unittest.mock import patch
from uuid import uuid4

from memory_guard import trace_policy as policy
from memory_guard.ledger import fingerprint


# Reproduce the 1.4.1 trace table without loading any real application data.
_SCHEMA = '''CREATE TABLE public.banks (bank_id text PRIMARY KEY, internal_id uuid DEFAULT gen_random_uuid());
CREATE TABLE public.llm_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), bank_id text, operation text, scope text,
    trace_id text, span_id text, parent_span_id text, provider text, model text,
    status text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(), ended_at timestamptz,
    duration_ms integer, input_tokens integer, output_tokens integer, cached_tokens integer,
    total_tokens integer, input jsonb, output jsonb, error text, llm_info jsonb DEFAULT '{}'::jsonb,
    metadata jsonb DEFAULT '{}'::jsonb, thoughts_tokens integer);'''


class TracePolicyCatalog(unittest.IsolatedAsyncioTestCase):
    database = None
    evidence = []

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('use pg_fixture to provide a new cluster')
        data, config = self.database
        self.name = 'test_' + uuid4().hex
        self.bank = str(uuid4())
        self.control = await self.connect(**config)
        self.assertTrue(data.samefile(await self.control.fetchval('SHOW data_directory')))
        await self.control.execute('CREATE DATABASE ' + self.name + ' TEMPLATE template0')
        self.config = dict(config, database=self.name)
        self.writer = await self.connect(**self.config)
        self.reader = await self.connect(**self.config, server_settings={'default_transaction_read_only': 'on'})
        await self.writer.execute(_SCHEMA)
        await self.writer.execute('INSERT INTO public.banks (bank_id) VALUES ($1)', self.bank)
        self.plan = await policy.review_policy(self.reader, self.bank, offline=True)
        self.approved = fingerprint(asdict(self.plan))

    async def connect(self, **config):
        import asyncpg

        conn = await asyncpg.connect(**config)
        self.addAsyncCleanup(conn.close)
        return conn

    async def install(self):
        await policy.install_policy(self.writer, self.plan, offline=True, approved=self.approved)

    async def install_and_verify(self):
        await self.install()
        await policy.verify_policy(self.reader, self.bank)

    async def test_approval_and_database_binding(self):
        for kwargs in ({'offline': False, 'approved': self.approved}, {'offline': True},
                       {'offline': 'yes', 'approved': self.approved}, {'offline': True, 'approved': 'bad'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(PermissionError):
                await policy.install_policy(self.writer, self.plan, **kwargs)
        with self.assertRaises(PermissionError):
            await policy.review_policy(self.reader, self.bank)
        with self.assertRaisesRegex(ValueError, 'read-only'):
            await policy.review_policy(self.writer, self.bank, offline=True)
        with self.assertRaisesRegex(ValueError, 'invalid bank'):
            await policy.review_policy(self.reader, "q'", offline=True)
        await self.control.execute(_SCHEMA)
        await self.control.execute('INSERT INTO public.banks (bank_id) VALUES ($1)', self.bank)
        control_reader = await self.connect(**self.database[1],
                                            server_settings={'default_transaction_read_only': 'on'})
        with self.assertRaisesRegex(ValueError, 'disposable loopback'):
            await policy.review_policy(control_reader, self.bank, offline=True)
        await self.writer.execute("INSERT INTO public.banks (bank_id) VALUES ('other')")
        with self.assertRaisesRegex(ValueError, 'single-bank'):
            await self.install()
        await self.writer.execute("DELETE FROM public.banks WHERE bank_id='other'")
        await self.writer.execute('UPDATE public.banks SET internal_id=gen_random_uuid() WHERE bank_id=$1', self.bank)
        with self.assertRaisesRegex(ValueError, 'changed since review'):
            await self.install()
        self.plan = await policy.review_policy(self.reader, self.bank, offline=True)
        self.approved = fingerprint(asdict(self.plan))
        await self.install_and_verify()
        with self.assertRaisesRegex(ValueError, 'unexpected existing'):
            await self.install()

    async def test_unknown_schema_policies_existing_rows_and_rollback(self):
        from asyncpg import LockNotAvailableError

        mutations = (
            ("INSERT INTO public.llm_requests (status,error) VALUES ('error','synthetic error')",
             'prior write', 'first write'),
            ('ALTER TABLE public.llm_requests ADD COLUMN other text', 'column', 'trace columns'),
            ('ALTER TABLE public.llm_requests ENABLE ROW LEVEL SECURITY', 'row security', 'rewrite policy'),
            ('CREATE POLICY other ON public.llm_requests USING (true)', 'row policy', 'rewrite policy'),
            ('ALTER TABLE public.llm_requests ADD CONSTRAINT another CHECK (true)', 'constraint', 'existing'),
            (f'''CREATE FUNCTION public.{policy._JSON}(text) RETURNS text LANGUAGE sql AS 'SELECT $1' ''',
             'catalog collision', 'existing'),
        )
        for sql, label, error in mutations:
            tx = self.writer.transaction()
            await tx.start()
            try:
                with self.subTest(label=label):
                    await self.writer.execute(sql)
                    with self.assertRaisesRegex(ValueError, error):
                        await policy._unprotected(self.writer)
            finally:
                await tx.rollback()
        # Make a conflicting lock visible from another connection. NOWAIT must
        # fail before any DDL and the same reviewed changes can be retried.
        blocker = await self.connect(**self.config)
        async with blocker.transaction():
            await blocker.execute('LOCK TABLE public.llm_requests IN ACCESS SHARE MODE')
            with self.assertRaises(LockNotAvailableError):
                await self.install()
        await policy._unprotected(self.reader)
        await self.writer.execute("INSERT INTO public.llm_requests (status) VALUES ('success')")
        with self.assertRaisesRegex(ValueError, 'first write'):
            await self.install()
        # Recreate the synthetic schema and explicitly review the new table.
        await self.writer.execute('DROP TABLE public.llm_requests, public.banks')
        await self.writer.execute(_SCHEMA)
        await self.writer.execute('INSERT INTO public.banks (bank_id) VALUES ($1)', self.bank)
        with self.assertRaisesRegex(ValueError, 'changed since review'):
            await self.install()
        self.plan = await policy.review_policy(self.reader, self.bank, offline=True)
        self.approved = fingerprint(asdict(self.plan))
        # A failure of post-DDL verification must restore the original catalog.
        with patch.object(policy, '_verify', side_effect=ValueError('post-DDL check')):
            with self.assertRaisesRegex(ValueError, 'post-DDL check'):
                await self.install()
        await policy._unprotected(self.reader)
        await self.install_and_verify()

    async def test_strict_catalog_and_disabled_trigger_fallback(self):
        from asyncpg import CheckViolationError

        await self.install_and_verify()
        table = 'public.llm_requests'
        trigger = policy._TRIGGER
        with self.assertRaises(CheckViolationError):
            await self.writer.execute(f"INSERT INTO {table} (bank_id,status) VALUES ('other','success')")
        for sql, reason, repair in (
            (f'ALTER TABLE {table} DISABLE TRIGGER {trigger}', 'trigger',
             f'ALTER TABLE {table} ENABLE ALWAYS TRIGGER {trigger}'),
            (f'ALTER TABLE {table} DROP CONSTRAINT {policy._BANK_CHECK}', 'constraints',
             f"ALTER TABLE {table} ADD CONSTRAINT {policy._BANK_CHECK} CHECK (bank_id IS NULL OR bank_id = '{self.bank}')"),
            (f'ALTER FUNCTION public.{policy._JSON}(jsonb,boolean) STABLE', 'functions',
             f'ALTER FUNCTION public.{policy._JSON}(jsonb,boolean) IMMUTABLE'),
            ("INSERT INTO public.banks (bank_id) VALUES ('extra')", 'single-bank',
             "DELETE FROM public.banks WHERE bank_id='extra'"),
        ):
            with self.subTest(reason=reason):
                await self.writer.execute(sql)
                with self.assertRaisesRegex(ValueError, reason):
                    await policy.verify_policy(self.reader, self.bank)
                if reason == 'trigger':
                    with self.assertRaises(CheckViolationError):
                        await self.writer.execute(f"INSERT INTO {table} (status,error) VALUES ('error','synthetic error')")
                await self.writer.execute(repair)
                await policy.verify_policy(self.reader, self.bank)


if __name__ == '__main__':
    from .pg_fixture import run_isolated

    run_isolated(TracePolicyCatalog, __doc__)
