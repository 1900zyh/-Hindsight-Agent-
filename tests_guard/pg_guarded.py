"""M020 and M099. Exercise the retained-original gate on a disposable 1.4.1 engine."""
import os
import unittest
from unittest.mock import patch

from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key
from . import pg_erasure, pg_reprocess


class Guarded(pg_erasure.OnlineErasure):
    evidence = []

    async def asyncSetUp(self):
        from hindsight_api.config import clear_config_cache
        if self._testMethodName.endswith('_metadata'):
            self.enterContext(patch.dict(os.environ, {'HINDSIGHT_API_LLM_TRACE_DETAIL': 'metadata'}))
        elif self._testMethodName.endswith('_disabled'):
            self.enterContext(patch.dict(os.environ, {'HINDSIGHT_API_LLM_TRACE_ENABLED': 'false'}))
        clear_config_cache()
        self.addCleanup(clear_config_cache)
        await pg_reprocess.Reprocess.asyncSetUp(self)
        self.file = self.ledger.directory.parent / 'privacy.sqlite3'
        self.auth = self.enterContext(PrivacyStore(self.file, self.scope.client))
        self.gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)

    def turn(self, key, text, **kw):
        return HostTurn(self.scope.client, self.scope.client, self.scope.project, key, 'user', text, **kw)

    async def test_M020_M099_default(self):
        from hindsight_api.config import get_config
        self.assertEqual(get_config().llm_trace_detail, 'full')
        self.assertTrue(self.engine._llm_recorder._enabled)
        self.assertFalse(self.engine._llm_recorder._metadata_only)
        self.assertIsNone(trace_mode(self.engine))
        with patch.object(self.engine, 'retain_batch_async', wraps=self.engine.retain_batch_async) as submit:
            result = await self.gate.retain(self.turn('first', 'driver / version = BLOCKED099'))
            self.assertEqual(result, dict(status='blocked', reason='trace_policy'))
            submit.assert_not_awaited()
        self.assertFalse(self.script.calls)
        tables, after = await self.marker_counts('BLOCKED099')
        self.assertFalse(after)
        self.evidence.append(dict(scenario='M099', policy='guarded_full', blocked=True,
                                  calls=submit.await_count, tablesScanned=tables, after=after))

    async def test_M020_M099_metadata(self):
        from hindsight_api.engine import llm_trace
        marker = 'INHERITED099'
        payload = dict(note=marker)
        ctx = llm_trace.new_trace_context(self.bank, 'retain', payload)
        with patch.object(self.engine, 'retain_batch_async', wraps=self.engine.retain_batch_async) as submit:
            for setter, reset, value in (
                    (llm_trace.set_call_metadata, llm_trace.reset_call_metadata, payload),
                    (llm_trace.set_trace_context, llm_trace.reset_trace_context, ctx)):
                token = setter(value)
                try:
                    result = await self.gate.retain(self.turn('ambient', 'driver / version = 7'))
                    self.assertEqual(result, dict(status='blocked', reason='trace_policy'))
                    self.assertEqual(llm_trace.traced_call_metadata(llm_trace.current_trace_context()), payload)
                finally:
                    reset(token)
            with llm_trace.background_operation(marker):
                result = await self.gate.retain(self.turn('background', 'driver / version = 7'))
                self.assertEqual(result, dict(status='blocked', reason='trace_policy'))
            submit.assert_not_awaited()
            self.assertEqual((await self.marker_counts(marker))[1], {})
        await self.exercise_retain('metadata')
        self.evidence[-1].update(inheritedContextsBlocked=3, inheritedSubmissions=submit.await_count)

    async def test_M020_M099_disabled(self):
        await self.exercise_retain('disabled')

    async def exercise_retain(self, mode):
        self.assertEqual(trace_mode(self.engine), mode)
        turn = self.turn('one', 'driver / version = PROTECTED099')
        other = self.turn('two', 'panel / version = INDEPENDENT099')
        self.script.lines.extend([turn.text, other.text])
        with patch.object(self.engine, 'retain_batch_async', wraps=self.engine.retain_batch_async) as submit:
            hidden = self.turn('excluded', 'driver / version = FORBIDDEN020', record=False)
            quote = self.turn('derived', 'driver / version = FORBIDDEN020', sources=('excluded',))
            for source in (hidden, quote):
                self.assertEqual((await self.gate.retain(source))['status'], 'excluded')
            submit.assert_not_awaited()
            excluded = submit.await_count
            self.assertFalse(self.script.calls)
            base = await self.gate.retain(other)
            saved = await self.gate.retain(turn)
            self.assertEqual((base['status'], saved['status']), ('retained', 'retained'))
            self.assertEqual((await self.gate.retain(turn))['status'], 'duplicate')
            self.assertEqual(submit.await_count, 2)
        await self.engine._llm_recorder.flush()
        count, before = await self.marker_counts('PROTECTED099')
        self.assertTrue({'documents', 'chunks', 'memory_units'} <= before.keys())
        self.assertNotIn('llm_requests', before)
        self.assertEqual((await self.marker_counts('FORBIDDEN020'))[1], {})
        traces = await self.db.fetch('SELECT input,output FROM llm_requests WHERE bank_id=$1', self.bank)
        self.assertEqual(bool(traces), mode == 'metadata')
        self.assertTrue(all(row['input'] is None and row['output'] is None for row in traces))
        # Synthetic authorization to remove only the document created in this fixture.
        self.auth.erase(turn_key(turn.project, turn.turn_id), authorized=True)
        ctx = dict(request_context=self.request)
        deleted = await self.engine.delete_document(saved['document_id'], self.bank, **ctx)
        self.assertEqual(deleted['document_deleted'], 1)
        self.assertEqual((await self.gate.retain(turn))['status'], 'excluded')
        self.assertIsNone(await self.engine.get_document(saved['document_id'], self.bank, **ctx))
        self.assertEqual((await self.engine.get_document(base['document_id'], self.bank, **ctx))['original_text'], other.text)
        await self.engine._llm_recorder.flush()
        final_count, after = await self.marker_counts('PROTECTED099')
        self.assertEqual(count, final_count)
        self.assertFalse(after)
        self.evidence.append(dict(scenario='M099', policy='guarded_' + mode, providers='scripted',
            retained=submit.await_count, excludedCalls=excluded, traces=len(traces), tablesScanned=count,
            before=before, after=after, retainedIndependent=True, replayBlocked=True,
            scope='New original documents only. No proof for pre-existing traces or other workers.'))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(Guarded(k) for k in loader.getTestCaseNames(Guarded) if k in vars(Guarded))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(Guarded, __doc__)
