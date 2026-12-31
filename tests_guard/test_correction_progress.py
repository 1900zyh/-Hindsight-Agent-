"""Verify the bounded correction receipt using only synthetic local records."""
from dataclasses import replace
import tempfile
import unittest
from unittest.mock import patch

from memory_guard import Claim, Ledger, Scope
from memory_guard.correction_progress import correction_progress
from memory_guard.ledger import encode
from memory_guard.pages import Pages
from memory_guard.privacy import PrivacyStore


class CorrectionProgressTests(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(tempfile.TemporaryDirectory())
        self.now = 20
        self.ledger = Ledger(self.home, Scope('codex', 'REDACTED-PROJECT'), create=True, clock=lambda: self.now)
        self.pages = Pages(self.ledger)
        self.claim = Claim('PRIVATE-SUBJECT', 'version', branch='main')
        self.event = 'PRIVATE-EVENT'
        self.source = 'PRIVATE-SOURCE'

    def record(self, action='correct', **options):
        data = dict(kind='user', source=self.source, event_id=self.event, expected=self.ledger.revision)
        if action != 'withdraw':
            data['value'] = 'PRIVATE-VALUE'
        return self.ledger.record(self.claim, action=action, **(data | options))

    def receipt(self, event=None, branch='main'):
        return correction_progress(self.ledger, self.event if event is None else event, branch)

    def publish(self, page):
        draft = replace(self.pages.draft(page, 'Progress'), refreshed=str(self.now))
        self.assertEqual(self.pages.verify(draft, draft), 'verified')

    def test_saved_old_disabled_and_page_readback_remain_independent(self):
        self.pages.register('PRIVATE-PAGE', [self.claim])
        self.record('fact', event_id='old', source='old-doc', value='PRIVATE-OLD')
        self.publish('PRIVATE-PAGE')
        self.now += 1
        self.record(reason='PRIVATE-EXPLANATION')
        initial_bytes = self.ledger.path.read_bytes()
        with patch.object(Pages, 'reconcile', side_effect=AssertionError('attempted write')):
            first = self.receipt()
        self.assertEqual((first['saved'], first['old_disabled'], first['affected_pages'], first['verified_pages']),
                         (True, True, 1, 0))
        self.assertEqual(first['reasons'], ['readback_pending'])
        self.assertEqual(self.ledger.path.read_bytes(), initial_bytes)
        self.publish('PRIVATE-PAGE')
        final = self.receipt()
        self.assertEqual((final['affected_pages'], final['verified_pages'], final['reasons']), (1, 1, []))
        self.assertIn('其他读取入口', final['next_step'])
        self.assertNotIn('PRIVATE', encode([first, final]))
        self.assertNotIn('已同步', encode([first, final]))

    def test_outdated_page_evidence_is_detected_without_reconciliation(self):
        expiring = Claim('helper', 'version', branch='main')
        self.pages.register('PRIVATE-PAGE', [self.claim, expiring])
        self.ledger.record(expiring, event_id='extra', source='other', kind='world', value='ready', until=23)
        self.record()
        self.publish('PRIVATE-PAGE')
        self.now = 23
        data = self.ledger.path.read_bytes()
        result = self.receipt()
        self.assertEqual(result['verified_pages'], 0)
        self.assertEqual(result['reasons'], ['evidence_changed', 'missing_evidence'])
        self.assertEqual(self.ledger.path.read_bytes(), data)
        with self.ledger.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM pages').fetchone()[0], 'verified')

    def test_mixed_branch_private_and_superseded_queries_are_omitted(self):
        alternate = Claim('release item', 'version', branch='release')
        self.pages.register('private-mixed-page', [self.claim, alternate])
        with PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', 'codex') as policy:
            self.record(turn_ref=policy.turn_ref('turn-1'))
            self.assertEqual(self.receipt()['affected_pages'], 0)
            self.assertIsNone(self.receipt(branch='release'))
            self.assertIsNone(self.receipt(branch=''))
            self.assertIsNone(self.receipt(event='not-recorded'))
            self.now += 1
            self.record(source='new-source', event_id='last', turn_ref=policy.turn_ref('turn-2'))
            self.assertIsNone(self.receipt())
            self.assertTrue(self.receipt(event='last')['saved'])
            policy.block('turn-2')
            self.assertIsNone(self.receipt(event='last'))
            self.assertIsNone(self.receipt())

    def test_shared_provenance_with_a_blocked_turn_is_omitted(self):
        with PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', 'codex') as policy:
            self.record(turn_ref=policy.turn_ref('correction'))
            self.ledger.record(Claim('separate', 'version'), kind='world', value='test', source=self.source,
                               event_id='same-source', turn_ref=policy.turn_ref('other'))
            self.assertTrue(self.receipt()['saved'])
            policy.block('other')
            self.assertIsNone(self.receipt())

    def test_other_clients_projects_and_unrelated_events_never_supply_receipts(self):
        self.record()
        for scope in (Scope('dsh', self.ledger.scope.project), Scope('codex', 'other')):
            other = Ledger(self.home, scope, create=True)
            self.assertIsNone(correction_progress(other, self.event, 'main'))
            other.record(self.claim, event_id=self.event, source='other', kind='world', value='6')
            self.assertIsNone(correction_progress(other, self.event, 'main'))
        self.assertEqual(self.receipt()['reasons'], ['no_bound_pages'])

    def test_partial_page_readbacks_cannot_mask_a_missing_or_stale_receipt(self):
        for name in ('ok', 'pending', 'incomplete'):
            self.pages.register(name, [self.claim])
        self.record()
        self.publish('ok')
        self.publish('incomplete')
        with self.ledger.connect(write=True) as db:
            db.execute("UPDATE pages SET stamp='' WHERE page='incomplete'")
        result = self.receipt()
        self.assertEqual((result['affected_pages'], result['verified_pages']), (3, 1))
        self.assertEqual(result['reasons'], ['evidence_changed', 'readback_pending'])

    def test_removed_source_and_paused_correction_never_supply_receipts(self):
        self.record()
        with self.ledger.connect(write=True) as db:
            db.execute('INSERT INTO source_holds VALUES (?, ?)', (self.source, 'missing_document'))
        self.assertIsNone(self.receipt())
        with self.ledger.connect(write=True) as db:
            db.execute('DELETE FROM source_holds WHERE source=?', (self.source,))
        self.ledger.record(self.claim, action='remove_source', event_id='remove', expected=self.ledger.revision,
                           source=self.source, kind='user')
        self.assertIsNone(self.receipt())

    def test_external_page_cannot_be_confirmed_from_local_job_receipt(self):
        self.pages.register('external-page', [self.claim])
        self.record(source='hs-external-opaque')
        self.publish('external-page')
        receipt = self.receipt()
        self.assertEqual((receipt['affected_pages'], receipt['verified_pages']), (1, 0))
        self.assertEqual(receipt['reasons'], ['live_readback_required'])
        self.assertNotIn('hs-external-opaque', encode(receipt))

    def test_future_withdrawal_does_not_disable_before_its_effective_time(self):
        self.pages.register('withdrawn-page', [self.claim])
        self.record('fact', event_id='old', source='earlier', value='previous')
        self.publish('withdrawn-page')
        self.record('withdraw', effective=23)
        first = self.receipt()
        self.assertEqual((first['saved'], first['old_disabled'], first['reasons']), (True, False, ['not_effective']))
        self.now = 23
        final = self.receipt()
        self.assertTrue(final['old_disabled'])
        self.assertEqual(final['verified_pages'], 0)
        self.assertIn('withdrawn', final['reasons'])
        self.assertIsNone(self.receipt(event='old'))

    def test_diagnostic_codes_cannot_echo_stored_error_text(self):
        self.pages.register('PRIVATE-PAGE', [self.claim])
        revision = self.record()
        with self.ledger.connect(write=True) as db:
            db.execute('UPDATE jobs SET reason=? WHERE rev=?', ('PRIVATE-ERROR', revision))
        self.assertEqual(self.receipt()['reasons'], ['readback_pending'])
        self.assertNotIn('PRIVATE-ERROR', encode(self.receipt()))
        with self.ledger.connect(write=True) as db:
            db.execute('UPDATE jobs SET reason=? WHERE rev=?', ('readback_mismatch', revision))
        self.assertEqual(self.receipt()['reasons'], ['readback_mismatch'])
