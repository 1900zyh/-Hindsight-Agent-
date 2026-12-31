"""Offline checks for the test-only installer and the version handoff contract."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from memory_guard.bank_generation import bind_generation, install_test_generation, _Installation


class GenerationBoundary(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.conn.is_in_transaction.return_value = False
        self.conn.execute = AsyncMock()
        self.conn.fetchrow = AsyncMock()
        self.pool = MagicMock()
        self.pool.acquire.return_value.__aenter__.return_value = self.conn
        self.receipt = _Installation(uuid4(), 42, (1, 2, 3))

    async def test_install_requires_fixture_and_independent_transaction(self):
        home = Path(self.enterContext(TemporaryDirectory(prefix='guard-pg-')))
        with self.assertRaises(PermissionError):
            await install_test_generation(self.conn, home)
        directory = home / 'cluster'
        directory.mkdir()
        self.conn.is_in_transaction.return_value = True
        with self.assertRaises(ValueError):
            await install_test_generation(self.conn, directory)
        self.conn.execute.assert_not_awaited()
        self.conn.is_in_transaction.return_value = False
        expected = ('postgres', 'guard_test', str(directory), '127.0.0.1', '127.0.0.1', '127.0.0.1', 42)
        for index, value in enumerate(('other', 'user', str(home), '::1', None, '*')):
            with self.subTest(index=index):
                self.conn.execute.reset_mock()
                self.conn.fetchrow.return_value = (*expected[:index], value, *expected[index + 1:])
                with self.assertRaises(PermissionError):
                    await install_test_generation(self.conn, directory)
                self.conn.execute.assert_awaited_once_with('SET LOCAL search_path = pg_catalog')

    async def test_M084_receipt_required_before_connecting(self):
        with self.assertRaises(ValueError):
            await bind_generation(self.pool, 'self-reported', 'a')
        with self.assertRaises(ValueError):
            await bind_generation(self.pool, self.receipt, '')
        self.pool.acquire.assert_not_called()

    async def test_M084_missing_or_replaced_bank_is_unavailable(self):
        identity = uuid4()
        self.conn.fetchrow.return_value = (1, identity)
        generation = await bind_generation(self.pool, self.receipt, 'a')
        self.assertEqual(generation.bank, 'a')
        self.assertEqual(await generation(), 1)
        for row in (None, (1, uuid4()), (-1, identity), (True, identity), (1, None)):
            self.conn.fetchrow.return_value = row
            with self.assertRaises(RuntimeError):
                await generation()
            with self.assertRaises(RuntimeError):
                async with generation.hold(1):
                    self.fail('unverified handoff')

    async def test_M084_independent_handoff_transaction_required(self):
        self.conn.fetchrow.return_value = (1, uuid4())
        generation = await bind_generation(self.pool, self.receipt, 'a')
        for invalid in (True, -1, '1', None, 1.0):
            with self.assertRaises(RuntimeError):
                async with generation.hold(invalid):
                    self.fail('invalid version')
        self.conn.is_in_transaction.return_value = True
        with self.assertRaises(RuntimeError):
            async with generation.hold(1):
                self.fail('inherited transaction')
        self.conn.transaction.assert_not_called()
