"""Synthetic delivery races at the stream's actual emission boundary."""
import asyncio
from contextlib import asynccontextmanager, closing
import json
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from memory_guard.hindsight import HindsightSources, SourceSpec
from memory_guard.ledger import Claim, Ledger, Scope
from memory_guard.reader import _state, read_verified, send_verified, stream_verified


class StreamDelivery(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = Scope('codex', 'stream-fixture')
        self.now = 100
        self.ledger = Ledger(self.enterContext(TemporaryDirectory()), self.scope, create=True, clock=lambda: self.now)
        self.documents, self.units, self.specs = {}, {}, []
        engine = SimpleNamespace(get_document=self.document, get_memory_unit=self.unit, list_memory_units=self.list_units)
        self.sources = HindsightSources(engine, object(), self.scope, 'fixture-bank')

    def fact(self, name='driver', value='6', *, until=None):
        spec = SourceSpec(self.scope, self.sources.bank, Claim(name, 'version'), value, name, 'r1', str(uuid4()))
        metadata = dict(client=self.scope.client, project=self.scope.project, revision=spec.revision)
        self.documents[name] = dict(id=name, bank_id=self.sources.bank, original_text=spec.line, document_metadata=metadata)
        self.units[spec.fact_id] = dict(id=spec.fact_id, type='world', state='valid', text=spec.line,
                                        document_id=name, metadata=metadata)
        self.ledger.record(spec.claim, event_id='event-' + name, source=spec.source, kind='world', value=value, until=until)
        self.specs.append(spec)
        return spec

    async def document(self, doc, bank, **kwargs):
        return self.documents.get(doc)

    async def unit(self, bank, ref, **kwargs):
        return self.units.get(ref)

    async def list_units(self, bank, *, document_id, offset, **kwargs):
        rows = [r for r in self.units.values() if r['document_id'] == document_id]
        return dict(total=len(rows), items=rows[offset:], offset=offset)

    async def snapshot(self):
        return await read_verified(self.ledger, self.sources, self.specs)

    def stream(self, snapshot, chunks):
        return stream_verified(self.ledger, snapshot, chunks, self.sources, self.specs)

    async def send(self, snapshot, write, chunks=('6',)):
        return await send_verified(self.ledger, snapshot, chunks, self.sources, self.specs, write)

    def bind_writer(self, before=None):
        class Generation:
            bank = self.sources.bank
            held = False

            async def __call__(self):
                return 0

            @asynccontextmanager
            async def hold(self, expected):
                if before:
                    await before()
                self.held = True
                try:
                    yield
                finally:
                    self.held = False

        self.sources.bank_generation = Generation()
        return self.sources.bank_generation

    async def test_M084_write_is_inside_both_reservations(self):
        self.fact()
        self.fact('renderer', '8')
        generation = self.bind_writer()
        sent = []

        def write(part):
            self.assertTrue(generation.held)
            with closing(sqlite3.connect(self.ledger.path, timeout=0)) as db:
                with self.assertRaisesRegex(sqlite3.OperationalError, 'locked'):
                    db.execute('BEGIN IMMEDIATE')
            sent.append(part)

        self.assertTrue(await self.send(await self.snapshot(), write, ('版本', '6')))
        self.assertEqual(sent, ['版本', '6'])
        self.assertFalse(generation.held)
        with self.ledger.connect(write=True):
            pass

    async def test_M017_M084_late_correction_closes_producer_and_writes_only_notice(self):
        fact = self.fact()
        sent, closed = [], []

        async def correct():
            self.ledger.record(fact.claim, event_id='late', source='correction', kind='user',
                               action='correct', value='7', expected=1)

        async def chunks():
            try:
                yield '6'
                self.fail('must stop at the first invalid chunk')
            finally:
                closed.append(True)

        guard = self.bind_writer(correct)
        self.assertFalse(await self.send(await self.snapshot(), sent.append, chunks()))
        self.assertFalse(guard.held)
        self.assertEqual(closed, [True])
        notice, = sent
        self.assertIn('已变更', notice)
        self.assertNotIn('6', notice)

    async def test_M084_missing_manifest_or_wrong_bank_never_dispatches(self):
        self.fact()
        view = await self.snapshot()
        missing = dict(view)
        del missing['live_sources']
        for snapshot in (view, missing, dict(view, injected=[]), dict(view, live_sources=[]), view):
            sent = []
            self.assertFalse(await self.send(snapshot, sent.append))
            self.assertIn('无法重新核验', sent[0])
            guard = self.bind_writer()
            if 'live_sources' in snapshot and not snapshot['live_sources']:
                guard.bank = 'other'

    async def test_M084_timeout_before_handoff_is_not_a_send(self):
        self.fact()

        async def stalled():
            await asyncio.Future()

        self.bind_writer(stalled)
        self.sources.timeout = .1
        sent = []
        async with asyncio.timeout(2):
            self.assertFalse(await self.send(await self.snapshot(), sent.append))
        self.assertIn('无法重新核验', sent[0])

    async def test_M084_no_retry_on_transport_error_or_async_write(self):
        self.fact()
        guard = self.bind_writer()
        sent = []

        def fail(part):
            sent.append(part)
            raise OSError('lost acknowledgement')

        with self.assertRaisesRegex(OSError, 'acknowledgement'):
            await self.send(await self.snapshot(), fail, ('6', '7'))
        self.assertFalse(guard.held)
        self.assertEqual(sent, ['6'])
        with self.assertRaises(TypeError):
            await self.send(await self.snapshot(), asyncio.sleep)

    async def test_M084_expiry_during_locked_scan_blocks_local_output(self):
        self.ledger.record(Claim('driver', 'version'), event_id='local', source='local',
                           kind='user', value='6', until=101)
        snapshot = await self.snapshot()
        sent = []
        self.assertTrue(await self.send(snapshot, sent.append))
        self.assertEqual(sent, ['6'])

        def advance(ledger, **kwargs):
            result = _state(ledger, **kwargs)
            if 'deadlines' in kwargs:
                self.now = 101
            return result

        with patch('memory_guard.reader._state', side_effect=advance):
            self.assertFalse(await self.send(snapshot, sent.append))
        self.assertIn('已变更', sent[-1])

    async def pending(self, output):
        job = asyncio.create_task(anext(output))
        self.addAsyncCleanup(output.aclose)
        async def close():
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        self.addAsyncCleanup(close)
        return job

    async def test_M017_M084_source_loss_during_second_lookup_does_not_emit_old_chunk(self):
        self.fact('driver', '6')
        self.fact('renderer', '8')
        snapshot = await self.snapshot()
        first, second = snapshot['live_sources']
        revision = 0

        async def generation():
            return revision

        self.sources.bank_generation = generation
        specs = {s.source: s for s in self.specs}
        old = specs[first]
        output = self.stream(snapshot, [old.line, '仍然是 ' + old.line])
        self.assertEqual(await anext(output), old.line)
        first_checked, second_waiting, release = (asyncio.Event() for _ in range(3))
        resolve = self.sources.resolve

        async def gated(spec):
            if spec.source == second:
                second_waiting.set()
                await release.wait()
            result = await resolve(spec)
            if spec.source == first and result['status'] == 'verified':
                first_checked.set()
            return result

        with patch.object(self.sources, 'resolve', side_effect=gated):
            job = await self.pending(output)
            async with asyncio.timeout(3):
                await first_checked.wait()
                await second_waiting.wait()
                self.documents.pop(old.document_id)
                revision += 1
                self.assertEqual((await resolve(old))['status'], 'missing_document')
                self.assertEqual(self.ledger.revision, 2)
                self.assertEqual(_state(self.ledger), snapshot['revision'])
                release.set()
                notice = await job
        self.assertNotIn(old.line, notice)
        self.assertRegex(notice, '核验|暂缓')
        self.assertEqual([part async for part in output], [])

    async def test_M017_M084_async_chunks_pass_without_eagerly_reading_next_chunk(self):
        original = self.fact()
        consumed = []

        async def upstream():
            for part in ('版本 ', original.value):
                consumed.append(part)
                yield part

        output = self.stream(await self.snapshot(), upstream())
        self.addAsyncCleanup(output.aclose)
        self.assertEqual(await anext(output), '版本 ')
        self.assertEqual(consumed, ['版本 '])
        self.assertEqual([part async for part in output], ['6'])

    async def test_M017_M084_correction_while_awaiting_async_chunk_suppresses_old_text(self):
        original = self.fact()
        first, started, release = '版本 ' + original.value, asyncio.Event(), asyncio.Event()

        async def upstream():
            yield first
            started.set()
            await release.wait()
            yield '仍然是 ' + original.value

        output = self.stream(await self.snapshot(), upstream())
        self.assertEqual(await anext(output), first)
        job = await self.pending(output)
        async with asyncio.timeout(3):
            await started.wait()
            self.ledger.record(original.claim, event_id='correction', source='approved', kind='user',
                               action='correct', value='7', expected=1)
            release.set()
            notice = await job
        self.assertNotIn('6', notice)
        self.assertRegex(notice, '变更|核验')
        self.assertEqual([part async for part in output], [])

    async def test_M017_M084_cancellation_propagates_from_source_wait(self):
        original = self.fact()
        snapshot = await self.snapshot()
        started, stopped = asyncio.Event(), asyncio.Event()

        async def waiting(*args, **kwargs):
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch.object(self.sources.engine, 'get_document', side_effect=waiting):
            job = await self.pending(self.stream(snapshot, [original.value]))
            async with asyncio.timeout(3):
                await started.wait()
                job.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await job
                await stopped.wait()

    async def test_M017_M084_external_source_failure_keeps_old_chunk_from_user(self):
        original = self.fact()
        output = self.stream(await self.snapshot(), [original.line, '仍然是 ' + original.line])
        self.assertEqual(await anext(output), original.line)
        with patch.object(self.sources.engine, 'get_document', side_effect=OSError('fixture lookup failed')):
            notice, = [part async for part in output]
        self.assertNotIn(original.line, notice)
        self.assertRegex(notice, '核验|暂缓')

    async def test_M017_M084_producer_parse_error_propagates_after_first_chunk(self):
        original = self.fact()
        for asynchronous in (False, True):
            with self.subTest(asynchronous=asynchronous):
                def upstream():
                    yield original.line
                    yield json.loads('{')

                async def async_upstream():
                    for part in upstream():
                        yield part

                chunks = async_upstream() if asynchronous else upstream()
                output = self.stream(await self.snapshot(), chunks)
                self.assertEqual(await anext(output), original.line)
                with self.assertRaises(json.JSONDecodeError):
                    await anext(output)

    async def test_M017_M084_expired_source_is_suppressed_without_a_write(self):
        original = self.fact(until=150)
        output = self.stream(await self.snapshot(), [original.line] * 2)
        self.assertEqual(await anext(output), original.line)
        self.now = 150
        self.assertEqual(self.ledger.revision, 1)
        notice, = [part async for part in output]
        self.assertNotIn(original.line, notice)
        self.assertRegex(notice, '变更|核验')

    async def test_M084_bank_generation_must_be_available_and_unchanged(self):
        original = self.fact()
        snapshot = await self.snapshot()
        for first, last in [(1, 2), (1, True), (-1, -1), (None, None), (1, TimeoutError())]:
            values = iter((first, last))

            async def generation():
                value = next(values)
                if isinstance(value, Exception):
                    raise value
                return value

            with self.subTest(first=first, last=last):
                self.sources.bank_generation = generation
                notice, = [part async for part in self.stream(snapshot, [original.line])]
                self.assertNotIn(original.line, notice)
                self.assertIn('无法重新核验', notice)

    async def test_M084_no_multi_source_emission_without_an_authoritative_generation(self):
        self.fact()
        self.fact('renderer', '8')
        snapshot = await self.snapshot()
        self.assertEqual(len(snapshot['live_sources']), 2)
        notice, = [part async for part in self.stream(snapshot, ['stale'])]
        self.assertIn('无法重新核验', notice)

    async def test_M084_generation_deadline_applies_before_and_after_reads(self):
        original = self.fact()
        snapshot = await self.snapshot()
        self.sources.timeout = 0.1
        for block_at in (1, 2):
            calls = 0

            async def generation():
                nonlocal calls
                calls += 1
                if calls == block_at:
                    await asyncio.Event().wait()
                return 1

            self.sources.bank_generation = generation
            async with asyncio.timeout(2):
                notice, = [p async for p in self.stream(snapshot, [original.line])]
            self.assertEqual(calls, block_at)
            self.assertIn('无法重新核验', notice)
