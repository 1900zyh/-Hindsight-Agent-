"""Durable project safety stops using temporary controller fixtures only."""
import asyncio
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from memory_guard.ledger import Ledger, Scope
from memory_guard.maintenance import CrossProjectPublication
from memory_guard.trial import SingleBankTrial
from tests_guard import test_trial


class TrialStopTests(unittest.IsolatedAsyncioTestCase):
    # Share the host simulation without collecting its test methods a second time.
    setUp = test_trial.TrialTests.setUp
    controller = test_trial.TrialTests.controller
    _export = test_trial.TrialTests._export
    plan = test_trial.TrialTests.plan
    begin = test_trial.TrialTests.begin
    prepare = staticmethod(test_trial.TrialTests.prepare)
    commit = test_trial.TrialTests.commit

    @property
    def marker(self):
        return self.db.directory / 'trial-safety-stop'

    async def assert_blocked(self, trial, reason):
        with patch.object(trial, '_local') as local:
            result = await trial.read(self.query)
            local.assert_not_called()
        self.assertEqual(result['method'], 'missing')
        self.assertEqual((result['retrieved'], result['injected']), ([], []))
        self.assertEqual(trial.status['reason'], reason)
        self.assertEqual(trial.status['phase'], 'stopped')
        self.assertFalse(trial.status['scheduler'])
        with self.assertRaises(PermissionError):
            trial.refresh(prepare=self.fail, commit=self.fail)

    async def test_another_process_stops_existing_and_replacement_controllers(self):
        code = '''
import sys
from memory_guard.ledger import Ledger, Scope
from memory_guard.trial import SingleBankTrial
ledger = Ledger(sys.argv[1], Scope('codex', 'synthetic'))
trial = SingleBankTrial(ledger, bank_id='copy', config=sys.argv[2], baseline=None, authorization=None)
trial.stop('leak')
'''
        await asyncio.to_thread(subprocess.run, [sys.executable, '-B', '-X', 'utf8', '-c', code,
                                str(self.root / 'active'), str(self.config)], check=True, timeout=15,
                                cwd=Path(__file__).resolve().parents[1])
        for trial in (self.trial, self.controller()):
            await self.assert_blocked(trial, 'leak')
            with self.assertRaises(RuntimeError):
                trial.shadow()
        self.assertEqual(self.marker.read_bytes(), b'leak')
        self.baseline.assert_not_called()
        other = Ledger(self.root / 'active', Scope('codex', 'independent'), create=True)
        clean = SingleBankTrial(other, bank_id='other', config=self.config, baseline=self.baseline,
                                authorization=lambda: None)
        self.assertIs(await clean.read(self.query), self.baseline.return_value)

    async def test_parallel_incidents_preserve_the_first_reason(self):
        peer = self.controller()
        await asyncio.gather(asyncio.to_thread(self.trial.stop, 'revived'),
                             asyncio.to_thread(peer.stop, 'unauthorized'))
        reason = self.marker.read_text('ascii')
        self.assertIn(reason, ('revived', 'unauthorized'))
        for trial in (self.trial, peer, self.controller()):
            trial.stop('failure')
            trial.stop('cross_bank')
            await self.assert_blocked(trial, reason)
        self.assertEqual(self.marker.read_text('ascii'), reason)

    async def test_interrupted_or_invalid_marker_blocks_baseline_and_local_fallback(self):
        for raw in (b'', b'operator', b'private incident detail', b'\xff'):
            self.marker.write_bytes(raw)
            trial = self.controller()
            await self.assert_blocked(trial, 'unverified_stop')
            self.assertEqual(self.marker.read_bytes(), raw)
        self.baseline.assert_not_called()

    async def test_ordinary_stops_do_not_create_a_marker(self):
        for reason in ('operator', 'regression', 'revoked', 'failure'):
            trial = self.controller()
            trial.stop(reason)
            self.assertEqual((await trial.read(self.query))['answer'], '6')
            self.assertFalse(self.marker.exists())
        self.assertEqual(self.controller().status['phase'], 'baseline')

    async def test_peer_stop_discards_inflight_baseline(self):
        peer = self.controller()

        async def baseline(*args):
            peer.stop('unauthorized')
            return {'answer': 'must not escape'}

        self.baseline.side_effect = baseline
        with self.assertRaisesRegex(RuntimeError, 'route changed'):
            await self.trial.read(self.query)
        self.assertEqual(self.trial.comparisons, [])
        await self.assert_blocked(self.trial, 'unauthorized')

    async def test_peer_stop_during_prepare_blocks_commit_and_archive_recovery(self):
        await self.begin()
        peer = self.controller()

        def prepare(draft, cap, key):
            peer.stop('revived')
            return draft, 2

        with self.assertRaises(PermissionError):
            self.trial.refresh(prepare=prepare, commit=self.fail)
        await self.assert_blocked(self.trial, 'revived')
        with self.assertRaises(PermissionError):
            self.trial.recover(self.root / 'recovered')
        self.assertFalse((self.root / 'recovered').exists())
        self.assertFalse((self.archive / self.marker.name).exists())

    async def test_foreign_write_receipt_latches_before_local_fallback(self):
        await self.begin()

        def commit(draft, key):
            return replace(draft, project='different'), draft

        with self.assertRaises(CrossProjectPublication):
            self.trial.refresh(prepare=self.prepare, commit=commit)
        await self.assert_blocked(self.trial, 'cross_bank')
        await self.assert_blocked(self.controller(), 'cross_bank')

    async def _foreign_candidate(self, tokens, *, charged, uncertain, pause):
        await self.begin()

        def prepare(draft, cap, key):
            return replace(draft, project='different'), tokens

        with self.assertRaises(CrossProjectPublication):
            self.trial.refresh(prepare=prepare, commit=self.fail)
        await self.assert_blocked(self.trial, 'cross_bank')
        await self.assert_blocked(self.controller(), 'cross_bank')
        self.assertEqual(self.trial._worker.usage(), dict(charged=charged, requests=1, uncertain=uncertain))
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT ticket FROM worker WHERE slot=0').fetchone()[0], pause)

    async def test_foreign_candidate_with_missing_usage_keeps_reservation(self):
        await self._foreign_candidate(None, charged=self.trial._worker.maximum, uncertain=1, pause='unverified_usage')

    async def test_foreign_candidate_with_unstorable_usage_keeps_reservation(self):
        await self._foreign_candidate(2**63, charged=self.trial._worker.maximum, uncertain=1, pause='unverified_usage')

    async def test_foreign_candidate_over_budget_charges_full_usage(self):
        tokens = self.trial._worker.maximum + 1
        await self._foreign_candidate(tokens, charged=tokens, uncertain=0, pause='over_budget')

    async def test_foreign_candidate_with_valid_usage_is_still_charged(self):
        await self._foreign_candidate(2, charged=2, uncertain=0, pause='wrong_scope')

    async def test_legacy_foreign_write_with_invalid_usage_keeps_reservation(self):
        def publish(draft, cap, key):
            return replace(draft, project='different'), draft, -1

        worker = self.trial._worker
        with self.assertRaises(CrossProjectPublication):
            worker.step(publish)
        self.assertTrue(worker.paused())
        self.assertEqual(worker.usage(), dict(charged=worker.maximum, requests=1, uncertain=1))

    async def test_legacy_foreign_readback_over_budget_charges_full_usage(self):
        def publish(draft, cap, key):
            return None, replace(draft, client='dsh'), cap + 2

        worker = self.trial._worker
        with self.assertRaises(CrossProjectPublication):
            worker.step(publish)
        self.assertTrue(worker.paused())
        self.assertEqual(worker.usage(), dict(charged=worker.maximum + 2, requests=1, uncertain=0))

    async def test_foreign_readback_latches_for_existing_peer(self):
        peer = self.controller()
        await self.begin()

        def commit(draft, key):
            return draft, replace(draft, client='dsh')

        with self.assertRaises(CrossProjectPublication):
            self.trial.refresh(prepare=self.prepare, commit=commit)
        await self.assert_blocked(peer, 'cross_bank')
        self.assertEqual(self.marker.read_bytes(), b'cross_bank')

    async def test_bad_write_receipt_does_not_mask_foreign_readback(self):
        await self.begin()

        def commit(draft, key):
            return None, replace(draft, project='different')

        with self.assertRaises(CrossProjectPublication):
            self.trial.refresh(prepare=self.prepare, commit=commit)
        await self.assert_blocked(self.trial, 'cross_bank')

    async def test_unrelated_revision_mismatch_is_an_ordinary_failure(self):
        await self.begin()

        def commit(draft, key):
            return replace(draft, revision=draft.revision + 1), draft

        with self.assertRaisesRegex(ValueError, 'publication scope mismatch'):
            self.trial.refresh(prepare=self.prepare, commit=commit)
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.trial.status['reason'], 'failure')
        self.assertEqual((await self.trial.read(self.query))['answer'], '6')
