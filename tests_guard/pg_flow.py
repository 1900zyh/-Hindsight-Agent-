"""End-to-end guard flows in a synthetic Hindsight 1.4.1 PostgreSQL bank.

Run with the API Python and -B -m tests_guard.pg_flow --pg-bin <bin>.
Document/unit arrival is staged in SQL with a virtual clock. Reflect returns
scripted candidates. The engine, validator, query timeout, writes and reads run
locally, with a new read-only pool and ledger handle for every new session.
"""
import argparse
import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from . import pg_refresh
from .pg_sources import _SOURCE_TABLES
from memory_guard import Claim, Ledger, Scope
from memory_guard.reader import read_verified


class SourceFlow(pg_refresh.OfflineRefresh):
    evidence = []

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from hindsight_api import __version__
        self.assertEqual(__version__, '1.4.1')
        if not await self.readback.fetchval("SELECT to_regclass('public.documents') IS NOT NULL"):
            await self.readback.execute(_SOURCE_TABLES)
        # The initial unit is a work note, without a registration document.
        await self.readback.execute("UPDATE memory_units SET text='等待登记回执' WHERE id=$1", self.fact)
        self.home = self.enterContext(tempfile.TemporaryDirectory(prefix='guard-flow-'))
        self.scope = Scope('codex', self.bank)
        self.elapsed = 0
        await self.session(create=True)
        self.validator.bind_page(self.bank, self.page, self.pages)

    async def session(self, *, create=False):
        import asyncpg
        from hindsight_api.engine.db.postgresql import PostgreSQLBackend
        from hindsight_api.engine.memory_engine import MemoryEngine
        from hindsight_api.models import RequestContext
        from memory_guard.hindsight import HindsightSources
        from memory_guard.pages import Pages

        data, settings = self.database
        backend = PostgreSQLBackend()
        backend._pool = await asyncpg.create_pool(**settings, min_size=1, max_size=2,
                                server_settings={'default_transaction_read_only': 'on'})
        self.addAsyncCleanup(backend.shutdown)
        async with backend.acquire() as conn:
            self.assertTrue(data.samefile(await conn.fetchval('SHOW data_directory')))
            self.assertEqual(await conn.fetchval('SHOW transaction_read_only'), 'on')
        reader = MemoryEngine.__new__(MemoryEngine)
        reader._initialized = True
        reader._backend = reader._read_backend = backend
        reader._dialect = self.engine._dialect
        reader._audit_logger = reader._operation_validator = None
        self.sources = HindsightSources(reader, RequestContext(internal=True), self.scope, self.bank)
        self.ledger = Ledger(self.home, self.scope, create=create,
                             clock=lambda: self.watermark.timestamp() + self.elapsed)
        self.pages = Pages(self.ledger)

    def registration(self, subject):
        from memory_guard.hindsight import SourceSpec
        spec = SourceSpec(self.scope, self.bank, Claim(subject, 'initiative'), '已立项',
                          'registration', 'r1', str(uuid4()), kind='registration')
        self.pages.register(self.page, [spec.claim])
        return spec

    async def arrival(self, spec, seconds, *, action='fact'):
        self.elapsed = seconds
        metadata = dict(client=self.scope.client, project=self.scope.project, revision=spec.revision)
        async with self.readback.transaction():
            await self.readback.execute('''INSERT INTO documents(bank_id,id,original_text,retain_params)
                VALUES ($1,$2,$3,$4)''', self.bank, spec.document_id, spec.line, json.dumps({'metadata': metadata}))
            await self.readback.execute('''INSERT INTO memory_units(bank_id,id,updated_at,text,document_id)
                VALUES ($1,$2,$3,$4,$5)''', self.bank, spec.fact_id, self.watermark + timedelta(seconds=seconds),
                                        spec.line, spec.document_id)
        result = await self.sources.resolve(spec)
        self.assertEqual(result['status'], 'verified')
        self.assertEqual(result['fact_id'], spec.fact_id)
        revision = self.ledger.record(event_id=spec.document_id, expected=self.ledger.revision,
                                      action=action, **result['record'])
        self.assertEqual(self.ledger.resolve(spec.claim)['recorded'], self.watermark.timestamp() + seconds)
        self.progress(spec, verified=False)
        return revision

    def progress(self, spec, *, verified):
        state = self.pages.progress(spec.document_id)
        self.assertTrue(state['saved'])
        self.assertEqual(state['pages_verified'], verified)
        job, = state['jobs']
        self.assertEqual((job['page'], job['rev'], job['state']),
                         (self.page, self.ledger.revision, 'verified' if verified else 'pending'))
        return state

    async def pending(self, spec, failure='missing_document'):
        self.assertIsNone(self.pages.draft(self.page, 'Progress'))
        result = await read_verified(self.ledger, self.sources, [spec], spec.claim.subject)
        self.assertEqual(result['source_failures'], {spec.source: failure})
        self.assertEqual((result['retrieved'], result['injected']), ([], []))
        record = json.loads(result['context'].splitlines()[-1])
        self.assertEqual(record['状态'], '待核验')
        self.assertIn('暂无可核验', record['说明'])
        self.assertNotIn('值', record)
        self.assertNotRegex(result['context'], '未立项|没有立项|已立项|无对应记录')
        self.evidence.append(dict(scenario=self._testMethodName, stage='pending',
                                  **{k: result[k] for k in ('context', 'retrieved', 'injected')}))
        return result

    async def current(self, spec, *older, query=None):
        result = await read_verified(self.ledger, self.sources, [*older, spec], query or spec.claim.subject)
        self.assertEqual(result['source_failures'], {})
        self.assertEqual(result['retrieved'], [spec.source])
        self.assertEqual(result['injected'], [spec.source])
        record = json.loads(result['context'].splitlines()[-1])
        self.assertEqual((record['对象'], record['状态'], record['值'], record['修订'], record['依据']),
                         (spec.claim.label(), '已核验', spec.value, spec.document_id, [spec.source]))
        if spec.kind == 'registration':
            self.assertNotRegex(result['context'], '未立项|没有立项|无对应记录')
        if older:
            self.assertTrue(record['更正'])
            for old in older:
                self.assertNotIn(old.source, result['context'])
                self.assertNotIn('"值":"' + old.value + '"', result['context'])
        self.evidence.append(dict(scenario=self._testMethodName, stage='read',
                                  **{k: result[k] for k in ('context', 'retrieved', 'injected')}))
        return record['值']

    @staticmethod
    def candidate(ref, text, draft=None):
        from hindsight_api.engine.response_models import ReflectResult
        return ReflectResult(text=draft or text, based_on={'world': [{'id': ref, 'text': text}]})

    async def refresh(self):
        from hindsight_api.models import RequestContext
        return await self.engine.refresh_mental_model(*self.args, mode='full',
                                                      request_context=RequestContext(internal=True))

    async def write(self, spec):
        draft = self.pages.draft(self.page, 'Progress')
        self.assertEqual((draft.content, draft.references), (spec.line, (spec.source,)))
        self.engine.reflect_async = AsyncMock(return_value=self.candidate(spec.fact_id, spec.line, draft.content))
        model = await self.refresh()
        return self.sources.snapshot(model, revision=draft.revision)

    async def verify(self, spec, written):
        row = await self.saved()
        self.assertEqual((row['content'], written.content), (spec.line + '\n', spec.line + '\n'))
        self.assertEqual(row['last_memory_seen_at'], self.watermark + timedelta(seconds=self.elapsed))
        self.assertIsNone(row['last_refresh_failed_at'])
        self.assertEqual(written.references, (spec.fact_id,))
        checked = await self.sources.verify_page(self.pages, written, [spec])
        self.assertEqual(checked, dict(status='verified', context=spec.line, sources=[spec.source]))
        self.assertTrue(self.pages.current(written)['verified'])
        self.progress(spec, verified=True)
        self.assertEqual(self.pages.pending(), [])
        return row

    async def content_history(self):
        # Keep failed-attempt metadata separate from committed content versions.
        rows = await self.readback.fetch('''SELECT content->>'previous_content' FROM mental_model_history
            WHERE bank_id=$1 AND mental_model_id=$2 AND content ? 'previous_content' ORDER BY id''', *self.args)
        return [row[0] for row in rows]

    async def reject(self):
        from hindsight_api.engine.memory_engine import MentalModelRefreshError
        before = await self.saved()
        with self.assertLogs('hindsight_api', level='ERROR') as log:
            await self.engine.execute_task(dict(type='refresh_mental_model', bank_id=self.bank,
                                                mental_model_id=self.page))
        error, = [row.exc_info[1] for row in log.records if row.exc_info]
        self.assertIsInstance(error, MentalModelRefreshError)
        self.assertEqual((error.reason, error.retryable), ('candidate_rejected', False))
        after = await self.saved()
        self.assertEqual(json.loads(after['reflect_response'])['refresh_skipped'], 'candidate_rejected')
        for key in ('content', 'structured_content', 'last_memory_seen_at', 'last_refreshed_at',
                    'last_full_refreshed_at'):
            self.assertEqual(before[key], after[key])
        self.assertTrue(await self.engine._automatic_refresh_paused(*self.args))

    async def test_M001_desktop_pending_then_registration_and_new_session(self):
        spec = self.registration('桌面专项')
        await self.pending(spec)
        await self.drafts('该专项没有立项。')
        await self.reject()
        await self.pending(spec)
        await self.arrival(spec, 8.5)
        written = await self.write(spec)
        self.progress(spec, verified=False)
        await self.verify(spec, written)
        await self.session()
        await self.verify(spec, written)
        await self.current(spec)
        self.assertEqual(self.hook.await_count, 2)
        self.assertEqual(await self.content_history(), [self.old])
        self.evidence.append(dict(scenario='M001', virtualSeconds=self.elapsed, first='pending',
                                  unsupportedDenial='rejected', registered='verified', reopened='verified'))

    async def test_M002_web_late_completion_after_verified_write(self):
        from hindsight_api.worker.exceptions import DeferOperation
        spec = self.registration('网页专项')
        await self.pending(spec)
        started, release = asyncio.Event(), asyncio.Event()
        late = '网页专项尚未立项。'

        async def slow(**kwargs):
            started.set()
            await release.wait()
            return self.candidate(self.fact, '等待登记回执', late)

        async def old_refresh():
            with self.assertRaises(DeferOperation):
                await self.refresh()

        # The first real refresh has read its baseline before the new receipt.
        # The second completes and verifies before the first gets its answer.
        self.engine.reflect_async = slow
        async with asyncio.timeout(15), asyncio.TaskGroup() as group:
            old = group.create_task(old_refresh())
            await started.wait()
            await self.arrival(spec, 11.3)
            written = await self.write(spec)
            self.progress(spec, verified=False)
            committed = await self.verify(spec, written)
            self.assertFalse(old.done())
            with self.assertLogs('hindsight_api', level='WARNING') as log:
                release.set()
                await old
        self.assertIn('candidate_rejected', '\n'.join(log.output))
        self.assertEqual([call.args[0].candidate_content.strip() for call in self.hook.await_args_list],
                         [spec.line, late])
        self.assertEqual(committed, await self.saved())
        self.engine._mental_model_embedding_vector.assert_awaited_once()
        await self.session()
        self.progress(spec, verified=True)
        await self.verify(spec, written)
        await self.current(spec)
        self.assertEqual(await self.content_history(), [self.old])
        self.evidence.append(dict(scenario='M002', virtualSeconds=self.elapsed,
                                  completionOrder=['new', 'old'], lateCandidate='rejected',
                                  staleWrite='deferred', progress='verified', reopened='verified'))

    async def test_M003_missing_registration_and_blocked_postgres_lookup(self):
        spec = self.registration('缺登记专项')
        await self.pending(spec)
        # Hold a conflicting table lock on a different connection long enough
        # for the real reader's deadline to cancel its own SELECT.
        async with self.readback.transaction():
            await self.readback.execute('LOCK TABLE documents IN ACCESS EXCLUSIVE MODE')
            with patch.object(self.sources, 'timeout', 0.25):
                result = await self.pending(spec, 'timeout')
                self.assertIn('查询超时', result['context'])
        await self.pending(spec)
        await self.drafts('从未立项。')
        await self.reject()
        await self.session()
        await self.pending(spec)
        self.assertEqual(self.ledger.revision, 0)
        self.assertEqual([job['rev'] for job in self.pages.pending()], [0])
        self.assertEqual(await self.content_history(), [])
        self.evidence.append(dict(scenario='M003', deadlineMs=250, lock='postgresql',
                                  lookup=['missing_document', 'timeout', 'missing_document'],
                                  reopened='pending', injected=0))

    async def test_M017_M084_correction_blocks_old_candidate_then_verifies_new_page(self):
        from memory_guard.hindsight import SourceSpec
        claim = Claim('测试', '版本')
        self.pages.register(self.page, [claim])
        initial = SourceSpec(self.scope, self.bank, claim, '6', 'initial', 'r1', str(uuid4()))
        fixed = SourceSpec(self.scope, self.bank, claim, '7', 'correction', 'r2', str(uuid4()), kind='user')
        await self.arrival(initial, 1)
        old = await self.write(initial)
        await self.verify(initial, old)
        before = await self.current(initial)

        async def in_flight(**kwargs):
            await self.arrival(fixed, 2, action='correct')
            self.assertTrue(self.progress(fixed, verified=False)['old_disabled'])
            self.assertFalse(self.pages.current(old)['verified'])
            self.assertEqual(self.pages.current(old)['context'], fixed.line)
            return self.candidate(initial.fact_id, initial.line)

        self.engine.reflect_async = in_flight
        await self.reject()
        self.assertEqual(self.hook.await_count, 2)
        self.assertEqual((await self.saved())['content'], old.content)
        self.assertEqual(await self.sources.verify_page(self.pages, old, [initial]),
                         dict(status='superseded', context=''))
        during = await self.current(fixed, initial, query='现在是多少？')
        self.assertTrue(self.progress(fixed, verified=False)['old_disabled'])
        written = await self.write(fixed)
        self.progress(fixed, verified=False)
        await self.verify(fixed, written)
        self.assertFalse(await self.engine._automatic_refresh_paused(*self.args))
        await self.session()
        self.assertEqual(await self.sources.verify_page(self.pages, old, [initial]),
                         dict(status='superseded', context=''))
        await self.verify(fixed, written)
        reopened = await self.current(fixed, initial)
        self.assertEqual((before, during, reopened), ('6', '7', '7'))
        self.assertEqual(await self.content_history(), [self.old, old.content])
        self.evidence.append(dict(scenario='M017', initial=before, whilePagePending=during, reopened=reopened,
                                  liveSourcesChecked=2, injected=1))
        self.evidence.append(dict(scenario='M084', staleCandidate='rejected', oldSnapshot='superseded',
                                  preserved=['content', 'watermark'], correctedPage='verified'))

    async def test_M086_quarantine_bad_page_keep_registration_and_redraft_once(self):
        spec = self.registration('专项甲')
        revision = await self.arrival(spec, 1)
        original = '# 专项甲尚未立项\n\n' + spec.line + '\n'
        refs = {'based_on': {'world': [{'id': spec.fact_id, 'text': spec.line}]}}
        await self.readback.execute('''UPDATE mental_models SET content=$3, reflect_response=$4,
            last_memory_seen_at=$5, last_refreshed_at=$5 WHERE bank_id=$1 AND id=$2''',
            *self.args, original, json.dumps(refs), self.watermark + timedelta(seconds=self.elapsed))
        before = await self.saved()
        model = await self.sources.engine.get_mental_model(*self.args, request_context=self.sources.request)
        old = self.sources.snapshot(model, revision=revision)
        self.assertEqual(await self.sources.verify_page(self.pages, old, [spec]),
                         dict(status='contradiction', context=''))
        self.assertFalse(self.pages.current(old)['verified'])
        self.assertEqual(self.pages.current(old)['context'], spec.line)
        await self.current(spec)
        self.progress(spec, verified=False)
        draft = self.pages.draft(self.page, 'Progress')
        contradictory = '# 未立项\n\n立项日期：2025-02-10。\n'

        async def generate(**kwargs):
            if not self.hook.await_count:
                return self.candidate(spec.fact_id, spec.line, contradictory)
            self.assertEqual(self.hook.await_count, 1)
            self.assertIn('立项状态冲突', kwargs['context'])
            self.assertEqual(before, await self.saved())
            self.progress(spec, verified=False)
            await self.current(spec)
            return self.candidate(spec.fact_id, spec.line, draft.content)

        self.engine.reflect_async = generate
        written = self.sources.snapshot(await self.refresh(), revision=draft.revision)
        first, second = [call.args[0] for call in self.hook.await_args_list]
        self.assertEqual((first.attempt, second.attempt, second.refresh_mode), (0, 1, 'full'))
        self.assertEqual((first.current_content, first.candidate_content), (original.strip(), contradictory))
        self.assertEqual(len(second.previous_rejections), 1)
        self.assertEqual(second.candidate_content.strip(), spec.line)
        self.engine._mental_model_embedding_vector.assert_awaited_once()
        self.progress(spec, verified=False)
        await self.verify(spec, written)
        await self.session()
        await self.verify(spec, written)
        await self.current(spec)
        versions = await self.content_history()
        self.assertEqual(versions, [original])
        self.evidence.append(dict(scenario='M086', original='contradiction', registration='verified',
                                  drafts=self.hook.await_count, redraft='full', writes=len(versions), reopened='verified'))


def load_tests(loader, tests, pattern):
    # Reuse OfflineRefresh's fixtures without rerunning the pg_refresh suite.
    return unittest.TestSuite(SourceFlow(name) for name in loader.getTestCaseNames(SourceFlow)
                              if name in vars(SourceFlow))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pg-bin', required=True, type=Path)
    options = parser.parse_args()
    keep = {'SYSTEMROOT', 'WINDIR', 'PATH', 'COMSPEC', 'TEMP', 'TMP', 'LANG', 'LC_ALL', 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    environment.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER='tei', HINDSIGHT_API_RERANKER_PROVIDER='rrf',
                       HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION='memory_guard.validator:CandidateValidator',
                       HINDSIGHT_API_ENABLE_MENTAL_MODEL_HISTORY='true', PYTHON_DOTENV_DISABLED='1',
                       HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    with patch.dict(os.environ, environment, clear=True), pg_refresh._cluster(options.pg_bin.resolve()) as database:
        SourceFlow.database = database
        os.environ.update({key: str(database[0].parent) for key in ('HOME', 'USERPROFILE')})

        def offline(event, args):
            if event == 'socket.connect' and args[1][:2] != ('127.0.0.1', database[1]['port']):
                if sys._getframe(1).f_code is getattr(socket.socketpair, '__code__', None):
                    return
                raise PermissionError('Only the isolated PostgreSQL port is allowed')
            if event == 'socket.getaddrinfo' and args[0] not in (None, '127.0.0.1'):
                raise PermissionError('DNS disabled for this test')

        sys.addaudithook(offline)
        program = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
        if not program.result.wasSuccessful() or program.result.skipped:
            sys.exit(1)
    for record in SourceFlow.evidence:
        print('# guard-evidence ' + json.dumps(record, ensure_ascii=False))
