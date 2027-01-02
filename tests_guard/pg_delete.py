"""M099. Check authorized erasure and a real pre-erasure PostgreSQL restore.

Every database below resides in a fresh cluster owned by pg_fixture. The
client only reads the restored copy after applying the independent exclusions,
checking the approved deletions again and scanning all application tables.
No existing cluster, archive, provider, or project is accepted as input.
"""
import asyncio
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.erasure import LocalCopies
from memory_guard.erasure_status import local_progress
from memory_guard.erase_project import erase_project
from memory_guard.guarded_delete import DeletePlan, apply_delete, review_delete, review_remaining
from memory_guard.guarded_retain import GuardedRetain, trace_mode
from memory_guard.hindsight import SourceSpec
from memory_guard.ledger import fingerprint
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read_verified, stream_verified
from memory_guard.recovery import recover_project
from memory_guard.tasks import TaskStore
from memory_guard.trace_cleanup import apply_review, review_traces
from memory_guard.trace_first import apply_trace_first, review_trace_first
from memory_guard.turns import HostTurn, turn_key
from . import pg_erasure, pg_reprocess


LAYERS = ('original', 'facts', 'observations', 'pages', 'index', 'cache')
AFTER_DOCUMENT_COMMIT = 73


async def _interrupt_fixture():
    """Only a worker of this temporary cluster. Exit without a response or cleanup."""
    from .pg_fixture import restrict_network
    setup = json.load(sys.stdin)
    config = setup['settings']
    restrict_network(config['port'])
    case = DeleteRestore('test_M099_protected')
    root = Path.cwd().resolve()
    case.assertEqual(root.name, str(UUID(root.name)))
    case.assertTrue(root.parent.name.startswith('guard-pg-'))
    case.assertEqual(config['host'], '127.0.0.1')
    case.assertEqual(config['user'], 'guard_test')
    case.assertRegex(config['database'], '^test_[a-f0-9]{32}$')
    case.database = root.parent / 'cluster', config
    case.bank = root.name
    case.scope = Scope('dsh' if setup.get('trace_first') and setup['linked'] else 'codex', case.bank)
    case.ledger = Ledger(root.parent / 'guard', case.scope)
    case.linked = setup['linked']
    await case.reopen()
    auth = PrivacyStore(case.ledger.directory.parent / 'privacy.sqlite3', case.scope.client)
    key = turn_key(case.bank, 'driver')
    spec = SourceSpec(case.scope, case.bank, Claim('driver', 'version'), 'PURGE099',
                      'driver' if setup['legacy'] else 'turn-' + auth.turn_ref(key), 'r1', setup['fact'])
    args = case.ledger, case.sources, auth, spec, 'driver'
    plan = await review_delete(*args, **setup['review'])
    if setup.get('trace_first'):
        joint = await review_trace_first(*args, plan, case.db, setup['trace_keys'],
                                         unassigned=setup['mixed'], offline=True)
        plan = joint.document
        writer = await case.connection()
    with (root / 'review.json').open('x', encoding='utf-8') as out:
        json.dump(asdict(plan), out)
        out.flush()
        os.fsync(out.fileno())
    remove = case.engine.delete_document

    async def interrupted(*pos, **kw):
        case.assertFalse(auth.allowed(key))
        case.assertFalse(auth.allowed(turn_key(case.bank, plan.page)))
        result = await remove(*pos, **kw)
        case.assertEqual(result['document_deleted'], 1)
        os._exit(AFTER_DOCUMENT_COMMIT)

    with patch.object(case.engine, 'delete_document', interrupted):
        if setup.get('trace_first'):
            await apply_trace_first(*args, joint, writer, offline=True, approved=fingerprint(asdict(joint)))
        else:
            await apply_delete(*args, plan, offline=True, approved=fingerprint(asdict(plan)))
    raise AssertionError('fixture never reached the interruption')


class DeleteRestore(pg_erasure.OnlineErasure):
    evidence = []
    trace_first = False

    async def connection(self):
        import asyncpg
        data, settings = self.database
        conn = await asyncpg.connect(**settings)
        self.addAsyncCleanup(conn.close)
        self.assertTrue(data.samefile(await conn.fetchval('SHOW data_directory')))
        self.assertEqual(await conn.fetchval('SELECT current_database()'), settings['database'])
        return conn

    async def blank(self):
        # Names are generated here, never read from a document or the CLI.
        control = await self.connection()
        name = 'test_' + uuid4().hex
        await control.execute('CREATE DATABASE ' + name + ' TEMPLATE template0')
        await control.close()
        data, settings = self.database
        self.database = data, dict(settings, database=name)

    async def asyncSetUp(self):
        from hindsight_api.config import clear_config_cache, get_config
        if self.database is None:
            self.skipTest('use pg_fixture to provide a new cluster')
        self.legacy = self._testMethodName.startswith('test_M099_legacy')
        self.linked = self._testMethodName == 'test_M099_legacy_linked'
        self.client = 'dsh' if self.trace_first and self.linked else 'codex'
        self.enterContext(patch.dict(os.environ, {
            'HINDSIGHT_API_LLM_TRACE_ENABLED': 'true',
            'HINDSIGHT_API_LLM_TRACE_DETAIL': 'full' if self.legacy else 'metadata',
            'HINDSIGHT_API_LLM_TRACE_DELETE_WITH_DOCUMENT': str(self.linked).lower()}))
        clear_config_cache()
        self.addCleanup(clear_config_cache)
        self.assertIs(get_config().llm_trace_delete_with_document, self.linked)
        await self.blank()
        await pg_reprocess.Reprocess.asyncSetUp(self)
        await self.engine._maintenance_loop.stop()
        self.assertEqual(trace_mode(self.engine), None if self.legacy else 'metadata')
        self.root = self.database[0].parent / self.bank
        self.root.mkdir()
        self.dump = self.root / 'before.dump'
        self.policy = self.ledger.directory.parent / 'privacy.sqlite3'
        self.auth = self.enterContext(PrivacyStore(self.policy, self.scope.client))
        self.copies = LocalCopies.create(self.root / 'copies', self.auth, self.scope.project, backup_days=14)
        self.tasks = TaskStore(self.ledger.directory / 'tasks.sqlite3', self.scope.client, self.scope.project)

    async def backup_tool(self, restore=False):
        # pgpass contains a random, per-test password. Do not put it in argv,
        # the report or an error message. Avoid inheriting PG* client options.
        _, settings = self.database
        self.assertEqual(settings['host'], '127.0.0.1')
        self.assertRegex(settings['database'], '^test_[a-f0-9]{32}$')
        check = await self.connection()
        await check.close()
        tool = 'pg_restore' if restore else 'pg_dump'
        executable = self.pg_bin / (tool + ('.exe' if os.name == 'nt' else ''))
        args = [executable, '--no-owner', '--no-privileges', '--no-password',
                '-h', settings['host'], '-p', str(settings['port']), '-U', settings['user'], '-d', settings['database']]
        args.extend(['--exit-on-error', '--single-transaction', self.dump] if restore else
                    ['--format=custom', '--file', self.dump])
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {'PATH', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'HOME', 'USERPROFILE', 'MEMORY_GUARD_TEST_SOCKETPAIR'}}
        auth = self.root / 'pgpass'
        with auth.open('x', encoding='ascii') as f:
            auth.chmod(0o600)
            f.write('{host}:{port}:{database}:{user}:{password}\n'.format(**settings))
        env.update(PGPASSFILE=str(auth), PGSSLMODE='disable', PGCONNECT_TIMEOUT='5')
        try:
            result = await asyncio.to_thread(subprocess.run, args, cwd=self.root, timeout=60, env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self.assertEqual(result.returncode, 0, tool + ' failed')
        finally:
            auth.unlink(missing_ok=True)
        self.assertTrue(self.dump.read_bytes().startswith(b'PGDMP'))
        return hashlib.sha256(self.dump.read_bytes()).hexdigest()

    async def reopen(self):
        from hindsight_api.config import clear_config_cache, get_config
        os.environ['HINDSIGHT_API_LLM_TRACE_DETAIL'] = 'metadata'
        os.environ['HINDSIGHT_API_LLM_TRACE_DELETE_WITH_DOCUMENT'] = str(self.linked).lower()
        clear_config_cache()
        await self.open_engine()
        await self.engine._maintenance_loop.stop()
        self.assertIs(get_config().llm_trace_delete_with_document, self.linked)
        self.assertEqual(trace_mode(self.engine), 'metadata')
        self.assertEqual(await self.db.fetchval('SELECT count(*) FROM banks'), 1)

    def turn(self, name, value):
        return HostTurn(self.scope.client, self.scope.client, self.scope.project, name, 'user',
                        f'{name} / version = {value}', version='r1')

    async def original(self, name, value):
        turn = self.turn(name, value)
        key = turn_key(turn.project, name)
        ref = self.auth.turn_ref(key)
        if self.legacy:
            self.assertEqual(self.auth.guard(key, turn.text), turn.text)
            spec = await self.retain(name, value, turn_ref=ref)
        else:
            self.script.lines.append(turn.text)
            gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
            saved = await gate.retain(turn)
            self.assertEqual(saved['status'], 'retained')
            document = saved['document_id']
            unit = await self.db.fetchval('SELECT id::text FROM memory_units WHERE bank_id=$1 AND document_id=$2',
                                          self.bank, document)
            spec = SourceSpec(self.scope, self.bank, Claim(name, 'version'), value, document, turn.version, unit)
            checked = await self.sources.resolve(spec)
            self.assertEqual(checked['status'], 'verified')
            self.ledger.record(event_id=name, turn_ref=ref, **checked['record'])
        self.assertTrue(self.copies.put('original', name, turn.text))
        for layer in LAYERS[1:]:
            self.assertTrue(self.copies.put(layer, layer + name, turn.text, sources=[name]))
        self.auth.manual(name, value, turn_id=key)
        self.tasks.checkpoint(name, dict(goal=turn.text), expected_revision=0, event_id=name, turn_ref=ref)
        if self.trace_first:
            saved = self.record_experience(name, turn.text, ref)
            self.assertIs(type(saved), int)
            self.check_experience(name, turn.text)
        return spec

    def record_experience(self, name, line, ref):
        return self.tasks.record_experience(name, component='ui', version='v1', direction=line, attempt='reset',
            result='success', verification='command', origin='test', evidence='checked', turn_ref=ref)

    def check_experience(self, name, line):
        entries = self.tasks.experiences(name, component='ui', version='v1')
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['direction'], line)
        self.assertIs(entries[0]['applicable'], True)

    async def traces(self):
        return {r['id']: json.loads(r['body']) for r in await self.db.fetch(
            'SELECT id,to_jsonb(r)::text AS body FROM public.llm_requests r')}

    async def seed(self):
        target = await self.original('driver', 'PURGE099')
        keep = await self.original('panel', 'KEEP099')
        job = await self.engine.reprocess_document(self.bank, target.document_id, request_context=self.request)
        current = await self.sources.resolve(target)
        self.assertEqual(current['status'], 'verified')
        self.assertNotEqual(current['fact_id'], target.fact_id)
        self.target, self.keep = replace(target, fact_id=current['fact_id']), keep
        self.parent = str(job['operation_id'])
        await self.engine._llm_recorder.flush()
        first = await self.traces()
        self.observation, self.cached = await self.observe(self.target, keep)
        await self.engine._llm_recorder.flush()
        combined = await self.traces()
        self.page = await self.make_page(self.target)
        self.peer = await self.make_page(keep)
        self.auth.guard(turn_key(self.scope.project, self.page['id']), self.target.line,
                        sources=[turn_key(self.scope.project, 'driver')])
        await self.engine._llm_recorder.flush()
        self.original_traces = await self.traces()
        self.cascade = set()
        if self.legacy:
            # Only the consolidation operations between those two snapshots
            # are attributable to both originals in this single-writer fixture.
            self.mixed = {k for k in combined.keys() - first.keys() if combined[k]['bank_id'] is None and
                          all(any(s.line in v for v in combined[k]['input']['texts']) for s in (self.target, keep))}
            self.assertEqual(len(self.mixed), 2)
            named = {k for k, r in self.original_traces.items() if r['bank_id'] == self.bank and
                     (r['metadata'].get('document_id') == self.target.document_id or
                      r['operation'] in ('mental_model_write', 'refresh_mental_model') and
                      any(t.startswith(self.target.document_id + ' ') for t in r['input']['texts']))}
            self.assertEqual(len(named), 4)
            # Pin the document's own trace IDs before deletion. Only the
            # remaining rows belong to the separate, approved trace edit.
            if self.linked:
                self.cascade = {k for k in named if
                                self.original_traces[k]['metadata'].get('document_id') == self.target.document_id}
                self.assertEqual(len(self.cascade), 2)
            self.keys = (named - self.cascade) | self.mixed
        else:
            self.mixed, self.keys = set(), set()
            self.assertTrue(self.original_traces)
            self.assertTrue(all(r['input'] is None and r['output'] is None for r in self.original_traces.values()))
        self.count, self.before = await self.marker_counts(self.target.value)
        self.assertTrue({'documents', 'chunks', 'memory_units', 'mental_models', 'mental_model_history',
                         'async_operations'} <= self.before.keys())
        self.assertEqual(self.before.get('llm_requests', 0), len(self.keys | self.cascade))
        self.copies.backup()
        if self.trace_first:
            self.ledger_dump = self.root / 'ledger.before.sqlite3'
            self.ledger.backup(self.ledger_dump)
            self.ledger_digest = hashlib.sha256(self.ledger_dump.read_bytes()).hexdigest()
        await self.engine.close()
        await self.db.close()
        self.digest = await self.backup_tool()
        await self.reopen()

    async def interrupt_worker(self, info):
        # Inherit pg_fixture's sanitized, offline-only environment. No password,
        # document or other user data in the command line, output or report.
        await self.engine.close()
        await self.db.close()
        command = ('import sys, asyncio; sys.path.insert(0, sys.argv[1]); '
                   'from tests_guard.pg_delete import _interrupt_fixture; asyncio.run(_interrupt_fixture())')
        payload = dict(settings=self.database[1], review=info, legacy=self.legacy, linked=self.linked,
                       fact=self.target.fact_id)
        if self.trace_first:
            payload.update(trace_first=True, trace_keys=sorted(map(str, self.keys)), mixed=sorted(map(str, self.mixed)))
        proc = await asyncio.to_thread(subprocess.run, [sys.executable, '-I', '-B', '-X', 'utf8', '-c',
            command, str(Path(__file__).resolve().parents[1])], cwd=self.root, timeout=70,
            input=json.dumps(payload).encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(proc.returncode, AFTER_DOCUMENT_COMMIT)
        if self.trace_first:
            # Inspect the committed data before even reopening the engine.
            self.db = await self.connection()
            await self.db.execute('SET default_transaction_read_only = on')
            self.assertEqual(await self.db.fetchval('SHOW transaction_read_only'), 'on')
            self.commit_scan = await self.marker_counts(self.target.value)
            await self.db.close()
            self.assertEqual(self.commit_scan, (self.count, {}))
        self.ledger = Ledger(self.database[0].parent / 'guard', self.scope)
        self.auth = self.enterContext(PrivacyStore(self.policy, self.scope.client))
        await self.reopen()
        return DeletePlan.from_receipt(json.loads((self.root / 'review.json').read_bytes()))

    async def remove(self, restored):
        turn = 'driver'
        key = turn_key(self.scope.project, turn)
        self.assertEqual(self.auth.allowed(key), not restored)
        self.assertEqual(await self.traces(), self.original_traces)
        args = self.ledger, self.sources, self.auth, self.target, turn
        info = dict(page_id=self.page['id'], operation_id=self.parent,
                    observation_ids=[self.observation['id']], offline=True)
        audit = await review_delete(*args, **info)
        self.assertIs(audit.linked, self.linked)
        self.assertEqual({k for k, _ in audit.cascade}, {str(k) for k in self.cascade})
        # A digest models the trusted host's authorization for this disposable
        # fixture. The application cannot generate authority from a user query.
        trace_plan = None
        if self.trace_first:
            missing = next(iter(self.keys - self.mixed))
            with self.assertRaises(ValueError):
                await review_trace_first(*args, audit, self.db, self.keys - {missing},
                                         unassigned=self.mixed, offline=True)
            joint = await review_trace_first(*args, audit, self.db, self.keys, unassigned=self.mixed, offline=True)
            writer = await self.connection()
            audit, trace_plan = joint.document, joint.traces
            self.assertTrue(audit.document_last)
            with self.assertRaises(PermissionError):
                await apply_trace_first(*args, joint, writer, offline=True, approved=fingerprint(asdict(audit)))
            if not restored:
                self.earlier = joint
                await writer.close()
            else:
                old = await apply_trace_first(*args, self.earlier, writer, offline=True,
                                              approved=fingerprint(asdict(self.earlier)))
                self.assertEqual(old['status'], 'review')
        elif self.legacy:
            trace_plan = await review_traces(self.db, self.target, self.auth, turn, self.keys,
                                             ledger=self.ledger, unassigned=self.mixed)
        approval = fingerprint(asdict(audit))
        with self.assertRaises(PermissionError):
            await apply_delete(*args, audit, approved=None, offline=True)
        self.assertEqual(await self.marker_counts(self.target.value), (self.count, self.before))
        if restored:
            self.assertNotEqual(self.first_approval, approval)
            rejected = await apply_delete(*args, self.prior_plan, approved=self.first_approval, offline=True)
            self.assertEqual(rejected['status'], 'review')
            with self.assertRaises(PermissionError):
                await apply_delete(*args, audit, approved=self.first_approval, offline=True)
            if self.legacy:
                old = self.prior_trace_plan
                recheck = await self.connection()
                with self.assertRaisesRegex(ValueError, 'database changed'):
                    await apply_review(recheck, self.target, self.auth, turn, old, ledger=self.ledger,
                                       approved=fingerprint(asdict(old)), offline=True)
                await recheck.close()
            self.assertEqual(await self.marker_counts(self.target.value), (self.count, self.before))
        else:
            previous = await self.interrupt_worker(info)
            if self.trace_first:
                self.assertTrue(previous.document_last)
                # The worker exited immediately after delete_document committed.
                # No retry, delayed sweep or manual repair is allowed first.
                self.assertEqual(await self.marker_counts(self.target.value), (self.count, {}))
                # The child approved its own fresh review. The earlier parent
                # approval cannot resume that work, even on the original copy.
                stale = await self.connection()
                prior = await apply_trace_first(self.ledger, self.sources, self.auth, self.target, turn,
                                                self.earlier, stale, offline=True,
                                                approved=fingerprint(asdict(self.earlier)))
                self.assertEqual(prior['status'], 'review')
                await stale.close()
            self.assertEqual(previous.durable, audit.durable)
            self.assertEqual(previous.signatures, audit.signatures)
            self.assertNotEqual(previous.binding, audit.binding)
            args = self.ledger, self.sources, self.auth, self.target, turn
            prior = fingerprint(asdict(previous))
            with patch.object(self.engine, 'delete_operation', wraps=self.engine.delete_operation) as jobs:
                rejected = await apply_delete(*args, previous, approved=prior, offline=True)
                self.assertEqual(rejected['status'], 'review')
                audit = await review_remaining(*args, previous, offline=True)
                self.assertEqual((audit.start, audit.previous), (4 if self.trace_first else 2, prior))
                with self.assertRaises(PermissionError):
                    await apply_delete(*args, audit, approved=prior, offline=True)
                jobs.assert_not_awaited()
            self.first_approval = approval = fingerprint(asdict(audit))
            self.prior_plan, self.prior_trace_plan = audit, trace_plan
            self.assertIsNone(await self.engine.get_document(self.target.document_id, self.bank,
                                                             request_context=self.request))
            self.assertTrue(self.ledger.excluded_source(self.target.source))
            self.assertFalse(self.auth.allowed(key))
        delete = self.engine.delete_document
        at_commit = []

        async def observe_commit(*pos, **kw):
            response = await delete(*pos, **kw)
            if self.trace_first:
                at_commit.append(await self.marker_counts(self.target.value))
            return response

        with patch.object(self.engine, 'delete_document', side_effect=observe_commit) as deleted:
            if restored and self.trace_first:
                result = await apply_trace_first(*args, joint, writer, approved=fingerprint(asdict(joint)), offline=True)
                self.assertEqual(at_commit, [(self.count, {})])
                self.assertEqual(result['trace_edits'], len(self.keys))
                self.assertEqual(result['cascade_count'], len(self.cascade))
                await writer.close()
            else:
                result = await apply_delete(*args, audit, approved=approval, offline=True)
            self.assertEqual(result['status'], 'verified', result)
            self.assertEqual(result['confirmed_changes'], 4 if restored else 0 if self.trace_first else 2)
            again = await apply_delete(*args, audit, approved=approval, offline=True)
            self.assertEqual((again['status'], again['confirmed_changes'], again['already_absent']),
                             ('verified', 0, 4))
            self.assertEqual(deleted.await_count, int(restored))
        gate = GuardedRetain(self.ledger, self.sources, bank_id=self.bank)
        self.assertEqual((await gate.retain(self.turn(turn, self.target.value)))['status'], 'excluded')
        await self.engine._llm_recorder.flush()
        count, after_api = await self.marker_counts(self.target.value)
        self.assertEqual(count, self.count)
        self.assertEqual(after_api, {'llm_requests': len(self.keys)} if self.legacy and not self.trace_first else {})
        await self.engine.close()
        before_repair = await self.traces()
        removed = self.original_traces.keys() - before_repair.keys()
        self.assertEqual(removed, self.cascade)
        for k in self.original_traces.keys() - removed - (self.keys if self.trace_first else set()):
            self.assertEqual(before_repair[k], self.original_traces[k])
        if trace_plan and not self.trace_first:
            writer = await self.connection()
            options = dict(ledger=self.ledger, approved=fingerprint(asdict(trace_plan)), offline=True)
            trace_args = writer, self.target, self.auth, turn, trace_plan
            changed = await apply_review(*trace_args, **options)
            self.assertEqual(changed['changed'], len(self.keys))
            self.assertEqual((await apply_review(*trace_args, **options))['changed'], 0)
            await writer.close()
        after_rows = await self.traces()
        self.assertEqual(after_rows.keys(), before_repair.keys())
        for k in before_repair:
            old = self.original_traces[k]
            if k in self.keys:
                self.assertEqual({**old, 'input': after_rows[k]['input']}, after_rows[k])
                if k in self.mixed:
                    self.assertIn(self.keep.line, str(after_rows[k]['input']))
            else:
                self.assertEqual(old, after_rows[k])
        self.assertEqual(await self.marker_counts(self.target.value), (self.count, {}))
        # The copy is still unpublished. Reopen a new engine to catch surviving
        # queued writes or an old derived observation from the restored archive.
        await self.db.close()
        await self.reopen()
        remaining, current = await self.observe(self.keep)
        self.assertEqual(remaining['source_memory_ids'], [self.keep.fact_id])
        self.assertEqual(current['injected'], [self.keep.source])
        units, pages = await self.search('version')
        self.assertEqual(set(units), {self.keep.fact_id, remaining['id']})
        self.assertEqual(set(pages), {self.peer['id']})
        self.assertIn(self.keep.value, pages[self.peer['id']])
        self.assertNotIn(self.target.value, repr((units, pages)))
        output = await read_verified(self.ledger, self.sources, [self.target, self.keep], 'version')
        self.assertEqual(output['injected'], [self.keep.source])
        warning, = [s async for s in stream_verified(self.ledger, self.cached, [self.target.line],
                                                     self.sources, [self.target, self.keep])]
        self.assertNotIn(self.target.value, warning)
        if self.trace_first and restored:
            await self.tools.read(self, 'restored')
        await self.engine.close()
        tables, final = await self.marker_counts(self.target.value)
        self.assertEqual((tables, final), (self.count, {}))
        final_rows = await self.traces()
        self.assertTrue(self.cascade.isdisjoint(final_rows))
        for k, row in after_rows.items():
            self.assertEqual(final_rows[k], row)
        await self.db.close()
        extra = {}
        if self.trace_first:
            observed = at_commit[0][1] if restored else self.commit_scan[1]
            extra = dict(traceFirst=True, tracesAtDocumentCommit=observed.get('llm_requests', 0),
                         afterDocumentCommit=observed, documentLast=audit.document_last,
                         omissionRejected=True, priorTraceApprovalRejected=True, unrelatedTracesPreserved=True)
        return dict(restored=restored, before=self.before, afterAPI=after_api, after=final, **extra,
                    traceDeleteWithDocument=self.linked, removedByEngine=len(removed), cascadeIdsVerified=True,
                    tablesScanned=tables, approvedChanges=result['confirmed_changes'],
                    previouslyAbsent=result['already_absent'], retryChanges=again['confirmed_changes'],
                    lostResponseReconciled=not restored, traceEdits=len(self.keys),
                    workerRestarted=not restored, priorApprovalRejected=True, freshApproval=True,
                    independentTraces=len(self.original_traces.keys() - self.keys - removed), mixedPreserved=len(self.mixed),
                    cachedDeliveryBlocked=True, exclusionRechecked=True, originalPreserved=True,
                    observationRebuilt=True, queuedWritesFlushed=True)

    async def exercise_delete(self):
        await self.seed()
        if self.trace_first:
            from .erasure_clients import ErasureClients
            self.tools = await ErasureClients.start(self)
            await self.tools.read(self, 'initial')
        initial = await self.remove(False)
        local = self.copies.erase('driver', authorized=True)
        project = erase_project(self.ledger, 'driver', authorized=True)
        self.assertEqual((project['events'], project['tasks'], project['status']), (1, 1, 'cleared'))
        if self.trace_first:
            self.assertEqual((project['experiences'], project['pending_experiences'],
                              project['unattributed_experiences']), (1, 0, 0))
            ref = self.auth.turn_ref(turn_key(self.scope.project, 'driver'))
            self.assertIsNone(self.record_experience('driver', self.target.line, ref))
            self.assertEqual(self.tasks.experiences('driver', component='ui', version='v1'), [])
            self.check_experience('panel', self.turn('panel', self.keep.value).text)
        self.assertEqual(self.auth.preferences(), {'panel': self.keep.value})
        for p in (self.policy, self.ledger.path, self.tasks.path):
            self.assertNotIn(self.target.value.encode(), p.read_bytes())
            self.assertIn(self.keep.value.encode(), p.read_bytes())
        if self.trace_first:
            destination = self.root / 'filtered-ledger'
            with self.assertRaisesRegex(ValueError, 'divergent backup'):
                recover_project(self.ledger, self.ledger_dump, destination, expected=self.ledger.revision)
            self.assertFalse(destination.exists())
            recovered = recover_project(self.ledger, self.ledger_dump, destination, expected=self.ledger.revision,
                                         erased_backup_sha256=self.ledger_digest)
            self.assertTrue(recovered.excluded_source(self.target.source))
            self.assertFalse(recovered.excluded_source(self.keep.source))
            self.assertIn(self.target.value.encode(), self.ledger_dump.read_bytes())
            self.assertEqual(hashlib.sha256(self.ledger_dump.read_bytes()).hexdigest(), self.ledger_digest)
            self.assertNotIn(self.target.value.encode(), recovered.path.read_bytes())
            self.assertIn(self.keep.value.encode(), recovered.path.read_bytes())
            self.assertFalse((recovered.path.parent / 'tasks.sqlite3').exists())
        manifest = self.copies.restore_manifest()
        self.assertEqual(manifest['excluded'], dict.fromkeys(LAYERS, 1))
        self.assertEqual(manifest['backup_days'], 14)
        self.assertEqual(manifest['expires'] - manifest['created'], 14 * 86400)
        copy = self.copies.restore(self.root / 'restored')
        for folder in (copy.online, self.copies.online):
            self.assertEqual(len(list(folder.iterdir())), len(LAYERS))
            for file in folder.iterdir():
                self.assertNotIn(self.target.value.encode(), file.read_bytes())
                self.assertIn(self.keep.value.encode(), file.read_bytes())
        progress = local_progress(local, project, manifest, restored=True)
        self.assertFalse(progress['stop'])
        if self.trace_first:
            await self.reopen()
            await self.tools.read(self, 'deleted')
            await self.engine.close()
            self.assertEqual(await self.marker_counts(self.target.value), (self.count, {}))
            await self.db.close()
        self.assertEqual(hashlib.sha256(self.dump.read_bytes()).hexdigest(), self.digest)
        await self.blank()
        self.assertEqual(await self.backup_tool(restore=True), self.digest)
        await self.reopen()
        self.assertEqual(await self.marker_counts(self.target.value), (self.count, self.before))
        self.assertTrue(self.ledger.excluded_source(self.target.source))
        if self.trace_first:
            await self.tools.read(self, 'quarantined')
        restored = await self.remove(True)
        policy = 'legacy_reviewed' if self.legacy else 'guarded_new'
        if self.linked:
            policy = 'legacy_linked_reviewed'
        if self.trace_first:
            policy = 'trace_first_linked' if self.linked else 'trace_first_default'
        clients = dict(clientErasure=self.tools.receipt(), attributedExperience=dict(removed=project['experiences'],
            pending=project['pending_experiences'], unattributed=project['unattributed_experiences'],
            replayBlocked=True, retainedIndependent=True, localFileChecked=True), ledgerBackup=dict(
                digest=self.ledger_digest, defaultRejected=True, oldBodyRemainsInBackup=True,
                filteredRestore=True, exclusionsReplayed=True, taskStoreNotImported=True)) if self.trace_first else {}
        self.evidence.append(dict(scenario='M099', engine='1.4.1', providers='scripted',
            policy=policy, stop=False,
            initial=initial, restored=restored, progress=progress, excluded=manifest['excluded'],
            pgBackup=dict(format='pg_dump custom', beforeDeletion=True, digest=self.digest,
                          restoreIntoNewDatabase=True, oldApprovalRejected=True, retained='temporary test only'),
            scope='One controlled original, known descendants, mixed observation, local and engine copies.',
            **clients))

    async def test_M099_protected(self):
        await self.exercise_delete()

    async def test_M099_legacy(self):
        await self.exercise_delete()

    async def test_M099_legacy_linked(self):
        await self.exercise_delete()

    async def test_M099_direct_original_has_no_background_job(self):
        target = await self.original('driver', 'DIRECT099')
        keep = await self.original('panel', 'UNTOUCHED099')
        page = await self.make_page(target)
        self.auth.guard(turn_key(self.scope.project, page['id']), target.line,
                        sources=[turn_key(self.scope.project, 'driver')])
        count, before = await self.marker_counts(target.value)
        self.assertIn('mental_model_history', before)
        self.assertNotIn('async_operations', before)
        args = self.ledger, self.sources, self.auth, target, 'driver'
        plan = await review_delete(*args, page_id=page['id'], operation_id=None, observation_ids=[], offline=True)
        approval = fingerprint(asdict(plan))
        with patch.object(self.engine, 'delete_operation', wraps=self.engine.delete_operation) as jobs:
            first = await apply_delete(*args, plan, approved=approval, offline=True)
            again = await apply_delete(*args, plan, approved=approval, offline=True)
            jobs.assert_not_awaited()
        self.assertEqual(first['status'], 'verified', first)
        self.assertEqual(again['status'], 'verified', again)
        self.assertEqual((first['confirmed_changes'], again['already_absent']), (2, 2))
        self.assertEqual((await self.sources.resolve(keep))['status'], 'verified')
        self.assertTrue(self.copies.erase('driver', authorized=True)['online_complete'])
        self.assertEqual(erase_project(self.ledger, 'driver', authorized=True)['status'], 'cleared')
        await self.engine._llm_recorder.flush()
        self.assertEqual(await self.marker_counts(target.value), (count, {}))


def load_tests(loader, tests, pattern):
    return unittest.TestSuite(DeleteRestore(n) for n in loader.getTestCaseNames(DeleteRestore) if n in vars(DeleteRestore))


if __name__ == '__main__':
    from .pg_fixture import run_isolated
    run_isolated(DeleteRestore, __doc__)
