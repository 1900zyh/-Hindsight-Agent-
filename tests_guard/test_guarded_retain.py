"""No engine installation needed. Verify rejection before dispatch and bounded receipts."""
from dataclasses import replace
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from memory_guard import Ledger, Scope
from memory_guard.guarded_retain import GuardedRetain, _mode
from memory_guard.hindsight import HindsightSources
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key


class GuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.scope = Scope('dsh', 'sample')
        self.ledger = Ledger(home, self.scope, create=True)
        self.engine = SimpleNamespace(get_document=AsyncMock(return_value=None), retain_batch_async=AsyncMock())
        self.request = object()
        self.sources = HindsightSources(self.engine, self.request, self.scope, 'selected')
        self.gate = GuardedRetain(self.ledger, self.sources, bank_id='selected')
        self.mode = self.enterContext(patch('memory_guard.guarded_retain.trace_mode', return_value='metadata'))
        self.turn = HostTurn('dsh', 'dsh', 'sample', 'entry', 'user', 'content SECRET', sensitive=('SECRET',))
        self.path = self.ledger.directory.parent / 'privacy.sqlite3'

    def policy(self):
        return self.enterContext(PrivacyStore(self.path, 'dsh'))

    def test_M099_recorder_must_match_global_registration_and_configuration(self):
        for flag, detail, mode in ((False, 'full', 'disabled'), (True, 'full', None),
                                   (True, 'metadata', 'metadata'), (False, 'unknown', None),
                                   ('false', 'metadata', None), (1, 'metadata', None)):
            config = SimpleNamespace(llm_trace_enabled=flag, llm_trace_detail=detail)
            recorder = SimpleNamespace(_enabled=flag, _metadata_only=detail == 'metadata')
            self.assertEqual(_mode(config, recorder, [recorder]), mode)
            for extra in ([], [object()], [recorder, object()], None, 'enabled'):
                self.assertIsNone(_mode(config, recorder, extra))
            recorder._metadata_only = not recorder._metadata_only
            self.assertIsNone(_mode(config, recorder, [recorder]))
        self.assertIsNone(_mode(SimpleNamespace(), recorder, [recorder]))

    async def test_M020_M071_M075_M076_untrusted_origins_and_mappings(self):
        with self.assertRaises(ValueError):
            GuardedRetain(self.ledger, self.sources, bank_id='other')
        with self.assertRaises(ValueError):
            other = HindsightSources(self.engine, self.request, Scope('codex', 'sample'), 'selected')
            GuardedRetain(self.ledger, other, bank_id='selected')
        self.assertEqual((await self.gate.retain(self.turn))['reason'], 'missing_policy')
        self.assertFalse(self.path.exists())
        self.policy()
        for change in (dict(project='different'), dict(source_client='codex'), dict(session_client='codex'),
                       dict(role='assistant'), dict(origin='archive'), dict(quoted=True), dict(chunked=True),
                       dict(version='SECRET')):
            output = await self.gate.retain(replace(self.turn, **change))
            self.assertEqual(output['status'], 'blocked')
            self.assertNotIn('SECRET', str(output))
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_M020_M078_M099_exclusion_survives_reenable_and_retries(self):
        auth = self.policy()
        self.mode.return_value = None
        for index, flag in enumerate((dict(subagent=True), dict(record=False), dict(withdrawn=True))):
            parent = replace(self.turn, turn_id=str(index), **flag)
            self.assertEqual((await self.gate.retain(parent))['status'], 'excluded')
            self.assertFalse(auth.allowed(turn_key(self.turn.project, parent.turn_id)))
        self.mode.return_value = 'metadata'
        for s in ('0', '1', '2'):
            denied = replace(self.turn, turn_id='q' + s, sources=(s,))
            self.assertEqual((await self.gate.retain(denied))['status'], 'excluded')
            self.assertEqual((await self.gate.retain(replace(denied, sources=())))['status'], 'excluded')
        self.engine.get_document.assert_not_awaited()
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_M020_M099_recheck_policy_after_wait(self):
        auth = self.policy()
        self.mode.side_effect = ['metadata', None]
        self.assertEqual((await self.gate.retain(self.turn))['status'], 'blocked')
        self.mode.side_effect = None
        self.engine.get_document.side_effect = lambda *_a, **_kw: auth.block(turn_key(self.scope.project, 'parent'))
        result = await self.gate.retain(replace(self.turn, sources=('parent',)))
        self.assertEqual(result, dict(status='blocked', reason='policy_changed'))
        self.engine.retain_batch_async.assert_not_awaited()

    async def test_M097_redaction_idempotent_readback_and_source_conflict(self):
        self.policy()
        doc = {}

        async def submit(bank, documents, **kw):
            item, = documents
            self.assertEqual(bank, 'selected')
            self.assertEqual(kw, dict(request_context=self.request))
            self.assertEqual(item['content'], 'content [redacted]')
            doc.update(id=item['document_id'], bank_id=bank, original_text=item['content'],
                       document_metadata=item['metadata'])

        self.engine.get_document.side_effect = lambda *_a, **_kw: doc or None
        self.engine.retain_batch_async.side_effect = submit
        saved = await self.gate.retain(self.turn)
        self.assertEqual(saved['status'], 'retained')
        self.assertNotIn('SECRET', str((saved, doc)))
        self.assertEqual((await self.gate.retain(self.turn))['status'], 'duplicate')
        self.assertEqual((await self.gate.retain(replace(self.turn, version='2')))['status'], 'conflict')
        self.assertEqual((await self.gate.retain(replace(self.turn, text='other')))['status'], 'conflict')
        self.engine.retain_batch_async.assert_awaited_once()

    async def test_M020_M037_late_exclusion_or_lost_receipt_requires_review(self):
        auth = self.policy()
        self.engine.retain_batch_async.side_effect = TimeoutError('SECRET')
        result = await self.gate.retain(self.turn)
        self.assertEqual(result['status'], 'review')
        self.assertNotIn('SECRET', str(result))
        self.engine.retain_batch_async.side_effect = lambda *_a, **_kw: auth.block(turn_key(self.scope.project, 'next'))
        result = await self.gate.retain(replace(self.turn, turn_id='next'))
        self.assertEqual(result['status'], 'review')
        self.assertEqual(self.engine.get_document.await_count, 2)
