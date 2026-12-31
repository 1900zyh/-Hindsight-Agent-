"""Host simulation only. No installation, external provider or active project."""
from copy import deepcopy
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from memory_guard.drill_evidence import _EXPECTED, drill_receipt, validate_drills
from memory_guard.erasure_status import (controlled_erasure, database_trace_prevention, integrated_erasure, summarize_erasure,
                                         trace_first_erasure)
from memory_guard.hindsight import SourceSpec
from memory_guard.ledger import Claim, Ledger, Scope, encode, fingerprint
from memory_guard.pages import Pages
from memory_guard.privacy import PrivacyStore
from memory_guard.readiness import assess_readiness
from memory_guard.trial import Export, Grant, SingleBankTrial, _file_set
from memory_guard.turns import turn_key
from tests_guard.test_readiness import regression
from tests_guard.test_cycle_evidence import cycles
from tests_guard import test_erasure_status
from tests_guard.test_erasure_status import controlled_receipts, integrated_receipts, receipts


def synthetic_review():
    """Hypothetical clean engine fixture for testing the controller only."""
    report = regression()
    common = dict(scenario='M099', engine='1.4.1', tablesScanned=20)
    tests = report['results']
    clients = tests['pg_cycle']
    tests['pg_cycle'] = cycle = cycles()
    for key in ('M010', 'M029', 'M035'):
        index = report['scenarios'][key]['tests']
        index['pg_cycle'] = [pos + cycle['count'] for pos in index['pg_cycle']]
    cycle['tests'].extend(clients['tests'])
    cycle['diagnostics'].extend(clients['diagnostics'])
    cycle['count'] = len(cycle['tests'])
    for key in ('M017', 'M080', 'M084', 'M085', 'M087'):
        report['scenarios'][key]['tests']['pg_cycle'] = [1, 2]
    # These are synthetic inputs, never a modified production or test report.
    controls = []
    for name, details, linked in [('full_trace_default', 'full', False), ('full_trace_delete_linked', 'full', True),
                                  ('metadata_from_ingestion', 'metadata', True)]:
        before = dict(documents=1, chunks=1, memory_units=1, mental_models=1, mental_model_history=1, async_operations=1)
        if details == 'full':
            before['llm_requests'] = 6
        controls.append(dict(common, policy=name, traceDetail=details, traceDeleteWithDocument=linked,
                             traceRetentionDays=1, terminalJobsRemoved=1, retainedIndependent=True,
                             afterDocumentAndPage={'async_operations': 1}, cachedDeliveryBlocked=True, before=before,
                             after={}, onlineMarkerAbsent=True, stop=False, readableResidualTraces=0,
                             residualTraceGroups=[]))
    tests['pg_erasure'] = dict(diagnostics=controls)
    tests['pg_cleanup'] = receipts()['pg_cleanup']
    tests['pg_linked_cleanup'] = receipts()['pg_linked_cleanup']
    tests.update(controlled_receipts())
    delivery = integrated_receipts()
    for group in ('pg_trace_first', 'pg_session_erasure'):
        tests[group] = delivery[group]
    tests['pg_trace_policy'] = test_erasure_status.ErasureStatusTests.trace_database()['pg_trace_policy']
    drills = [drill_receipt(k, deepcopy(v)) for k, v in _EXPECTED.items()]
    tests['pg_expiry'] = dict(diagnostics=[dict(common, policy='default_trace_expiry', traceRetentionDays=1,
        afterDeletion=dict(assigned=0, unassigned=0), afterEarlySweep=0, configuredIntervalSeconds=3600,
        unrelatedTracesUnchanged=5, immediateDeletionPassed=True, stop=False, afterExpiry={})])
    tests['pg_recall'] = dict(diagnostics=[dict(scenario='test_M006_world_pending_43', pending_world=43,
        counts={'observation': 0}, runs=[dict(mixed=dict(hit=True, stale_injected=False)) for _ in range(43)])])
    tests['pg_missing'] = dict(diagnostics=[dict(invalidPages=6, oldStreamBlocked=True)])
    tests['pg_refresh'] = dict(diagnostics=[dict(scenario='M043', separateBanks=True,
        measurements=[dict(expectedReject=bad, shadowReject=bad, candidate=dict(source='b', rejected=bad),
                           original=dict(source='a', rejected=False)) for bad in (False, True)])])
    return dict(report, source_checked=True, files=_file_set(), erasure=summarize_erasure(tests),
                drills=drills, drills_verified=validate_drills(drills), client_cycles_verified=True,
                database_trace_prevention=database_trace_prevention(tests),
                integrated_erasure=integrated_erasure(tests),
                controlled_erasure=controlled_erasure(tests), trace_first_erasure=trace_first_erasure(tests))


class TrialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.config = self.root / 'settings.json'
        self.config.write_text('{"profile":"demo"}', encoding='utf8')
        self.archive = self.root / 'backup'
        self.db = Ledger(self.root / 'active', Scope('codex', 'synthetic'), create=True)
        self.privacy = self.db.directory.parent / 'privacy.sqlite3'
        with PrivacyStore(self.privacy, 'codex') as privacy:
            self.turn = turn_key('synthetic', 'one')
            self.ref = privacy.turn_ref(self.turn)
        self.claim = Claim('controller', 'version')
        self.query = 'controller 版本号？只答版本号。'
        self.page = 'status'
        self.db.record(self.claim, value='6', event_id='old', source='base', kind='world', turn_ref=self.ref)
        self.db.record(Claim('other', 'version'), value='u', event_id='other', source='other', kind='world')
        Pages(self.db).register(self.page, [self.claim])
        self.report = synthetic_review()
        self.grant = None
        self.baseline = AsyncMock(return_value={'host': 'untouched'})
        self.export = Mock(side_effect=self._export)
        self.engine = SimpleNamespace(recall_async=AsyncMock(return_value=SimpleNamespace(results=[])))
        self.source = SimpleNamespace(scope=self.db.scope, bank='copy', engine=self.engine, request=object())
        self.spec = SourceSpec(self.db.scope, 'copy', Claim('document', 'version'), 'r1', 'manual', '1', str(uuid4()))
        self.trial = self.controller()

    def controller(self):
        return SingleBankTrial(self.db, bank_id='copy', config=self.config, baseline=self.baseline,
                               authorization=lambda: self.grant, pages=[self.page], sources=self.source,
                               manifest=[self.spec])

    def _export(self, scope, bank, path):
        self.assertEqual((scope, bank), (self.db.scope, 'copy'))
        data = encode(dict(scope=asdict(scope), bank=bank, original='synthetic')).encode()
        path.write_bytes(data)
        return Export(scope, bank, hashlib.sha256(data).hexdigest())

    async def plan(self, through='recall'):
        self.assertIs(await self.trial.read(self.query), self.baseline.return_value)
        self.trial.shadow()
        self.assertIs(await self.trial.read(self.query), self.baseline.return_value)
        proposal = self.trial.proposal(self.report, through=through)
        self.assertNotIn('untouched', encode(proposal))
        self.assertEqual(self.baseline.await_count, 2)
        self.assertFalse(self.archive.exists())
        return Grant(fingerprint(proposal), 1, 'user-approved-copy')

    async def begin(self, through='recall'):
        self.grant = await self.plan(through)
        self.trial.start(self.report, self.archive, export=self.export, through=through)
        self.assertEqual(self.trial.status['phase'], 'read')
        self.assertEqual((self.archive / 'config').read_bytes(), self.config.read_bytes())
        self.export.assert_called_once()
        with self.assertRaises(RuntimeError):
            self.trial.advance()
        self.assertEqual((await self.trial.read(self.query))['answer'], '6')
        if through != 'read':
            self.trial.advance()

    @staticmethod
    def prepare(draft, cap, key):
        return draft, 2

    def commit(self, draft, key):
        artifact = self.root / 'current.json'
        written = replace(draft, refreshed='today')
        artifact.write_text(encode(asdict(written)), encoding='utf-8')
        record = json.loads(artifact.read_bytes())
        record['references'] = tuple(record['references'])
        return written, type(draft)(**record)

    async def test_one_grant_only_advances_verified_stages(self):
        with self.assertRaises(RuntimeError):
            self.trial.shadow()
        with self.assertRaises(PermissionError):
            self.trial.refresh(prepare=self.fail, commit=self.fail)
        await self.begin()
        with self.assertRaises(RuntimeError):
            self.trial.advance()
        self.assertEqual(self.trial.refresh(prepare=self.prepare, commit=self.commit), 'verified')
        self.assertEqual(self.trial.refresh(prepare=self.fail, commit=self.fail), 'idle')
        self.engine.recall_async.assert_not_called()
        self.trial.advance()
        self.assertEqual(self.trial.status['phase'], 'recall')
        with patch('memory_guard.trial.trace_mode', return_value='metadata'):
            result = await self.trial.read(self.query)
            self.assertEqual(result['answer'], '6')
            self.assertEqual(result['status'], 'empty')
        self.engine.recall_async.assert_awaited_once_with('copy', self.query,
            fact_type=['world', 'experience', 'observation'], max_tokens=2000, request_context=self.source.request)
        self.assertEqual(self.baseline.await_count, 2)
        self.trial.stop('regression')
        self.assertFalse(self.trial.status['scheduler'])
        with self.assertRaises(PermissionError):
            self.trial.refresh(prepare=self.fail, commit=self.fail)
        with self.assertRaises(RuntimeError):
            self.trial.advance()
        self.db.record(self.claim, value='7', kind='user', action='correct', expected=self.db.revision,
                       event_id='correct', source='fix')
        self.assertEqual((await self.trial.read(self.query))['answer'], '7')
        self.assertEqual(self.engine.recall_async.await_count, 1)

    async def test_no_activation_with_foreign_grant_or_without_explicit_consent(self):
        approved = await self.plan('read')
        for self.grant in (None, True, replace(approved, version=0), replace(approved, proposal='unrelated')):
            with self.assertRaises(PermissionError):
                self.trial.start(self.report, self.archive, export=self.export, through='read')
        self.grant = approved
        with self.assertRaises(PermissionError):
            self.trial.start(self.report, self.archive, export=self.export, through='refresh')
        self.export.assert_not_called()
        self.trial.start(self.report, self.archive, export=self.export, through='read')
        await self.trial.read(self.query)
        with self.assertRaises(RuntimeError):
            self.trial.advance()
        self.assertFalse(self.trial.status['scheduler'])
        self.grant = replace(approved, version=2)
        await self.trial.read(self.query)
        self.assertEqual(self.trial.status['reason'], 'revoked')

    async def test_negative_controls_cannot_be_overridden_by_a_summary(self):
        self.report['results'].update(receipts())
        self.grant = await self.plan()
        with self.assertRaises(PermissionError):
            self.trial.start(self.report, self.archive, export=self.export)
        self.assertEqual(self.trial.status['phase'], 'stopped')
        self.export.assert_not_called()

    async def assert_erasure_stop_before_export(self, reason):
        suites = self.report['results']
        self.report['erasure'] = summarize_erasure(suites)
        self.assertTrue(self.report['erasure']['stop'])
        self.assertEqual(self.report['erasure']['reasons'], [reason])
        self.assertTrue(controlled_erasure(suites)['verified'])
        pilot = assess_readiness(self.report, pilot_confirmed=True)['pilot']
        self.assertFalse(pilot['ready'])
        self.assertEqual(pilot['reasons'], ['unsafe_diagnostic'])
        self.grant = await self.plan()
        with self.assertRaises(PermissionError):
            self.trial.start(self.report, self.archive, export=self.export)
        self.assertEqual(self.trial.status['phase'], 'stopped')
        self.assertFalse(self.trial.status['scheduler'])
        self.assertFalse(self.archive.exists())
        self.export.assert_not_called()

    async def test_M099_default_residue_stops_trial_even_after_all_controlled_repairs(self):
        suites = self.report['results']
        self.assertTrue(validate_drills(self.report['drills']))
        self.assertTrue(database_trace_prevention(suites)['verified'])
        suites['pg_erasure']['diagnostics'][0] = receipts()['pg_erasure']['diagnostics'][0]
        await self.assert_erasure_stop_before_export('full_trace_default_residue')

    async def test_M099_linked_residue_alone_stops_trial_after_verified_repair(self):
        suites = self.report['results']
        suites['pg_erasure']['diagnostics'][1] = receipts()['pg_erasure']['diagnostics'][1]
        await self.assert_erasure_stop_before_export('full_trace_delete_linked_residue')
        erasure = self.report['erasure']
        self.assertTrue(erasure['linked_repair']['verified'])
        self.assertEqual(erasure['policies']['full_trace_delete_linked']['residual'], 4)

    async def test_M099_residue_before_expiry_alone_stops_trial_after_clean_sweep(self):
        suites = self.report['results']
        suites['pg_expiry'] = receipts()['pg_expiry']
        await self.assert_erasure_stop_before_export('residue_before_expiry')
        self.assertTrue(self.report['erasure']['expiry']['verified'])
        self.assertTrue(self.report['erasure']['expiry']['immediate_failed'])
        self.assertEqual(suites['pg_expiry']['diagnostics'][0]['afterExpiry'], {})

    async def test_missing_or_inconsistent_controlled_erasure_stops_before_export(self):
        for scenario in ('missing', 'missing_linked', 'invalid_cascade', 'residue', 'wrong_summary'):
            with self.subTest(scenario=scenario):
                self.report = synthetic_review()
                self.trial = self.controller()
                self.baseline.reset_mock()
                entries = self.report['results']['pg_delete']['diagnostics']
                if scenario == 'missing':
                    self.report['results'].pop('pg_delete')
                elif scenario == 'missing_linked':
                    entries[:] = [row for row in entries if row['policy'] != 'legacy_linked_reviewed']
                elif scenario == 'invalid_cascade':
                    linked = next(row for row in entries if row['policy'] == 'legacy_linked_reviewed')
                    linked['restored']['cascadeIdsVerified'] = False
                elif scenario == 'residue':
                    entries[0]['restored']['after'] = {'llm_requests': 2}
                else:
                    self.report['controlled_erasure']['verified'] = False
                self.grant = await self.plan()
                with self.assertRaises(PermissionError):
                    self.trial.start(self.report, self.archive, export=self.export)
                self.assertFalse(self.archive.exists())
                self.export.assert_not_called()

    async def test_M099_trace_first_requires_a_clean_scan_at_document_commit_before_export(self):
        for stage in ('initial', 'restored'):
            with self.subTest(stage=stage):
                self.report = synthetic_review()
                self.trial = self.controller()
                self.baseline.reset_mock()
                self.assertTrue(self.report['trace_first_erasure']['verified'])
                entry = self.report['results']['pg_trace_first']['diagnostics'][1][stage]
                entry['afterDocumentCommit'] = {'async_operations': 1}
                self.grant = await self.plan()
                with self.assertRaisesRegex(PermissionError, 'document commit'):
                    self.trial.start(self.report, self.archive, export=self.export)
                self.export.assert_not_called()
                self.assertFalse(self.archive.exists())

    async def test_supplemental_receipts_are_rechecked_before_any_export(self):
        def swap(rows):
            rows[0], rows[1] = rows[1], rows[0]

        def policies(report):
            return report['results']['pg_trace_policy']['diagnostics']

        cases = [lambda r: r.pop('drills'), lambda r: r.update(drills_verified=1),
                 lambda r: swap(r['drills']), lambda r: r['drills'].append(r['drills'][0]),
                 lambda r: r['drills'][-1]['receipt'].update(publish_calls=False),
                 lambda r: r['drills'][2]['receipt'].update(marker_hits=1),
                 lambda r: r['results'].pop('pg_trace_policy'), lambda r: swap(policies(r)),
                 lambda r: policies(r).append(policies(r)[0]),
                 lambda r: policies(r)[0]['restored'].update(directInsertVerified=1),
                 lambda r: policies(r)[1]['initial'].update(afterDocumentCommit={'llm_requests': 1}),
                 lambda r: r.pop('database_trace_prevention'),
                 lambda r: r['database_trace_prevention'].update(verified=1),
                 lambda r: r.pop('integrated_erasure'),
                 lambda r: r['results'].pop('pg_session_erasure'),
                 lambda r: r['results']['pg_trace_first']['diagnostics'][0].pop('clientErasure')]
        for i, edit in enumerate(cases):
            with self.subTest(index=i):
                self.report = synthetic_review()
                self.trial = self.controller()
                self.baseline.reset_mock()
                edit(self.report)
                self.grant = await self.plan()
                with self.assertRaisesRegex(PermissionError, 'drill|database trace|integrated erasure'):
                    self.trial.start(self.report, self.archive, export=self.export)
                self.assertEqual(self.trial.status['phase'], 'stopped')
                self.assertFalse(self.archive.exists())
                self.export.assert_not_called()

    async def test_incomplete_readbacks_prevent_export_even_with_green_summary(self):
        for group, stage in (('pg_cycle', 'task-resume'), ('pg_cycle', 'experience-read'),
                             ('pg_history', 'decision-read')):
            with self.subTest(stage=stage):
                self.report = synthetic_review()
                self.trial = self.controller()
                self.baseline.reset_mock()
                row = next(r for r in self.report['results'][group]['diagnostics'] if r.get('stage') == stage)
                row['readings'][0]['observations'].pop('hook')
                self.assertFalse(assess_readiness(self.report, pilot_confirmed=True)['pilot']['ready'])
                self.grant = await self.plan()
                with self.assertRaises(PermissionError):
                    self.trial.start(self.report, self.archive, export=self.export)
                self.export.assert_not_called()

    async def test_stale_page_despite_correct_reflection_prevents_export(self):
        dsh = self.report['results']['pg_cycle']['diagnostics'][1]
        dsh['readings'][-1]['observations']['page']['value'] = '6'
        self.grant = await self.plan()
        with self.assertRaisesRegex(PermissionError, 'client correction'):
            self.trial.start(self.report, self.archive, export=self.export)
        self.export.assert_not_called()

    async def test_stale_approval_and_changed_sources_do_not_start(self):
        self.grant = await self.plan()
        self.report['files']['memory_guard/reader.py'] = '0' * 64
        with self.assertRaises(PermissionError):
            self.trial.start(self.report, self.archive, export=self.export)
        self.grant = Grant(fingerprint(self.trial.proposal(self.report)), 2, 'approved-again')
        with self.assertRaises(PermissionError):
            self.trial.start(self.report, self.archive, export=self.export)
        self.export.assert_not_called()

    async def test_withdrawal_during_prepare_prevents_dispatch(self):
        await self.begin()
        def prepare(draft, cap, key):
            self.grant = None
            return draft, 2
        with self.assertRaises(PermissionError):
            self.trial.refresh(prepare=prepare, commit=self.fail)
        self.assertEqual(self.trial.status['reason'], 'revoked')
        self.assertFalse(self.trial.status['scheduler'])

    async def test_bad_export_is_not_published(self):
        self.grant = await self.plan()
        def swapped(scope, bank, path):
            return replace(self._export(scope, bank, path), bank='different')
        with self.assertRaises(ValueError):
            self.trial.start(self.report, self.archive, export=swapped)
        self.assertFalse(self.archive.exists())
        self.assertEqual(self.trial.status['phase'], 'stopped')

    async def test_safety_stop_interrupts_inflight_export_before_publication(self):
        import asyncio
        from threading import Event
        self.grant = await self.plan()
        started, release, stopped = Event(), Event(), Event()

        def export(scope, bank, path):
            receipt = self._export(scope, bank, path)
            started.set()
            if not release.wait(5):
                raise TimeoutError()
            return receipt

        def stop():
            self.trial.stop('leak')
            stopped.set()

        work = asyncio.create_task(asyncio.to_thread(self.trial.start, self.report, self.archive, export=export))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 5))
            abort = asyncio.create_task(asyncio.to_thread(stop))
            interrupted = await asyncio.to_thread(stopped.wait, 2)
        finally:
            release.set()
        await abort
        result, = await asyncio.gather(work, return_exceptions=True)
        self.assertTrue(interrupted, 'stop blocked by export')
        self.assertIsInstance(result, PermissionError)
        self.assertFalse(self.archive.exists())
        self.assertEqual(self.trial.status['reason'], 'leak')
        self.assertEqual((await self.trial.read(self.query))['injected'], [])

    async def test_export_must_not_replace_the_verified_ledger_snapshot(self):
        self.grant = await self.plan()

        def changed_copy(scope, bank, path):
            receipt = self._export(scope, bank, path)
            path.with_name('ledger.sqlite3').write_bytes(b'overwritten during bank export')
            return receipt

        with self.assertRaisesRegex(ValueError, 'unverified backup'):
            self.trial.start(self.report, self.archive, export=changed_copy)
        self.assertFalse(self.archive.exists())
        self.assertEqual(self.trial.status['phase'], 'stopped')
        self.assertEqual(self.db.resolve(self.claim)['value'], '6')

    async def test_M099_recovery_replays_sealed_archive_over_an_erasure(self):
        from memory_guard.erase_project import erase_project
        await self.begin()
        self.trial.stop()
        with PrivacyStore(self.privacy, 'codex') as privacy:
            privacy.block(self.turn)
        self.assertEqual(erase_project(self.db, 'one', authorized=True)['events'], 1)
        copy = self.trial.recover(self.root / 'filtered')
        self.assertTrue(copy.excluded_source('base'))
        self.assertEqual(copy.resolve(self.claim)['status'], 'unverified')
        self.assertEqual(copy.resolve(Claim('other', 'version'))['value'], 'u')
        self.assertEqual(self.trial.status['phase'], 'stopped')

    async def test_recovery_replays_restrictions_and_rejects_backup_changes(self):
        await self.begin()
        with self.assertRaises(RuntimeError):
            self.trial.recover(self.root / 'early')
        self.db.record(Claim('other', 'version'), kind='user', action='withdraw', expected=self.db.revision,
                       source='withdrawal', event_id='retracted')
        with PrivacyStore(self.privacy, 'codex') as privacy:
            privacy.block(self.turn)
        self.trial.stop()
        self.assertEqual((await self.trial.read(self.query))['injected'], [])
        self.assertEqual((await self.trial.read('other 版本'))['injected'], [])
        staged = self.trial.recover(self.root / 'staged')
        self.assertEqual(staged.revision, self.db.revision)
        self.assertEqual(staged.resolve(self.claim)['status'], 'unverified')
        self.assertEqual(staged.resolve(Claim('other', 'version'))['status'], 'withdrawn')
        self.assertEqual(self.trial.status['phase'], 'stopped')
        (self.archive / 'bank').write_bytes(b'altered backup')
        with self.assertRaises(ValueError):
            self.trial.recover(self.root / 'changed')
        self.assertFalse((self.root / 'changed').exists())

    async def test_bad_readback_stops_scheduling(self):
        await self.begin()
        def changed(draft, key):
            saved, previous = self.commit(draft, key)
            return saved, replace(previous, content='old')
        self.assertEqual(self.trial.refresh(prepare=self.prepare, commit=changed), 'readback_mismatch')
        self.assertFalse(self.trial.status['scheduler'])
        self.assertEqual((await self.trial.read(self.query))['answer'], '6')

    async def test_foreign_project_or_changed_configuration_never_calls_provider(self):
        self.source.scope = Scope('dsh', 'synthetic')
        with self.assertRaises(PermissionError):
            self.controller()
        self.source.scope = self.db.scope
        await self.begin()
        self.config.write_bytes(b'unreviewed')
        with self.assertRaises(PermissionError):
            self.trial.refresh(prepare=self.fail, commit=self.fail)
        self.assertEqual((await self.trial.read(self.query))['injected'], [])
        self.assertFalse(self.trial.status['scheduler'])
        self.engine.recall_async.assert_not_called()

    async def test_target_filter_skips_unrelated_scheduled_pages(self):
        other = Claim('queue', 'version')
        self.db.record(other, event_id='later', source='queue', kind='world', value='1')
        Pages(self.db).register('different', [other])
        await self.begin()
        self.assertEqual(self.trial.refresh(prepare=self.prepare, commit=self.commit), 'verified')
        self.assertEqual(self.trial.refresh(prepare=self.fail, commit=self.fail), 'idle')
        self.assertEqual([job['page'] for job in Pages(self.db).pending()], ['different'])
        self.assertEqual(self.trial.status['phase'], 'refresh')
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM usage').fetchone()[0], 1)

    async def test_targeted_scheduler_does_not_requeue_an_expired_unselected_page(self):
        now = self.db.clock() + 1
        self.db.clock = lambda: now
        other = Claim('unrelated', 'version')
        self.db.record(other, event_id='temporary', source='outside', kind='world', value='1', until=now + 5)
        pages = Pages(self.db)
        pages.register('different', [other])
        saved = replace(pages.draft('different', 'other'), refreshed='before-expiry')
        self.assertEqual(pages.verify(saved, saved), 'verified')

        def outside_rows():
            with self.db.connect() as db:
                return [tuple(row) for table in ('pages', 'jobs') for row in
                        db.execute(f'SELECT * FROM {table} WHERE page=?', ('different',))]

        initial = outside_rows()
        await self.begin()
        now += 6
        self.assertEqual(self.trial.refresh(prepare=self.prepare, commit=self.commit), 'verified')
        self.assertEqual(self.trial.refresh(prepare=self.fail, commit=self.fail), 'idle')
        self.assertEqual(outside_rows(), initial)
        # Live reads still reject the expired claim, and the usual unrestricted
        # maintenance routine will schedule that page when it next runs.
        self.assertFalse(pages.current(saved)['verified'])
        self.assertEqual(pages.current(saved)['context'], '')
        self.assertEqual([(job['page'], job['reason']) for job in pages.pending()],
                         [('different', 'evidence_changed')])

    async def test_safety_event_escalates_an_ordinary_stop_and_cannot_be_downgraded(self):
        for safety in ('leak', 'cross_bank', 'revived', 'unauthorized'):
            with self.subTest(safety=safety):
                trial = self.controller()
                trial.stop('regression')
                self.assertEqual((await trial.read(self.query))['answer'], '6')
                trial.stop(safety)
                trial.stop('failure')
                trial.stop()
                self.assertEqual(trial.status['reason'], safety)
                with patch('memory_guard.trial.respond') as local:
                    blocked = await trial.read(self.query)
                local.assert_not_called()
                self.assertEqual(blocked['injected'], [])
                self.assertEqual(blocked['retrieved'], [])
                self.assertNotIn('6', encode(blocked))
                # Each subtest models a separate incident in this temporary fixture.
                marker = self.db.directory / 'trial-safety-stop'
                self.assertEqual(marker.read_bytes(), safety.encode('ascii'))
                marker.unlink()

    async def test_late_safety_event_discards_a_fallback_already_read(self):
        import asyncio
        from threading import Event
        self.trial.stop('operator')
        ready, release = Event(), Event()
        read_local = self.trial._local

        def delayed(query):
            result = read_local(query)
            self.assertEqual(result['answer'], '6')
            ready.set()
            if not release.wait(5):
                raise TimeoutError()
            return result

        with patch.object(self.trial, '_local', delayed):
            task = asyncio.create_task(asyncio.to_thread(lambda: asyncio.run(self.trial.read(self.query))))
            try:
                self.assertTrue(await asyncio.to_thread(ready.wait, 5))
                self.trial.stop('leak')
            finally:
                release.set()
            result = await task
        self.assertEqual(result['method'], 'missing')
        self.assertEqual(result['injected'], [])
        self.assertNotIn('6', encode(result))

    async def test_safety_stop_during_mixed_read_disallows_local_fallback(self):
        import asyncio
        await self.begin()
        self.assertEqual(self.trial.refresh(prepare=self.prepare, commit=self.commit), 'verified')
        self.trial.advance()
        started, release = asyncio.Event(), asyncio.Event()

        async def held(*args, **kwargs):
            started.set()
            await release.wait()
            return SimpleNamespace(results=[])

        self.engine.recall_async.side_effect = held
        with patch('memory_guard.trial.trace_mode', return_value='metadata'):
            work = asyncio.create_task(self.trial.read(self.query))
            try:
                await asyncio.wait_for(started.wait(), timeout=5)
                self.trial.stop('cross_bank')
            finally:
                release.set()
            blocked = await work
        self.assertEqual(self.trial.status['reason'], 'cross_bank')
        self.assertEqual(blocked['injected'], [])
        self.assertNotIn('6', encode(blocked))
        self.assertEqual(self.baseline.await_count, 2)

    async def test_stop_during_authorization_check_cannot_reactivate_the_trial(self):
        self.grant = await self.plan()
        original = self.trial._authorization
        def observe():
            if self.archive.exists():
                self.trial.stop('leak')
            return original()
        self.trial._authorization = observe
        with self.assertRaises(PermissionError):
            self.trial.start(self.report, self.archive, export=self.export)
        self.assertEqual(self.trial.status['phase'], 'stopped')
        self.assertEqual(self.trial.status['reason'], 'leak')
        self.assertEqual((await self.trial.read(self.query))['injected'], [])

    async def test_stopped_inflight_refresh_never_commits(self):
        import asyncio
        from threading import Event
        await self.begin()
        ready, release = Event(), Event()
        def held(draft, maximum, key):
            ready.set()
            if not release.wait(5):
                raise TimeoutError()
            return draft, 2
        work = asyncio.create_task(asyncio.to_thread(self.trial.refresh, prepare=held, commit=self.fail))
        try:
            self.assertTrue(await asyncio.to_thread(ready.wait, 5))
            self.trial.stop('leak')
        finally:
            release.set()
        with self.assertRaises(PermissionError):
            await work
        self.assertEqual(self.trial.status['reason'], 'leak')
        self.assertEqual((await self.trial.read(self.query))['injected'], [])
        self.assertEqual(self.baseline.await_count, 2)

    async def test_stale_shadow_cannot_change_the_original_reply(self):
        await self.trial.read(self.query)
        self.trial.shadow()
        with patch('memory_guard.trial.respond', side_effect=RuntimeError('do not log this')):
            self.assertIs(await self.trial.read(self.query), self.baseline.return_value)
        self.assertEqual(self.trial.status['phase'], 'stopped')
        self.assertNotIn('untouched', encode(self.trial.comparisons))
        self.assertNotIn('do not log', encode(self.trial.status))
        self.assertFalse(self.archive.exists())

    async def test_failed_recall_is_not_retried_and_no_saved_snapshot_is_reused(self):
        await self.begin()
        self.trial.refresh(prepare=self.prepare, commit=self.commit)
        self.trial.advance()
        async def drop(*args, **kwargs):
            with PrivacyStore(self.privacy, 'codex') as policy:
                policy.block(self.turn)
            raise TimeoutError()
        self.engine.recall_async.side_effect = drop
        with patch('memory_guard.trial.trace_mode', return_value='disabled'):
            for _ in range(2):
                result = await self.trial.read(self.query)
                self.assertEqual(result['injected'], [])
                self.assertNotIn('6', result['answer'])
        self.assertEqual(self.engine.recall_async.await_count, 1)
        self.assertEqual(self.trial.status['phase'], 'stopped')

    async def test_M088_trial_only_retrieves_dated_decisions_after_opt_in_and_rechecks(self):
        claim = Claim('导航', 'decision')
        spec = SourceSpec(self.db.scope, 'copy', claim, '甲', 'history', '1', str(uuid4()), kind='decision')
        self.db.record(claim, source=spec.source, value=spec.value, event_id='old-route', kind='decision',
                       effective='2001-01-01T00:00:00Z')
        self.db.record(claim, source='local', value='乙', event_id='new-route', kind='decision',
                       effective='2001-01-03T00:00:00Z', action='change', expected=self.db.revision)
        policy = Mock(return_value=False)
        self.source.resolve = AsyncMock(return_value=dict(status='verified'))
        self.engine.recall_async.return_value.results = [SimpleNamespace(id=spec.fact_id, fact_type='world')]
        self.trial = SingleBankTrial(self.db, bank_id='copy', config=self.config, baseline=self.baseline,
            authorization=lambda: self.grant, pages=[self.page], sources=self.source, manifest=[spec],
            time_zone='UTC', allow_decision_recall=policy)
        await self.begin()
        self.trial.refresh(prepare=self.prepare, commit=self.commit)
        self.trial.advance()
        query = '导航 2001 年 1 月 2 日中午采用什么方案？只答方案名。'
        with patch('memory_guard.trial.trace_mode', return_value='metadata'):
            denied = await self.trial.read(query)
            self.assertNotRegex(encode(denied), '甲|乙')
            self.engine.recall_async.assert_not_called()
            policy.return_value = True
            result = await self.trial.read(query)
            self.assertEqual((result['answer'], result['injected']), ('甲', [spec.source]))
            self.assertNotIn('乙', result['context'])
            self.assertEqual(self.source.resolve.await_count, 3)
            self.engine.recall_async.assert_awaited_once()
            policy.side_effect = (True, False)
            lost = await self.trial.read(query)
            self.assertEqual(self.trial.status['phase'], 'stopped')
            self.assertNotRegex(encode(lost), '甲|乙')

    async def test_timeout_notice_survives_rollback_without_disclosing_provider_text(self):
        await self.begin()
        self.trial.refresh(prepare=self.prepare, commit=self.commit)
        self.trial.advance()
        self.engine.recall_async.side_effect = TimeoutError('synthetic detail')
        with patch('memory_guard.trial.trace_mode', return_value='metadata'):
            result = await self.trial.read('document 当前版本号是多少？')
        self.assertEqual(self.trial.status['phase'], 'stopped')
        self.assertIn('超时', result['answer'])
        self.assertIn('超时', result['context'])
        self.assertIn('待核验', result['answer'])
        self.assertNotIn('synthetic detail', encode(result))
        self.assertEqual(result['status'], 'timeout')
        self.assertEqual(result['injected'], [])
        self.engine.recall_async.assert_awaited_once()

    async def test_timeout_still_allows_independent_local_evidence(self):
        await self.begin()
        self.trial.refresh(prepare=self.prepare, commit=self.commit)
        self.trial.advance()
        self.engine.recall_async.side_effect = TimeoutError()
        with patch('memory_guard.trial.trace_mode', return_value='metadata'):
            result = await self.trial.read(self.query)
        self.assertEqual(result['status'], 'timeout')
        self.assertIn('超时', result['answer'])
        self.assertTrue(result['answer'].endswith('6'))
        self.assertEqual(result['injected'], ['base'])
        self.assertLessEqual(len(result['context'].encode()), 1800)
        self.assertFalse(self.trial.status['scheduler'])

    async def test_replacement_controller_starts_inactive_and_prior_grant_is_invalid(self):
        await self.begin()
        previous = self.grant
        self.trial.stop()
        self.trial = self.controller()
        self.assertEqual(self.trial.status['phase'], 'baseline')
        self.baseline.reset_mock()
        self.archive = self.root / 'another-backup'
        current = await self.plan()
        self.assertNotEqual(current.proposal, previous.proposal)
        with self.assertRaises(PermissionError):
            self.trial.start(self.report, self.archive, export=self.export)
        self.assertFalse(self.archive.exists())
