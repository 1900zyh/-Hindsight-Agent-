"""Scoped host simulations using synthetic files and no erasure operations."""
from copy import deepcopy
from contextlib import ExitStack
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

from memory_guard.ledger import Claim, encode, fingerprint
from memory_guard.privacy import PrivacyStore
from memory_guard.readiness import M099_SUITES, assess_readiness
from memory_guard.trial import Grant, _require_evidence
from tests_guard import test_trial as trial_fixture
from tests_guard.test_scoped_readiness import scoped_report


def scoped_review():
    """Build controller evidence while excluding the unmeasured deletion case."""
    report = trial_fixture.synthetic_review()
    scope = scoped_report()
    del report['scenarios']['M099']
    report['scenarios']['M100']['tests']['test'] = [99]
    report['results']['test'] = scope['results']['test']
    for key in ('counts', 'skipped_cases', 'skipped_suites', 'pilot_eligible'):
        report[key] = scope[key]
    for suite in M099_SUITES:
        report['results'].pop(suite, None)
    for key in ('erasure', 'controlled_erasure', 'trace_first_erasure',
                'database_trace_prevention', 'integrated_erasure'):
        report.pop(key, None)
    return report


class ScopedTrialTests(unittest.IsolatedAsyncioTestCase):
    controller = trial_fixture.TrialTests.controller
    _export = trial_fixture.TrialTests._export
    prepare = staticmethod(trial_fixture.TrialTests.prepare)
    commit = trial_fixture.TrialTests.commit

    def setUp(self):
        trial_fixture.TrialTests.setUp(self)
        self.report = scoped_review()

    async def plan(self, through='recall', trial_scope='without-erasure'):
        self.assertIs(await self.trial.read(self.query), self.baseline.return_value)
        self.trial.shadow()
        self.assertIs(await self.trial.read(self.query), self.baseline.return_value)
        proposal = self.trial.proposal(self.report, through=through, trial_scope=trial_scope)
        self.assertEqual(proposal['trial_scope'], trial_scope)
        self.assertNotIn('untouched', encode(proposal))
        return Grant(fingerprint(proposal), 1, 'approved-scoped-copy')

    async def begin(self, through='recall'):
        self.grant = await self.plan(through)
        self.trial.start(self.report, self.archive, export=self.export, through=through,
                         trial_scope='without-erasure')
        self.assertEqual(self.trial.status['phase'], 'read')
        self.assertEqual((self.archive / 'config').read_bytes(), self.config.read_bytes())
        self.export.assert_called_once()

    async def test_scoped_plan_runs_verified_stages_without_deletion_acceptance(self):
        with ExitStack() as stack:
            for name in ('summarize_erasure', 'controlled_erasure', 'trace_first_erasure',
                         'database_trace_prevention', 'integrated_erasure'):
                stack.enter_context(patch('memory_guard.trial.' + name, side_effect=AssertionError(name)))
            await self.begin()
        manifest = json.loads((self.archive / 'manifest.json').read_text('utf-8'))
        self.assertEqual(manifest['plan']['trial_scope'], 'without-erasure')
        self.assertEqual(manifest['grant']['proposal'], fingerprint(manifest['plan']))
        with self.assertRaises(RuntimeError):
            self.trial.advance()
        self.assertEqual((await self.trial.read(self.query))['answer'], '6')
        self.trial.advance()
        self.assertEqual(self.trial.status['phase'], 'refresh')
        self.assertEqual(self.trial.refresh(prepare=self.prepare, commit=self.commit), 'verified')
        self.trial.advance()
        self.assertEqual(self.trial.status['phase'], 'recall')
        with patch('memory_guard.trial.trace_mode', return_value='metadata'):
            result = await self.trial.read(self.query)
        self.assertEqual(result['answer'], '6')
        self.engine.recall_async.assert_awaited_once()
        readiness = assess_readiness(self.report, pilot_confirmed=True, trial_scope='without-erasure')
        self.assertEqual(readiness['unverified'], ['M099'])
        self.assertFalse(readiness['rollout']['ready'])

    async def test_default_scope_rejects_skipped_evidence_before_export(self):
        self.grant = await self.plan('read', 'full')
        with self.assertRaisesRegex(PermissionError, 'scoped report'):
            self.trial.start(self.report, self.archive, export=self.export, through='read')
        self.export.assert_not_called()
        self.assertFalse(self.archive.exists())

    async def test_full_and_scoped_grants_are_not_interchangeable(self):
        self.grant = await self.plan('read')
        scoped = self.trial.proposal(self.report, through='read', trial_scope='without-erasure')
        full = self.trial.proposal(self.report, through='read')
        self.assertNotEqual(fingerprint(full), fingerprint(scoped))
        with self.assertRaisesRegex(PermissionError, 'explicit authorization'):
            self.trial.start(self.report, self.archive, export=self.export, through='read')
        self.grant = Grant(fingerprint(full), 1, 'approved-full-copy')
        with self.assertRaisesRegex(PermissionError, 'explicit authorization'):
            self.trial.start(self.report, self.archive, export=self.export, through='read',
                             trial_scope='without-erasure')
        self.export.assert_not_called()

    async def test_unknown_scope_is_rejected_without_side_effects(self):
        await self.plan('read')
        for scope in (None, True, [], {}, 'partial', 'without_erasure'):
            with self.subTest(scope=scope):
                with self.assertRaisesRegex(ValueError, 'unknown trial scope'):
                    self.trial.proposal(self.report, through='read', trial_scope=scope)
                with self.assertRaisesRegex(ValueError, 'unknown trial scope'):
                    self.trial.start(self.report, self.archive, export=self.export, through='read', trial_scope=scope)
                with self.assertRaisesRegex(ValueError, 'unknown trial scope'):
                    _require_evidence(self.report, trial_scope=scope)
        self.export.assert_not_called()

    async def test_no_live_authorization_cannot_start_scoped_plan(self):
        approved = await self.plan('read')
        for grant in (None, True, replace(approved, version=0), replace(approved, proposal='foreign')):
            self.grant = grant
            with self.subTest(grant=grant):
                with self.assertRaises(PermissionError):
                    self.trial.start(self.report, self.archive, export=self.export, through='read',
                                     trial_scope='without-erasure')
        self.export.assert_not_called()

    async def test_live_withdrawal_stops_scoped_scheduler(self):
        await self.begin()
        await self.trial.read(self.query)
        self.trial.advance()
        self.grant = None
        with self.assertRaises(PermissionError):
            self.trial.refresh(prepare=self.fail, commit=self.fail)
        self.assertEqual(self.trial.status['reason'], 'revoked')
        self.assertFalse(self.trial.status['scheduler'])

    async def test_scoped_backup_mutation_blocks_transition(self):
        await self.begin()
        await self.trial.read(self.query)
        (self.archive / 'bank').write_text('changed', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'backup changed'):
            self.trial.advance()
        self.assertFalse(self.trial.status['scheduler'])

    async def test_scoped_recovery_preserves_withdrawal_and_privacy(self):
        await self.begin()
        self.db.record(Claim('other', 'version'), kind='user', action='withdraw', expected=self.db.revision,
                       source='withdrawal', event_id='retracted')
        with PrivacyStore(self.privacy, 'codex') as privacy:
            privacy.block(self.turn)
        self.trial.stop()
        self.assertEqual((await self.trial.read(self.query))['injected'], [])
        self.assertEqual((await self.trial.read('other 版本'))['injected'], [])
        recovered = self.trial.recover(self.root / 'filtered')
        self.assertEqual(recovered.revision, self.db.revision)
        self.assertEqual(recovered.resolve(self.claim)['status'], 'unverified')
        self.assertEqual(recovered.resolve(Claim('other', 'version'))['status'], 'withdrawn')
        self.assertEqual(self.trial.status['phase'], 'stopped')
        (self.archive / 'bank').write_text('changed', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'backup changed'):
            self.trial.recover(self.root / 'changed')
        self.assertFalse((self.root / 'changed').exists())

    async def test_scoped_read_only_grant_cannot_advance(self):
        await self.begin('read')
        await self.trial.read(self.query)
        with self.assertRaises(RuntimeError):
            self.trial.advance()
        with self.assertRaises(PermissionError):
            self.trial.refresh(prepare=self.fail, commit=self.fail)
        self.engine.recall_async.assert_not_called()

    async def test_scoped_recall_keeps_trace_policy_guard(self):
        await self.begin()
        await self.trial.read(self.query)
        self.trial.advance()
        self.trial.refresh(prepare=self.prepare, commit=self.commit)
        self.trial.advance()
        with patch('memory_guard.trial.trace_mode', return_value=None):
            result = await self.trial.read(self.query)
        self.assertEqual(result['answer'], '6')
        self.assertEqual(self.trial.status['phase'], 'stopped')
        self.engine.recall_async.assert_not_called()
        self.assertEqual(self.baseline.await_count, 2)

    def test_remaining_evidence_cannot_be_waived_by_scoped_flag(self):
        _require_evidence(self.report, trial_scope='without-erasure')
        edits = [lambda r: r.update(stop=True), lambda r: r.update(source_checked=False),
                 lambda r: r['files'].update({'memory_guard/trial.py': '0' * 64}),
                 lambda r: r['scenarios']['M001'].update(result='失败'),
                 lambda r: r['results']['test']['diagnostics'].append({'violations': ['leak']}),
                 lambda r: r.update(drills_verified=False), lambda r: r['drills'].pop(),
                 lambda r: r.update(client_cycles_verified=False),
                 lambda r: r['results']['pg_cycle']['diagnostics'][1]['readings'][-1]['observations']['page'].update(value='6'),
                 lambda r: r['results']['pg_missing']['diagnostics'][0].update(invalidPages=5),
                 lambda r: r['results']['pg_recall']['diagnostics'][0].update(pending_world=42),
                 lambda r: r['results']['pg_refresh']['diagnostics'][0]['measurements'][0]['candidate'].update(rejected=True)]
        for index, edit in enumerate(edits):
            with self.subTest(index=index):
                report = deepcopy(self.report)
                edit(report)
                with self.assertRaises(PermissionError):
                    _require_evidence(report, trial_scope='without-erasure')

    def test_extra_skips_and_erasure_results_are_rejected(self):
        for group in M099_SUITES:
            report = deepcopy(self.report)
            report['results'][group] = dict(tests=[], count=0, diagnostics=[])
            with self.subTest(group=group), self.assertRaises(PermissionError):
                _require_evidence(report, trial_scope='without-erasure')
        for key, value in (('skipped_cases', ['M099', 'M020']),
                           ('skipped_suites', sorted(M099_SUITES) + ['pg_guarded']),
                           ('pilot_eligible', True)):
            with self.subTest(key=key), self.assertRaises(PermissionError):
                _require_evidence(self.report | {key: value}, trial_scope='without-erasure')

    async def _assert_safety_stop(self, reason):
        await self.begin()
        self.trial.stop(reason)
        result = await self.trial.read(self.query)
        self.assertEqual(result['injected'], [])
        self.assertEqual(self.trial.status['reason'], reason)
        self.assertFalse(self.trial.status['scheduler'])
        self.assertEqual(self.controller().status['reason'], reason)
        with self.assertRaises(PermissionError):
            self.trial.recover(self.root / 'restored')
        self.engine.recall_async.assert_not_called()

    async def test_scoped_cross_bank_incident_remains_latched(self):
        await self._assert_safety_stop('cross_bank')

    async def test_scoped_leak_incident_remains_latched(self):
        await self._assert_safety_stop('leak')

    async def test_scoped_unauthorized_incident_remains_latched(self):
        await self._assert_safety_stop('unauthorized')

    async def test_scoped_revival_incident_remains_latched(self):
        await self._assert_safety_stop('revived')


if __name__ == '__main__':
    unittest.main()
