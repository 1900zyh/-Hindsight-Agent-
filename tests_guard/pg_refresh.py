"""Hindsight 1.4.1 offline integration test with an ephemeral PostgreSQL cluster.

Run with the API environment's Python:
    python -B -m tests_guard.pg_refresh --pg-bin <PostgreSQL bin directory>

No server entry point, user configuration, existing cluster or external provider
is used. All data is synthetic. Only the SQL columns needed here are created.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4


@contextmanager
def _cluster(binaries: Path):
    """Always create a new data directory. No connection string is accepted."""
    suffix = ".exe" if os.name == "nt" else ""
    initdb, pg_ctl = (binaries / (name + suffix) for name in ("initdb", "pg_ctl"))
    with tempfile.TemporaryDirectory(prefix="guard-pg-") as folder:
        data = Path(folder, "cluster")
        secret = Path(folder, "pw")
        password = secrets.token_urlsafe(24)
        secret.write_text(password + "\n", encoding="ascii")
        secret.chmod(0o600)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]

        def run(*args):
            # pg_ctl's background server inherits handles on Windows. A pipe
            # would wait for EOF until the server is stopped.
            with tempfile.TemporaryFile(dir=folder) as output:
                result = subprocess.run(args, cwd=folder, timeout=45, stdin=subprocess.DEVNULL,
                                        stdout=output, stderr=output,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if result.returncode:
                    output.seek(0)
                    raise RuntimeError(output.read().decode(errors="replace"))

        run(initdb, "-D", data, "-U", "guard_test", "--no-locale", "-E", "UTF8", "--no-sync",
            "-A", "scram-sha-256", "--pwfile", secret)
        secret.unlink()
        ctl = (pg_ctl, "-D", data, "-w", "-t", "30")
        try:
            run(*ctl, "-l", Path(folder, "pg.log"), "-o", f"-h 127.0.0.1 -p {port} -c shared_buffers=16MB", "start")
            yield data, dict(host="127.0.0.1", port=port, database="postgres", user="guard_test",
                             password=password, ssl=False, command_timeout=10)
        finally:
            if (data / "postmaster.pid").exists():
                run(*ctl, "-m", "fast", "stop")


_SCHEMA = """
CREATE TABLE banks (bank_id text PRIMARY KEY, internal_id uuid DEFAULT gen_random_uuid());
CREATE TABLE knowledge_pages (bank_id text, mental_model_id text);
CREATE TABLE mental_models (
    bank_id text, id text, name text, source_query text, content text,
    last_refreshed_at timestamptz, last_memory_seen_at timestamptz, last_refresh_failed_at timestamptz,
    last_full_refreshed_at timestamptz, created_at timestamptz DEFAULT now(), tags text[] DEFAULT '{}',
    reflect_response jsonb, max_tokens integer DEFAULT 1000, trigger jsonb DEFAULT '{}',
    structured_content jsonb, last_refreshed_source_query text, embedding text, PRIMARY KEY(bank_id, id)
);
CREATE TABLE mental_model_history (
    id bigserial PRIMARY KEY, bank_id text, mental_model_id text, content jsonb, changed_at timestamptz
);
CREATE TABLE memory_units (
    bank_id text, id uuid PRIMARY KEY, updated_at timestamptz, text text, fact_type text DEFAULT 'world'
);
"""


class OfflineRefresh(unittest.IsolatedAsyncioTestCase):
    database = None
    evidence = []

    async def asyncSetUp(self):
        if not self.database:
            self.skipTest("Run this test via python -m tests_guard.pg_refresh --pg-bin <directory>")
        # Importing the API and its bundled tokenizer is slower than the
        # asyncio test runner's 100 ms threshold on a cold start.
        asyncio.get_running_loop().slow_callback_duration = 10
        import asyncpg
        from hindsight_api.config import get_config
        from hindsight_api.engine.memory_engine import MemoryEngine
        from hindsight_api.engine.sql.postgresql import PostgreSQLDialect
        from hindsight_api.extensions.loader import load_extension
        from hindsight_api.extensions.operation_validator import OperationValidatorExtension
        from hindsight_api.extensions.validator_instrumentation import instrument_operation_validator
        from hindsight_api.models import RequestContext

        data, settings = self.database
        self.readback = await asyncpg.connect(**settings)
        self.addAsyncCleanup(self.readback.close)
        actual = await self.readback.fetchval("SHOW data_directory")
        self.assertTrue(data.samefile(actual))
        pool = await asyncpg.create_pool(**settings, min_size=1, max_size=3)
        self.addAsyncCleanup(pool.close)
        if not await self.readback.fetchval("SELECT to_regclass('public.mental_models') IS NOT NULL"):
            await self.readback.execute(_SCHEMA)
        self.bank, self.page, self.fact = (str(uuid4()) for _ in range(3))
        self.args = (self.bank, self.page)
        self.request = RequestContext(internal=True)
        self.old = "# Progress\n\n等待新回执。"
        self.watermark = datetime(2025, 2, 10, tzinfo=timezone.utc)
        await self.readback.execute("INSERT INTO banks (bank_id) VALUES ($1)", self.bank)
        await self.readback.execute("""
            INSERT INTO mental_models (bank_id, id, name, source_query, content, structured_content,
                last_refreshed_at, last_memory_seen_at, last_full_refreshed_at, reflect_response)
            VALUES ($1, $2, 'Progress', 'Synthetic status', $3, '{"sections": []}',
                    '2025-02-01', '2025-02-01', '2025-02-01', '{"based_on": {},"structured_output":{"old":true}}')
        """, *self.args, self.old)
        await self.readback.execute("""
            INSERT INTO memory_units (bank_id, id, updated_at, text) VALUES ($1, $2, $3, $4)
        """, self.bank, self.fact, self.watermark, "2025-02-10 已立项。v2 已部署。")

        # Bypass service startup (providers, migrations, listeners). The actual
        # execution, rendering, validator, worker failure handling and writes run.
        self.engine = MemoryEngine.__new__(MemoryEngine)
        self.engine._initialized = True
        self.engine._backend = pool
        self.engine._dialect = PostgreSQLDialect()
        self.engine._audit_logger = None
        self.engine._config_resolver = SimpleNamespace(resolve_full_config=AsyncMock(return_value=get_config()))
        validator = load_extension("OPERATION_VALIDATOR", OperationValidatorExtension)
        self.engine._operation_validator = instrument_operation_validator(validator)
        self.validator = validator
        self.hook = AsyncMock(wraps=validator.validate_mental_model_candidate)
        validator.validate_mental_model_candidate = self.hook
        self.engine._mental_model_embedding_vector = AsyncMock(return_value=None)

    async def drafts(self, *texts):
        from hindsight_api.engine.response_models import ReflectResult

        fact = await self.readback.fetchval("SELECT text FROM memory_units WHERE id = $1", self.fact)
        source = {"world": [{"id": self.fact, "text": fact}]}
        self.engine.reflect_async = AsyncMock(side_effect=[ReflectResult(text=t, based_on=source) for t in texts])

    async def saved(self):
        # Deliberately use another connection, outside the engine's pool.
        return await self.readback.fetchrow("""
            SELECT bank_id, id, name, content, structured_content, last_memory_seen_at, last_refreshed_at,
                   last_full_refreshed_at, last_refresh_failed_at, reflect_response
            FROM mental_models WHERE bank_id = $1 AND id = $2
        """, *self.args)

    async def test_M041_five_real_delta_appends_check_the_merged_document(self):
        from hindsight_api.engine.reflect.structured_doc import canonical_document

        seed = canonical_document("# Progress\n\n没有对应的独立专项记录。")
        await self.readback.execute("""
            UPDATE mental_models SET content = $3, structured_content = $4
            WHERE bank_id = $1 AND id = $2
        """, *self.args, seed.markdown, seed.structure.model_dump_json())
        self.engine._reflect_decision_model = lambda: None
        self.engine._mental_model_refresh_llm_override = None
        llm = SimpleNamespace(call=AsyncMock())
        self.engine._reflect_llm_config = SimpleNamespace(with_config=lambda *a, **kw: llm)
        additions = ("已确定范围。", "已分配负责人。", "已提交方案。", "进度已更新。", "本专项已立项。")
        corrected = "# Progress\n\n本专项已立项。\n"
        for index, text in enumerate(additions):
            await self.readback.execute("UPDATE memory_units SET updated_at=$2 WHERE id=$1",
                                        self.fact, self.watermark + timedelta(seconds=index))
            await self.drafts(text, corrected)
            operation = {"op": "append_block", "section_id": seed.structure.sections[0].id, "text": text}
            llm.call.return_value = SimpleNamespace(content=json.dumps({"operations": [operation]}))
            await self.engine.refresh_mental_model(*self.args, mode="delta", request_context=self.request)
            if index < 4:
                self.assertIn(text, (await self.saved())["content"])

        self.assertEqual(5, llm.call.await_count)
        calls = [call.args[0] for call in self.hook.await_args_list]
        self.assertEqual(["delta"] * 5 + ["full"], [ctx.refresh_mode for ctx in calls])
        self.assertIn("没有对应的独立专项记录", calls[4].candidate_content)
        for text in additions:
            self.assertIn(text, calls[4].candidate_content)
        self.assertEqual(1, calls[5].attempt)
        self.assertEqual(corrected, (await self.saved())["content"])

    async def test_M042_keep_dated_history_alongside_current_status(self):
        history = "# v2 已部署\n\n2025-02-09 v2 未部署。2025-02-10 v2 已部署。\n"
        await self.readback.execute("UPDATE memory_units SET text=$2 WHERE id=$1", self.fact, history)
        await self.drafts(history)
        await self.engine.refresh_mental_model(*self.args, mode="full", request_context=self.request)
        self.hook.assert_awaited_once()
        self.assertEqual(history, (await self.saved())["content"])

    async def test_M041_M042_M043_shadow_then_separate_writes(self):
        # Measure unbound candidate filtering with the same scripted provider replies.
        from memory_guard.evaluation import ratio
        from memory_guard.ledger import fingerprint
        from memory_guard.validator import check_candidate
        from hindsight_api.engine.response_models import ReflectResult
        from hindsight_api.engine.memory_engine import MentalModelRefreshError

        examples = [
            ('registration', '已立项。', '# 没有独立专项记录\n\n本专项已立项。', True),
            ('production', 'v2 已部署。', '# v2 未部署\n\nv2 已部署。', True),
            ('withdrawal', '已撤回。', '# 未撤回\n\n资料已正式撤回。', True),
            ('acceptance', '验收通过。', '# 未通过验收\n\n验收通过。', True),
            ('dated', '今天已部署。', '2025年1月1日未部署。当前已部署。', False),
            ('rollback', '生产已回退。', '2025年1月1日已部署。现在尚未部署。', False),
            ('scope', '前端已部署。', '前端已部署。后端未部署。', False),
            ('staging', '测试已部署。', '测试环境已部署。生产环境未部署。', False),
            ('version', 'v2 已部署。', 'v1 未部署，v2 已部署。', False),
            ('different', '甲系统已部署。', '甲系统已部署。乙系统尚未部署。', False),
            ('question', '已立项。', '是否未立项？现已立项。', False),
            ('citation', '已撤回。', '> 未撤回。\n\n现已撤回。', False),
        ]
        # All expected labels are fixed before the first call. During shadow
        # evaluation the candidate judgment never replaces the baseline.
        before = await self.saved()
        shadow = [(name, bool(check_candidate('Progress', draft))) for name, _, draft, _ in examples]
        self.assertEqual(before, await self.saved())
        self.hook.assert_not_awaited()
        self.assertEqual(shadow, [(k, blocked) for k, _, _, blocked in examples])
        other = OfflineRefresh()
        other.database = self.database
        other.addAsyncCleanup = self.addAsyncCleanup  # Both pools belong to this one test.
        await other.asyncSetUp()
        other.engine._operation_validator = None
        self.assertNotEqual(self.bank, other.bank)
        self.assertNotEqual(self.fact, other.fact)
        records = []

        async def refresh(side, fact_text, draft):
            await side.readback.execute('UPDATE memory_units SET text=$2 WHERE id=$1', side.fact, fact_text)
            prior = await side.saved()
            side.engine.reflect_async = AsyncMock(return_value=ReflectResult(
                text=draft, based_on={'world': [{'id': side.fact, 'text': fact_text}]}))
            try:
                await side.engine.refresh_mental_model(*side.args, mode='full', request_context=side.request)
            except MentalModelRefreshError as exc:
                self.assertEqual(exc.reason, 'candidate_rejected')
                rejected = True
            else:
                rejected = False
            saved = await side.saved()
            if rejected:
                self.assertEqual(prior['content'], saved['content'])
                self.assertEqual(prior['last_memory_seen_at'], saved['last_memory_seen_at'])
                self.assertEqual('candidate_rejected', json.loads(saved['reflect_response'])['refresh_skipped'])
                # Only a worker's terminal failure sets the automatic pause
                # stamp. Direct rejected refreshes must preserve that stamp.
                self.assertEqual(prior['last_refresh_failed_at'], saved['last_refresh_failed_at'])
            else:
                self.assertEqual(saved['content'].strip(), draft)
                source, = json.loads(saved['reflect_response'])['based_on']['world']
                self.assertEqual(source['id'], side.fact)
            return dict(rejected=rejected, calls=side.engine.reflect_async.await_count, source=side.fact,
                        stored=fingerprint(saved['content']), prior=fingerprint(prior['content']))

        for (name, original, draft, conflict), (_, decision) in zip(examples, shadow, strict=True):
            pair = refresh(other, original, draft), refresh(self, original, draft)
            if conflict:
                # The direct refresh method warns and raises. The separate
                # execute_task path logs a worker error (tested below).
                with self.assertLogs('hindsight_api', level='WARNING') as logs:
                    baseline, candidate = await asyncio.gather(*pair)
                self.assertTrue(any(self.page in line and 'candidate_rejected' in line for line in logs.output))
            else:
                baseline, candidate = await asyncio.gather(*pair)
            self.assertFalse(baseline['rejected'])
            self.assertEqual(candidate['rejected'], conflict)
            self.assertEqual(candidate['calls'], 2 if conflict else 1)
            records.append(dict(name=name, input=fingerprint([original, draft]), expectedReject=conflict,
                                shadowReject=decision, original=baseline, candidate=candidate))
        safe = [x for x in records if not x['expectedReject']]
        bad = [x for x in records if x['expectedReject']]
        self.evidence.append(dict(scenario='M043', engine='1.4.1', provider='scripted', separateBanks=True,
            dataset=fingerprint(examples), measurements=records,
            falseRejection=ratio(sum(x['candidate']['rejected'] for x in safe), len(safe)),
            missedConflict=ratio(sum(not x['candidate']['rejected'] for x in bad), len(bad))))

    async def test_M043_M044_preview_reject_preserve_and_explicit_recovery(self):
        bad = "# v2 未部署\n\nv2 已部署。\n"
        good = "# v2 已部署\n\n此前未部署，今天已部署。\n"
        await self.drafts(bad, bad, bad, good)
        before = await self.saved()
        preview = await self.engine.dry_run_refresh_mental_model(*self.args, request_context=self.request)
        self.assertEqual(bad, preview.preview_content)
        self.hook.assert_not_awaited()
        self.assertEqual(before, await self.saved())

        task = {"bank_id": self.bank, "mental_model_id": self.page, "type": "refresh_mental_model"}
        with self.assertLogs("hindsight_api", level="ERROR"):
            await self.engine.execute_task(task)
        self.assertEqual([0, 1], [call.args[0].attempt for call in self.hook.await_args_list])
        self.assertEqual(1, len(self.hook.await_args_list[1].args[0].previous_rejections))
        self.assertIn("部署状态冲突", self.engine.reflect_async.await_args.kwargs["context"])
        rejected = await self.saved()
        for column in ("content", "structured_content", "last_memory_seen_at", "last_refreshed_at", "last_full_refreshed_at"):
            self.assertEqual(before[column], rejected[column])
        reason = json.loads(rejected["reflect_response"])
        self.assertEqual("candidate_rejected", reason["refresh_skipped"])
        self.assertEqual({"old": True}, reason["structured_output"])
        self.assertEqual({}, reason["based_on"])
        self.assertTrue(await self.engine._automatic_refresh_paused(*self.args))
        self.assertIsNotNone(rejected['last_refresh_failed_at'])

        await self.engine.refresh_mental_model(*self.args, mode="full", request_context=self.request)
        fixed = await self.saved()
        self.assertEqual(good, fixed["content"])
        self.assertEqual(self.watermark, fixed["last_memory_seen_at"])
        self.assertGreater(fixed["last_refreshed_at"], before["last_refreshed_at"])
        self.assertFalse(await self.engine._automatic_refresh_paused(*self.args))
        self.assertIsNone(fixed['last_refresh_failed_at'])
        history = await self.readback.fetchval("""
            SELECT content->>'failure_reason' FROM mental_model_history
            WHERE bank_id = $1 AND mental_model_id = $2 AND content->>'kind' = 'refresh_failed'
        """, *self.args)
        self.assertEqual("candidate_rejected", history)

    async def test_M084_bound_page_rejects_late_draft_before_sql_write(self):
        from hindsight_api.engine.response_models import ReflectResult
        from memory_guard import Claim, Ledger, Scope
        from memory_guard.pages import Pages

        with tempfile.TemporaryDirectory() as home:
            ledger = Ledger(home, Scope('codex', self.bank), create=True)
            pages = Pages(ledger)
            claim = Claim('发布', '版本')
            pages.register(self.page, [claim])
            ledger.record(claim, source='old', kind='world', value='6', event_id='v6')
            self.validator.bind_page(self.bank, self.page, pages)
            stale = pages.draft(self.page, 'Progress')
            before = await self.saved()

            async def late(**kwargs):
                ledger.record(claim, source=self.fact, kind='user', value='7', event_id='fix',
                              expected=stale.revision, action='correct')
                return ReflectResult(text=stale.content, based_on={'world': [{'id': self.fact, 'text': stale.content}]})

            self.engine.reflect_async = late
            with self.assertLogs('hindsight_api', level='ERROR'):
                await self.engine.execute_task(dict(bank_id=self.bank, mental_model_id=self.page,
                                                    type='refresh_mental_model'))
            row = await self.saved()
            self.assertEqual(before['content'], row['content'])
            self.assertEqual(before['last_memory_seen_at'], row['last_memory_seen_at'])
            self.assertEqual('candidate_rejected', json.loads(row['reflect_response'])['refresh_skipped'])
            self.hook.assert_awaited_once()
            changed = pages.draft(self.page, 'Progress')
            await self.readback.execute('UPDATE memory_units SET text=$2 WHERE id=$1', self.fact, changed.content)
            await self.drafts(changed.content)
            await self.engine.refresh_mental_model(*self.args, mode='full', request_context=self.request)
            self.assertEqual('发布 / 版本 = 7\n', (await self.saved())['content'])

    async def test_M084_correction_during_refresh_and_independent_readback(self):
        from hindsight_api.engine.response_models import ReflectResult
        from memory_guard import Claim, Ledger, Scope
        from memory_guard.pages import Pages, Snapshot

        home = tempfile.TemporaryDirectory(prefix="guard-ledger-")
        self.addCleanup(home.cleanup)
        pages = Pages(Ledger(home.name, Scope("codex", self.bank), create=True))
        claim = Claim("发布", "版本")
        pages.register(self.page, [claim])
        old_fact = str(uuid4())
        await self.readback.execute("UPDATE memory_units SET id=$2, text='发布 / 版本 = 6' WHERE id=$1",
                                    self.fact, old_fact)
        pages.ledger.record(claim, source=old_fact, kind="world", value="6", event_id="old")
        stale = pages.draft(self.page, "Progress")

        async def delayed_generation(**kwargs):
            # Deterministically interleave a correction with the old in-flight draft.
            await self.readback.execute("""
                INSERT INTO memory_units (bank_id, id, updated_at, text)
                VALUES ($1, $2, now(), '发布 / 版本 = 7')
            """, self.bank, self.fact)
            pages.ledger.record(claim, source=self.fact, kind="world", value="7", event_id="fix",
                                action="correct", expected=stale.revision)
            return ReflectResult(text=stale.content, based_on={"world": [{"id": old_fact, "text": stale.content}]})

        async def refresh_and_read(revision):
            # The client supplies its revision. Both snapshots take all other
            # page fields from their respective engine and SQL results.
            written = await self.engine.refresh_mental_model(*self.args, mode="full", request_context=self.request)
            row = await self.saved()
            candidate = Snapshot("codex", written["bank_id"], written["id"], revision,
                                 written["name"], written["content"], written["last_refreshed_at"],
                                 tuple(x["id"] for x in written["reflect_response"]["based_on"]["world"]))
            references = json.loads(row["reflect_response"])["based_on"]["world"]
            readback = Snapshot("codex", row["bank_id"], row["id"], revision, row["name"], row["content"],
                                row["last_refreshed_at"].isoformat(), tuple(x["id"] for x in references))
            return candidate, readback

        self.engine.reflect_async = delayed_generation
        candidate, readback = await refresh_and_read(stale.revision)
        self.assertEqual("superseded", pages.verify(candidate, readback))
        self.assertFalse(pages.current(readback)["verified"])
        draft = pages.draft(self.page, "Progress")
        await self.drafts(draft.content)
        candidate, readback = await refresh_and_read(draft.revision)
        self.assertEqual((self.fact,), readback.references)
        self.assertEqual("verified", pages.verify(candidate, readback))
        self.assertTrue(pages.current(readback)["verified"])
        self.assertEqual("发布 / 版本 = 7", pages.current(readback)["context"])

    async def test_M086_one_redraft_with_dated_evidence(self):
        bad = "# 尚未立项\n\n立项日期：2025-02-10。\n"
        good = "# 已立项\n\n立项日期：2025-02-10。\n"
        await self.drafts(bad, good)
        await self.engine.refresh_mental_model(*self.args, mode="full", request_context=self.request)
        self.assertEqual([0, 1], [call.args[0].attempt for call in self.hook.await_args_list])
        self.assertEqual(good, (await self.saved())["content"])
        model = await self.engine.get_mental_model(*self.args, request_context=self.request)
        self.assertEqual(good, model["content"])
        self.assertEqual(self.fact, model["reflect_response"]["based_on"]["world"][0]["id"])
        self.assertEqual(1, self.engine._mental_model_embedding_vector.await_count)

    async def test_M041_M086_named_candidate_requires_a_rewrite(self):
        fact = "存在一个以「专项甲」为标题的立项。"
        bad = f"# 没有名为「专项甲」的立项\n\n{fact}\n"
        fixed = f"# 专项甲已立项\n\n{fact}\n"
        await self.readback.execute("UPDATE memory_units SET text=$2 WHERE id=$1", self.fact, fact)
        await self.drafts(bad, fixed)
        await self.engine.refresh_mental_model(*self.args, mode="full", request_context=self.request)
        first, second = (call.args[0] for call in self.hook.await_args_list)
        self.assertEqual(bad, first.candidate_content)
        self.assertEqual(1, second.attempt)
        self.assertIn("立项状态冲突", second.previous_rejections[0])
        self.assertNotIn("专项甲", second.previous_rejections[0])
        self.assertEqual(fixed, (await self.saved())["content"])
        self.engine._mental_model_embedding_vector.assert_awaited_once()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path)
    options = parser.parse_args()
    keep = {"SYSTEMROOT", "WINDIR", "PATH", "COMSPEC", "TEMP", "TMP", "LANG", "LC_ALL", 'MEMORY_GUARD_TEST_SOCKETPAIR'}
    environment = {k: v for k, v in os.environ.items() if k.upper() in keep}
    # No model providers are instantiated. Skip optional local model dependencies.
    environment.update(HINDSIGHT_API_EMBEDDINGS_PROVIDER="tei", HINDSIGHT_API_RERANKER_PROVIDER="rrf",
                       HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION="memory_guard.validator:CandidateValidator",
                       HINDSIGHT_API_ENABLE_MENTAL_MODEL_HISTORY="true")
    with patch.dict(os.environ, environment, clear=True), _cluster(options.pg_bin.resolve()) as db:
        OfflineRefresh.database = db

        def offline(event, args):
            if event == "socket.connect" and args[1][:2] != ("127.0.0.1", db[1]["port"]):
                # asyncio's Windows event loop uses a local socketpair to wake itself.
                if sys._getframe(1).f_code is getattr(socket.socketpair, "__code__", None):
                    return
                raise PermissionError("Only the isolated PostgreSQL port is allowed")
            if event == "socket.getaddrinfo" and args[0] not in (None, "127.0.0.1"):
                raise PermissionError("DNS disabled for this test")

        sys.addaudithook(offline)
        run = unittest.main(argv=[sys.argv[0]], verbosity=2, exit=False)
        if not run.result.wasSuccessful() or run.result.skipped:
            sys.exit(1)
    for record in OfflineRefresh.evidence:
        print('# guard-evidence ' + json.dumps(record, ensure_ascii=False))
