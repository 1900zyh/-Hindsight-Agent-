"""M099 Sessions deletion and replay experiment on one disposable PG cluster.

Only synthetic content, scripted inference, and a test-owned ingress are used.
An independent read-only connection checks committed database effects. This
fixture does not install a Sessions policy or exercise production writers.
"""
import asyncio
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from memory_guard import Scope
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import turn_key
from . import pg_erasure, pg_reprocess


class SessionErasure(unittest.IsolatedAsyncioTestCase):
    database = None
    evidence = []
    open_engine = pg_reprocess.Reprocess.open_engine
    marker_counts = pg_erasure.OnlineErasure.marker_counts

    async def asyncSetUp(self):
        if self.database is None:
            self.skipTest('Run this module with --pg-bin and a temporary cluster')
        from hindsight_api.config import clear_config_cache, get_config
        self.enterContext(patch.dict(os.environ, {
            'HINDSIGHT_API_ENABLE_SESSIONS': 'true',
            'HINDSIGHT_API_SESSION_SAVE_EVERY_TURNS': '1',
            'HINDSIGHT_API_LLM_TRACE_ENABLED': 'true',
            'HINDSIGHT_API_LLM_TRACE_DETAIL': 'metadata',
        }))
        clear_config_cache()
        self.addCleanup(clear_config_cache)
        config = get_config()
        self.assertTrue(config.enable_sessions and config.llm_trace_enabled)
        self.assertEqual(config.llm_trace_detail, 'metadata')
        asyncio.get_running_loop().slow_callback_duration = 30
        self.bank = str(uuid4())
        self.scope = Scope('codex', self.bank)
        await self.open_engine()
        self.sessions = self.engine.sessions
        self.ctx = {'request_context': self.request}
        self.path = self.database[0].parent / 'session-privacy.sqlite3'
        with PrivacyStore(self.path, self.scope.client):
            pass

    def key(self, session_id, message_id):
        # In Sessions the message ID is local to a session.
        return turn_key(self.scope.project, turn_key(session_id, message_id))

    async def append(self, session_id, message_id, line):
        from hindsight_api.engine.sessions.models import SessionAppendRequest, SessionMessage, SessionOptions
        if line not in self.script.lines:
            self.script.lines.append(line)
        await self.sessions.append(self.bank, session_id, SessionAppendRequest(
            session=SessionOptions(document=True, thoughts=False, drop_saved_turns=False),
            messages=[SessionMessage(id=message_id, role='user', content=line)], turn_end=True,
        ), **self.ctx)

    async def host_append(self, session_id, message_id, line):
        # The test dispatches sequentially through this boundary. A reopened
        # policy observes exclusions before dispatching any engine work.
        with PrivacyStore(self.path, self.scope.client) as policy:
            clean = policy.guard(self.key(session_id, message_id), line)
        if clean is None:
            return False
        await self.append(session_id, message_id, clean)
        return True

    async def host_retain_delayed(self, child, parent, line, document):
        with PrivacyStore(self.path, self.scope.client) as policy:
            clean = policy.guard(child, line, channel='history', sources=[parent])
        if clean is None:
            return False
        await self.engine.submit_async_retain(self.bank, [dict(content=clean, document_id=document)], **self.ctx)
        return True

    async def live_counts(self, session_id, document_id):
        collected = await self.db.fetchrow('''SELECT
            (SELECT count(*) FROM sessions WHERE bank_id=$1 AND session_id=$2) AS sessions,
            (SELECT count(*) FROM session_turns WHERE bank_id=$1 AND session_id=$2) AS turns,
            (SELECT count(*) FROM documents WHERE bank_id=$1 AND id=$3) AS documents,
            (SELECT count(*) FROM chunks WHERE bank_id=$1 AND document_id=$3) AS chunks,
            (SELECT count(*) FROM memory_units WHERE bank_id=$1 AND document_id=$3) AS facts''',
                                           self.bank, session_id, document_id)
        return dict(collected)

    async def check_saved(self, session_id, message_id, line):
        detail = await self.sessions.get(self.bank, session_id, **self.ctx)
        self.assertTrue(detail.settings.document)
        self.assertEqual((detail.turn_count, detail.saved_turn_count, detail.unsaved_turn_count), (1, 1, 0))
        doc_id = detail.document_id
        row = await self.db.fetchrow('''SELECT message_id, text FROM session_turns
                                        WHERE bank_id=$1 AND session_id=$2''', self.bank, session_id)
        self.assertIsNotNone(row)
        self.assertEqual(tuple(row), (message_id, line))
        document = await self.engine.get_document(doc_id, self.bank, **self.ctx)
        self.assertEqual(document['document_metadata']['session_id'], session_id)
        self.assertIn(line, document['original_text'])
        facts = await self.db.fetch('''SELECT id::text, text FROM memory_units
                                      WHERE bank_id=$1 AND document_id=$2''', self.bank, doc_id)
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]['text'], line)
        counts = await self.live_counts(session_id, doc_id)
        self.assertEqual(counts, dict(sessions=1, turns=1, documents=1, chunks=1, facts=1))
        return doc_id, counts, document['original_text'], facts[0]['id']

    async def delete_session(self, session_id):
        from hindsight_api.engine.sessions.service import SessionNotFoundError
        await self.sessions.delete(self.bank, session_id, **self.ctx)
        with self.assertRaises(SessionNotFoundError):
            await self.sessions.get(self.bank, session_id, **self.ctx)

    async def related_jobs(self, session_id, document_id):
        # A reviewed session_sync contains its own session ID. Retain jobs
        # qualify only when every item names this document and this session.
        return await self.db.fetch('''SELECT operation_id::text, operation_type, status
            FROM async_operations a WHERE bank_id=$1 AND (
              (operation_type='session_sync' AND task_payload->>'session_id'=$2) OR
              EXISTS (SELECT 1 FROM jsonb_array_elements(
                CASE WHEN jsonb_typeof(a.task_payload->'contents')='array'
                THEN a.task_payload->'contents' ELSE '[]'::jsonb END
              ) AS item HAVING count(*) > 0 AND bool_and(coalesce(
                item->>'document_id'=$3 AND item->'metadata'->>'session_id'=$2, false))))
            ORDER BY operation_id''', self.bank, session_id, document_id)

    async def test_M099_session_delete_before_document_and_blocked_replay(self):
        # Negative control. Native delete clears the session and turns only.
        native_session, message = 'native-only', 'message-1'
        native_marker = 'SESSIONNATIVE1917'
        native_line = f'native / version = {native_marker}'
        await self.append(native_session, message, native_line)
        native_doc, native_before, native_body, native_fact = await self.check_saved(native_session, message, native_line)
        await self.delete_session(native_session)
        native_after = await self.live_counts(native_session, native_doc)
        self.assertEqual(native_after, dict(native_before, sessions=0, turns=0))
        self.assertEqual((await self.engine.get_document(native_doc, self.bank, **self.ctx))['original_text'], native_body)
        self.assertEqual((await self.engine.get_memory_unit(self.bank, native_fact, **self.ctx))['text'], native_line)
        # The exact old message ID returns as a fresh turn via native append.
        await self.append(native_session, message, native_line)
        self.assertEqual(await self.db.fetchrow('''SELECT message_id, text FROM session_turns
            WHERE bank_id=$1 AND session_id=$2''', self.bank, native_session), (message, native_line))

        # Guarded path, with a same-ID turn in another session as an isolation control.
        target, keep = 'guarded-target', 'unrelated-peer'
        marker = 'SESSIONERASE1923'
        line, keep_line = f'target / version = {marker}', 'peer / version = SESSIONKEEP1977'
        self.assertTrue(await self.host_append(target, message, line))
        self.assertTrue(await self.host_append(keep, message, keep_line))
        doc, before, _, fact = await self.check_saved(target, message, line)
        keep_before = await self.check_saved(keep, message, keep_line)
        self.assertEqual(len({native_doc, doc, keep_before[0]}), 3)
        keep_jobs = await self.related_jobs(keep, keep_before[0])
        reviewed_jobs = await self.related_jobs(target, doc)
        self.assertTrue(keep_jobs)
        self.assertIn('session_sync', {row['operation_type'] for row in reviewed_jobs})
        self.assertTrue(any(row['operation_type'] != 'session_sync' for row in reviewed_jobs))
        self.assertTrue(all(row['status'] == 'completed' for row in reviewed_jobs))
        await self.engine._llm_recorder.flush()
        tables, initial_markers = await self.marker_counts(marker)
        self.assertTrue({'session_turns', 'documents', 'chunks', 'memory_units', 'async_operations'} <= initial_markers.keys())
        self.assertNotIn('llm_requests', initial_markers)
        self.assertGreater(await self.db.fetchval('SELECT count(*) FROM llm_requests'), 0)

        parent = self.key(target, message)
        child = self.key(target, 'delayed-derivative')
        extra_child = self.key(target, 'late-unseen-derivative')
        delayed_doc = 'test-delayed-session-derivative'
        with PrivacyStore(self.path, self.scope.client) as policy:
            self.assertEqual(policy.guard(child, line, channel='history', sources=[parent]), line)
            with self.assertRaises(PermissionError):
                policy.erase(parent)
            self.assertTrue(policy.allowed(parent))
            result = policy.erase(parent, authorized=True)
            self.assertEqual(result['affected'], 2)
            self.assertFalse(result['online_complete'])
        with PrivacyStore(self.path, self.scope.client, readonly=True) as policy:
            self.assertFalse(policy.allowed(parent))
            self.assertFalse(policy.allowed(child))
            self.assertTrue(policy.allowed(extra_child))
            self.assertFalse(policy.allowed(extra_child, sources=[parent]))
            self.assertTrue(policy.allowed(self.key(keep, message)))
        self.assertEqual(await self.live_counts(target, doc), before)

        await self.delete_session(target)
        after_session = await self.live_counts(target, doc)
        self.assertEqual(after_session, dict(before, sessions=0, turns=0))
        deletion = await self.engine.delete_document(doc, self.bank, **self.ctx)
        self.assertEqual((deletion['document_deleted'], deletion['memory_units_deleted']), (1, 1))
        self.assertIsNone(await self.engine.get_document(doc, self.bank, **self.ctx))
        self.assertIsNone(await self.engine.get_memory_unit(self.bank, fact, **self.ctx))
        after_document = await self.live_counts(target, doc)
        self.assertEqual(after_document, dict.fromkeys(before, 0))
        _, after_document_markers = await self.marker_counts(marker)
        self.assertEqual(set(after_document_markers), {'async_operations'})
        for row in reviewed_jobs:
            self.assertTrue((await self.engine.delete_operation(self.bank, row['operation_id'], **self.ctx))['success'])
        self.assertFalse(await self.related_jobs(target, doc))

        # Spy on both dispatch boundaries while still calling the real engine if
        # permitted. The blocked inputs must never reach either boundary.
        with (patch.object(self.sessions, 'append', wraps=self.sessions.append) as append,
              patch.object(self.engine, 'submit_async_retain', wraps=self.engine.submit_async_retain) as retain):
            blocked = {
                'original': not await self.host_append(target, message, line),
                'knownDerivative': not await self.host_retain_delayed(child, parent, line, delayed_doc),
                'newDerivative': not await self.host_retain_delayed(extra_child, parent, line, delayed_doc),
            }
            self.assertTrue(all(blocked.values()))
            append.assert_not_called()
            retain.assert_not_called()
            engine_calls = dict(append=append.call_count, retain=retain.call_count)
        with PrivacyStore(self.path, self.scope.client, readonly=True) as policy:
            self.assertFalse(policy.allowed(extra_child))
        self.assertIsNone(await self.engine.get_document(delayed_doc, self.bank, **self.ctx))
        after_replay = await self.live_counts(target, doc)
        self.assertEqual(after_replay, after_document)
        self.assertEqual(await self.check_saved(keep, message, keep_line), keep_before)
        self.assertEqual(await self.related_jobs(keep, keep_before[0]), keep_jobs)
        self.assertTrue(await self.host_append(target, 'message-2', 'fresh / version = SESSIONFRESH1994'))
        await self.check_saved(target, 'message-2', 'fresh / version = SESSIONFRESH1994')
        await self.engine._llm_recorder.flush()
        final_tables, final_markers = await self.marker_counts(marker)
        self.assertEqual(final_tables, tables)
        self.assertEqual(final_markers, {})
        self.evidence.append(dict(
            scenario='M099', providers='scripted', traceMode='metadata', tablesScanned=tables,
            sessionDeletionOnly=dict(before=native_before, after=native_after, nativeReplayAccepted=True),
            guardedSessionDeletion=dict(
                before=before, beforeMarkers=initial_markers, afterSession=after_session,
                afterDocument=after_document, afterDocumentMarkers=after_document_markers,
                terminalJobsRemoved=len(reviewed_jobs), afterReplay=after_replay, finalMarkers=final_markers,
                blockedReplay=blocked, engineCallsForReplay=engine_calls, exclusionsCommittedBeforeDelete=2,
                unrelatedPreserved=True, newTurnAccepted=True,
            ),
        ))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(SessionErasure, __doc__, metadata=True)
