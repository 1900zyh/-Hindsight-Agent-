"""Transactional evidence versions for disposable PostgreSQL test clusters.

Installation is explicit, offline and limited to the local pg_refresh fixture.
The trusted host owns the database, DDL and counter table for its lifetime.
Use a separate writable pool for the short handoff, never the engine's pool.
Discard bindings on restore, restart or replacement of the database.
"""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
import re
import tempfile
from uuid import UUID, uuid4

from .ledger import identifier


# Observations and their source_memory_ids are rows of memory_units too.
# banks pins the bank lifetime, even when a deleted name is reused.
_TABLES = ('banks', 'documents', 'invalidated_memory_units', 'memory_units')
_EVENTS = {
    'insert': ('NEW TABLE AS added', 'SELECT bank_id FROM added'),
    'delete': ('OLD TABLE AS removed', 'SELECT bank_id FROM removed'),
    'update': ('OLD TABLE AS removed NEW TABLE AS added',
               'SELECT bank_id FROM removed UNION ALL SELECT bank_id FROM added'),
}


@dataclass(frozen=True)
class _Installation:
    token: UUID
    database: int
    triggers: tuple[int, ...]


def _test_directory(path):
    directory = Path(path).resolve(strict=True)
    if (directory.name != 'cluster' or not directory.parent.name.startswith('guard-pg-')
            or directory.parent.parent != Path(tempfile.gettempdir()).resolve() or not directory.is_dir()):
        raise PermissionError('expected isolated cluster directory')
    return directory


async def install_test_generation(conn, data_directory):
    """Install on a fresh synthetic fixture. No DSN, identifier or SQL is accepted."""
    directory = _test_directory(data_directory)
    if conn.is_in_transaction():
        raise ValueError('installation requires an independent transaction')
    token = uuid4()
    async with conn.transaction():
        await conn.execute('SET LOCAL search_path = pg_catalog')
        row = await conn.fetchrow('''SELECT current_database(), current_user, current_setting('data_directory'),
            host(inet_server_addr()), host(inet_client_addr()), current_setting('listen_addresses'),
            (SELECT oid FROM pg_database WHERE datname = current_database())''')
        if (not re.fullmatch('postgres|test_[0-9a-f]{32}', row[0]) or row[1] != 'guard_test'
                or tuple(row[3:6]) != ('127.0.0.1',) * 3 or not directory.samefile(row[2])):
            raise PermissionError('requires the isolated loopback PostgreSQL fixture')
        tables = ', '.join('public.' + name for name in _TABLES)
        await conn.execute(f'LOCK TABLE {tables} IN ACCESS EXCLUSIVE MODE NOWAIT')
        count = await conn.fetchval('''SELECT count(*) FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
            WHERE c.relnamespace='public'::regnamespace AND c.relname::text=ANY($1::text[])
            AND c.relkind='r' AND NOT c.relhassubclass AND NOT c.relispartition AND NOT c.relrowsecurity
            AND a.attname='bank_id' AND a.atttypid='text'::regtype AND NOT a.attisdropped''', list(_TABLES))
        if count != len(_TABLES):
            raise ValueError('unexpected source tables')
        await conn.execute(f'''CREATE TABLE public.guard_generation (
            bank_id text COLLATE "C" PRIMARY KEY, revision bigint NOT NULL CHECK (revision >= 0),
            installation uuid NOT NULL DEFAULT '{token}');
            INSERT INTO public.guard_generation(bank_id, revision) SELECT bank_id, 0 FROM public.banks;
            CREATE FUNCTION public.guard_block_truncate() RETURNS trigger LANGUAGE plpgsql
            SET search_path = pg_catalog AS $$BEGIN RAISE EXCEPTION 'use per-bank deletes'; END;$$''')
        # A statement may move rows between banks. Update both sides once in a
        # stable order. Multi-statement writers still need normal deadlock retry.
        for event, (transition, affected) in _EVENTS.items():
            await conn.execute(f'''CREATE FUNCTION public.guard_change_{event}() RETURNS trigger
                LANGUAGE plpgsql SET search_path = pg_catalog AS $$BEGIN
                    INSERT INTO public.guard_generation AS g(bank_id, revision)
                    SELECT DISTINCT bank_id COLLATE "C", 1 FROM ({affected}) affected ORDER BY 1
                    ON CONFLICT (bank_id) DO UPDATE SET revision = g.revision + 1;
                    RETURN NULL;
                END;$$''')
            for table in _TABLES:
                await conn.execute(f'''CREATE TRIGGER guard_{event} AFTER {event} ON public.{table}
                    REFERENCING {transition} FOR EACH STATEMENT EXECUTE FUNCTION public.guard_change_{event}();
                    ALTER TABLE public.{table} ENABLE ALWAYS TRIGGER guard_{event}''')
        for table in _TABLES:
            await conn.execute(f'''CREATE TRIGGER guard_truncate BEFORE TRUNCATE ON public.{table}
                FOR EACH STATEMENT EXECUTE FUNCTION public.guard_block_truncate();
                ALTER TABLE public.{table} ENABLE ALWAYS TRIGGER guard_truncate''')
        triggers = await conn.fetchval('''SELECT array_agg(t.oid ORDER BY t.oid) FROM pg_trigger t
            JOIN pg_class c ON t.tgrelid=c.oid WHERE c.relnamespace='public'::regnamespace
            AND c.relname::text=ANY($1::text[]) AND t.tgname IN ('guard_insert','guard_delete',
                'guard_update','guard_truncate') AND t.tgenabled='A' ''', list(_TABLES))
        if len(triggers) != len(_TABLES) * (len(_EVENTS) + 1):
            raise RuntimeError('incomplete generation coverage')
        return _Installation(token, row[6], tuple(triggers))


_READ = '''SELECT g.revision, b.internal_id FROM public.guard_generation g
    JOIN public.banks b ON b.bank_id=g.bank_id
    WHERE g.bank_id=$1 AND g.installation=$2
    AND (SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database())=$3
    AND (SELECT count(*) FROM pg_catalog.pg_trigger WHERE oid=ANY($4::oid[]) AND tgenabled='A')
        = cardinality($4::oid[])'''


async def _read(conn, installation, bank, *, lock=False):
    row = await conn.fetchrow(_READ + (' FOR SHARE OF g' if lock else ''), bank, installation.token,
                              installation.database, installation.triggers)
    if not row or type(row[0]) is not int or row[0] < 0 or not isinstance(row[1], UUID):
        raise RuntimeError('bank generation unavailable')
    return row


@dataclass(frozen=True)
class BankGeneration:
    pool: object
    installation: _Installation
    bank: str
    identity: UUID

    async def _check(self, conn, *, lock=False):
        revision, identity = await _read(conn, self.installation, self.bank, lock=lock)
        if self.identity != identity:
            raise RuntimeError('bank replaced')
        return revision

    async def __call__(self):
        async with self.pool.acquire() as conn:
            return await self._check(conn)

    @asynccontextmanager
    async def hold(self, expected):
        """Pin a checked version during bounded dispatch. Do not await a writer here."""
        if type(expected) is not int or expected < 0:
            raise RuntimeError('invalid generation')
        async with self.pool.acquire() as conn:
            if conn.is_in_transaction():
                raise RuntimeError('independent connection required')
            async with conn.transaction(isolation='read_committed'):
                if await self._check(conn, lock=True) != expected:
                    raise RuntimeError('bank generation changed')
                yield


async def bind_generation(pool, installation, bank):
    """Bind a callable to the current lifetime of a single test bank."""
    identifier(bank)
    if type(installation) is not _Installation:
        raise ValueError('expected installation receipt')
    async with pool.acquire() as conn:
        _, identity = await _read(conn, installation, bank)
    return BankGeneration(pool, installation, bank, identity)
