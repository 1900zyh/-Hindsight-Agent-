"""M020. Real reader pairs with local synthetic ledgers and no engine calls."""
import asyncio
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.host_reader import VerifiedHostReader
from memory_guard.dsh_reads import DshHostReads


class DshHostReadsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='guard-dsh-reads-')))
        self.scope = Scope('dsh', 'synthetic-reads')
        self.ledger = Ledger(self.home / 'ledgers', self.scope, create=True)
        self.sources = SimpleNamespace(scope=self.scope, bank='bank', engine=object(), request=object())
        self.claim = Claim('driver', 'version')
        self.ledger.record(self.claim, source='original-6', event_id='first', kind='user', value='6')
        self.grant = self.allowed = True
        self.readers = []
        self.channel = self.make_channel()
        self.binding = dict(client='dsh', project=self.scope.project, home=str(self.home), branch='', zone='')
        self.query = 'driver 当前版本号是多少？只答版本号。'

    def factory(self):
        reader = VerifiedHostReader(self.ledger, self.sources, [])
        self.readers.append(reader)
        return reader

    def make_channel(self, **change):
        options = dict(reader_factory=self.factory, home=self.home, branch='', zone='',
                       is_authorized=lambda: self.grant)
        options.update(change)
        return DshHostReads(self.ledger, self.sources, **options)

    async def request(self, operation='context', query=None, binding=None, channel=None):
        return await (channel or self.channel).request(binding or self.binding, operation,
            self.query if query is None and operation == 'context' else query or '', recheck=lambda: self.allowed)

    async def test_M020_real_reader_pair_and_fresh_context(self):
        first = await self.request()
        self.assertEqual(first['answer'], '6')
        confirmation = await self.request('revision')
        self.assertEqual(confirmation, dict(revision=first['revision'], context=''))
        await self.request()
        self.assertEqual(len(self.readers), 2)
        self.assertIsNot(self.readers[0], self.readers[1])

    async def test_M020_correction_between_context_and_revision_rejects_old_snapshot(self):
        await self.request()
        self.ledger.record(self.claim, source='correction-7', event_id='fix', kind='user',
                           value='7', action='correct', expected=1)
        with self.assertRaises(RuntimeError):
            await self.request('revision')
        current = await self.request()
        self.assertEqual(current['answer'], '7')
        await self.request('revision')

    async def test_M020_no_revision_without_context_and_pair_consumed_once(self):
        with self.assertRaises(PermissionError):
            await self.request('revision')
        await self.request()
        await self.request('revision')
        with self.assertRaises(PermissionError):
            await self.request('revision')

    async def test_M020_second_context_cannot_replace_or_clear_pending_pair(self):
        first = await self.request()
        with self.assertRaises(RuntimeError):
            await self.request()
        self.assertEqual(len(self.readers), 1)
        self.assertEqual(await self.request('revision'), dict(revision=first['revision'], context=''))

    async def test_M020_scope_fields_cannot_change_routing(self):
        for field, value in [('client','codex'), ('project','foreign'), ('branch','main'),
                             ('zone','UTC'), ('home','relative')]:
            with self.subTest(field=field), self.assertRaises((PermissionError, ValueError)):
                await self.request(binding=dict(self.binding, **{field:value}))
        with self.assertRaises(PermissionError):
            await self.request(binding=dict(self.binding, reader='model-selected'))
        self.assertEqual(self.readers, [])

    async def test_M020_factory_is_not_called_when_read_permission_is_missing(self):
        for value in (False, None, 1, 'true'):
            self.grant = value
            with self.assertRaises(PermissionError):
                await self.request()
        self.assertEqual(self.readers, [])

    async def test_M020_missing_parent_permission_drops_pending_pair(self):
        await self.request()
        self.allowed = False
        with self.assertRaises(PermissionError):
            await self.request('revision')
        self.allowed = True
        with self.assertRaises(PermissionError):
            await self.request('revision')
        await self.request()

    async def test_M020_asynchronous_permission_cannot_grant_access(self):
        async def authorize(): return True
        channel = self.make_channel(is_authorized=authorize)
        with self.assertRaises(PermissionError):
            await self.request(channel=channel)
        self.assertEqual(self.readers, [])

    async def test_M020_wrong_factory_scope_and_asynchronous_factory_are_rejected(self):
        other = Ledger(self.home / 'other', Scope('dsh', 'another-project'), create=True)
        foreign_sources = SimpleNamespace(scope=other.scope, bank='bank', engine=object(), request=object())
        bad = self.make_channel(reader_factory=lambda: VerifiedHostReader(other, foreign_sources, []))
        with self.assertRaises(PermissionError): await self.request(channel=bad)
        async def factory(): return self.factory()
        asynchronous = self.make_channel(reader_factory=factory)
        with self.assertRaises(TypeError): await self.request(channel=asynchronous)

    async def test_M020_authorization_lost_during_await_discards_context(self):
        original = VerifiedHostReader.request
        async def read(reader, *args, **kwargs):
            result = await original(reader, *args, **kwargs)
            self.grant = False
            return result
        with patch.object(VerifiedHostReader, 'request', read), self.assertRaises(PermissionError):
            await self.request()
        self.grant = True
        with self.assertRaises(PermissionError): await self.request('revision')
        await self.request()

    async def test_M020_cancelled_context_does_not_leave_a_pending_pair(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = VerifiedHostReader.request
        async def read(reader, *args, **kwargs):
            result = await original(reader, *args, **kwargs)
            entered.set()
            await release.wait()
            return result
        with patch.object(VerifiedHostReader, 'request', read):
            task = asyncio.create_task(self.request())
            await entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
        with self.assertRaises(PermissionError): await self.request('revision')
        await self.request()

    async def test_M020_overlap_rejects_second_caller_without_cancelling_first(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = VerifiedHostReader.request
        async def read(reader, *args, **kwargs):
            result = await original(reader, *args, **kwargs)
            entered.set()
            await release.wait()
            return result
        with patch.object(VerifiedHostReader, 'request', read):
            first = asyncio.create_task(self.request())
            await entered.wait()
            with self.assertRaises(RuntimeError): await self.request()
            release.set()
            self.assertEqual((await first)['answer'], '6')
        await self.request('revision')

    async def test_M020_close_revokes_pending_and_inflight_reads(self):
        original = VerifiedHostReader.request
        async def read(reader, *args, **kwargs):
            result = await original(reader, *args, **kwargs)
            self.channel.close()
            return result
        with patch.object(VerifiedHostReader, 'request', read), self.assertRaises(PermissionError):
            await self.request()
        with self.assertRaises(PermissionError): await self.request('revision')
        self.channel.close()

    async def test_M020_gateway_home_can_differ_from_ledger_home(self):
        self.assertNotEqual(self.home, self.ledger.directory.parent.parent)
        await self.request()
        await self.request('revision')

    async def test_M020_reader_source_replacement_is_rejected(self):
        await self.request()
        self.sources.engine = object()
        with self.assertRaises(PermissionError): await self.request('revision')

    async def test_M020_same_ledger_object_cannot_be_redirected_to_another_authority(self):
        other = Ledger(self.home / 'other-ledger', self.scope, create=True)
        other.record(self.claim, source='foreign-9', event_id='foreign', kind='user', value='9')
        self.ledger.directory, self.ledger.path = other.directory, other.path
        with self.assertRaises(PermissionError):
            await self.request()
        self.assertEqual(self.readers, [])

    async def test_M020_same_scope_database_replacement_invalidates_pending_pair(self):
        await self.request()
        other = Ledger(self.home / 'replacement-ledger', self.scope, create=True)
        other.record(self.claim, source='foreign-9', event_id='foreign', kind='user', value='9')
        old = self.ledger.path.with_name('original-ledger.sqlite3')
        self.ledger.path.rename(old)
        shutil.copyfile(other.path, self.ledger.path)
        with self.assertRaises(PermissionError):
            await self.request('revision')

    async def test_M020_gateway_home_replacement_is_rejected_before_factory(self):
        gateway_home = self.home / 'gateway'
        gateway_home.mkdir()
        channel = self.make_channel(home=gateway_home)
        gateway_home.rename(self.home / 'previous-gateway')
        gateway_home.mkdir()
        with self.assertRaises(PermissionError):
            await self.request(channel=channel, binding=dict(self.binding, home=str(gateway_home)))
        self.assertEqual(self.readers, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
