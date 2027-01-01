"""Synthetic DSH storage composition, without an engine or model call."""
import asyncio
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from memory_guard import Claim, Ledger, Scope
from memory_guard.dsh_storage import DshHostStorage, UserRevision
from memory_guard.guarded_retain import GuardedRetain
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key


class Writer(GuardedRetain):
    def __init__(self, ledger):
        self.scope, self.bank = ledger.scope, 'selected'
        self.path = ledger.directory.parent / 'privacy.sqlite3'
        self.calls, self.reads = 0, 0
        self.result = 'retained'
        self.started, self.release = asyncio.Event(), asyncio.Event()
        self.pause = False

    def receipt(self, turn, status):
        with PrivacyStore(self.path, 'dsh', readonly=True) as policy:
            document = 'turn-' + policy.turn_ref(turn_key(turn.project, turn.turn_id))
        return dict(status=status, document_id=document, trace_mode='disabled')

    async def retain(self, turn, *, recheck):
        self.calls += 1
        self.started.set()
        if self.pause:
            await self.release.wait()
        return self.receipt(turn, self.result) if recheck() else dict(status='review')

    async def reconcile(self, turn, *, recheck):
        self.reads += 1
        return self.receipt(turn, 'duplicate') if self.result == 'retained' else dict(status='absent')


class DshStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='dsh-storage-')))
        self.scope = Scope('dsh', 'synthetic-host')
        self.ledger = Ledger(self.home, self.scope, create=True)
        self.allowed = True
        self.authorized = True
        self.sources = SimpleNamespace(scope=self.scope, bank='selected', engine=None, request=None)
        self.storage = self.make_storage()
        self.admission = dict(session_id='session52', message_id='message52', request_id='request52',
                              owner=True, primary_session=True, scope_identity='scope52')
        self.turn = HostTurn('dsh', 'dsh', self.scope.project,
                            json.dumps(['session52', 'message52'], separators=(',', ':')),
                            'user', 'synthetic original52', version='v1')
        self.prepare = dict(source=asdict(self.turn), admission=self.admission,
                            message_digest=hashlib.sha256(b'synthetic-sdk-message52').hexdigest())

    def make_storage(self):
        storage = DshHostStorage(self.ledger, self.sources, bank_id='selected',
                                scope_identity='scope52', is_authorized=lambda admission: self.authorized)
        storage.writer = Writer(self.ledger)
        return storage

    async def dispatch(self, op, payload=None, storage=None, recheck=None):
        return await (storage or self.storage).dispatch(op, payload or {},
                                                       recheck=recheck or (lambda: self.allowed))

    async def observation(self):
        self.assertIn((await self.dispatch('prepare', self.prepare))['status'], ('prepared', 'duplicate'))
        item, = (await self.dispatch('pending'))['items']
        return dict(item, state='consumed', text=self.turn.text, durable=True, session_id='session52',
                    publicRead=True, observed_sequence=4, eventCount=5, inheritedEventCount=0)

    async def test_M020_consumed_observation_composes_real_indices_and_writer(self):
        payload = await self.observation()
        self.assertNotIn('text', (await self.dispatch('pending'))['items'][0])
        receipt = await self.dispatch('observe', payload)
        self.assertTrue(receipt['stored'])
        self.assertEqual(receipt['turn_id'], self.turn.turn_id)
        self.assertEqual(receipt['source_version'], 'v1')
        self.assertEqual(self.storage.writer.calls, 1)
        self.assertEqual(self.ledger.revision, 0)
        self.assertEqual((await self.dispatch('status'))['counts']['stored'], 1)
        second = await self.dispatch('observe', payload)
        self.assertTrue(second['stored'])
        self.assertEqual(second['status'], 'duplicate')
        self.assertEqual(self.storage.writer.calls, 1)
        self.assertEqual(self.storage.writer.reads, 1)

    async def test_M020_prepare_only_and_store_never_prove_sdk_consumption(self):
        receipt = await self.dispatch('prepare', self.prepare)
        self.assertEqual(receipt['status'], 'prepared')
        direct = {key: self.prepare[key] for key in ('source', 'admission')}
        self.assertFalse((await self.dispatch('store', direct))['stored'])
        self.assertEqual(self.storage.writer.calls, 0)
        self.assertEqual((await self.dispatch('status'))['counts']['pending'], 0)

    async def test_M020_foreign_scope_and_unverified_originals_are_rejected(self):
        variants = []
        for name, value in [('source_client', 'codex'), ('session_client', 'codex'),
                            ('project', 'another'), ('role', 'assistant'), ('origin', 'model'),
                            ('quoted', True), ('chunked', True), ('turn_id', 'another'),
                            ('sources', 'not-an-array'), ('record', 1), ('text', '')]:
            payload = deepcopy(self.prepare)
            payload['source'][name] = value
            variants.append(payload)
        for name, value in [('scope_identity', 'another'), ('owner', False), ('primary_session', False)]:
            payload = deepcopy(self.prepare)
            payload['admission'][name] = value
            variants.append(payload)
        for payload in variants:
            self.assertEqual((await self.dispatch('prepare', payload))['status'], 'blocked', payload)
        self.assertEqual((await self.dispatch('pending'))['items'], [])

    async def test_M020_observation_metadata_must_match_saved_descriptor(self):
        observation = await self.observation()
        for name, value in [('message_digest', '0' * 64), ('source_version', 'v2'),
                            ('turn_id', 'another'), ('sequence', 700), ('sequence', True)]:
            payload = dict(observation, **{name: value})
            self.assertFalse((await self.dispatch('observe', payload))['stored'])
        payload = deepcopy(observation)
        payload['admission']['request_id'] = 'another'
        self.assertFalse((await self.dispatch('observe', payload))['stored'])
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_only_public_durable_consumed_own_log_observations_release(self):
        observation = await self.observation()
        for name, value in [('state', 'queued'), ('state', 'changed'), ('state', 'removed'),
                            ('state', 'review'), ('durable', 1), ('publicRead', False),
                            ('session_id', 'other'), ('observed_sequence', -1),
                            ('observed_sequence', True), ('eventCount', 4),
                            ('inheritedEventCount', 5), ('text', 'edited source')]:
            self.assertFalse((await self.dispatch('observe', dict(observation, **{name: value})))['stored'])
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_fresh_admission_and_global_authorization_are_both_required(self):
        observation = await self.observation()
        self.authorized = False
        self.assertFalse((await self.dispatch('observe', observation))['stored'])
        self.assertEqual((await self.dispatch('prepare', self.prepare))['status'], 'blocked')
        self.authorized = True
        for verdict in (False, None, 1, 'yes'):
            result = await self.dispatch('observe', observation, recheck=lambda: verdict)
            self.assertFalse(result['stored'])
        async def asynchronous():
            return True
        self.assertFalse((await self.dispatch('observe', observation, recheck=asynchronous))['stored'])
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_reopen_discovers_metadata_but_restores_no_grant(self):
        await self.observation()
        reopened = self.make_storage()
        self.authorized = False
        items = (await self.dispatch('pending', storage=reopened))['items']
        self.assertEqual(len(items), 1)
        self.assertNotIn('text', items[0])
        payload = dict(items[0], state='consumed', text=self.turn.text, durable=True, session_id='session52',
                       publicRead=True, observed_sequence=4, eventCount=5, inheritedEventCount=0)
        self.assertFalse((await self.dispatch('observe', payload, storage=reopened))['stored'])
        self.assertEqual(reopened.writer.calls, 0)

    async def test_M020_unknown_engine_result_is_read_back_without_retry(self):
        observation = await self.observation()
        self.storage.writer.result = 'review'
        self.assertFalse((await self.dispatch('observe', observation))['stored'])
        self.assertEqual((await self.dispatch('status'))['counts']['review'], 1)
        reopened = self.make_storage()
        reopened.writer.result = 'absent'
        receipt = await self.dispatch('observe', observation, storage=reopened)
        self.assertFalse(receipt['stored'])
        self.assertEqual(receipt['status'], 'review')
        self.assertEqual(reopened.writer.calls, 0)
        self.assertEqual(reopened.writer.reads, 1)

    async def test_M020_explicit_exclusion_blocks_preparations_and_future_delivery(self):
        observation = await self.observation()
        payload = {key: self.prepare[key] for key in ('source', 'admission')}
        receipt = await self.dispatch('excluded', payload)
        self.assertTrue(receipt['excluded'])
        self.assertEqual((await self.dispatch('pending'))['items'], [])
        self.assertFalse((await self.dispatch('observe', observation))['stored'])
        self.assertEqual(self.storage.writer.calls, 0)
        self.assertEqual((await self.dispatch('prepare', self.prepare))['status'], 'excluded')

    async def test_M020_exclusion_accepts_quoted_or_chunked_user_sources_without_learning(self):
        for flag in ('quoted', 'chunked', 'subagent'):
            payload = deepcopy(self.prepare)
            payload['source'][flag] = True
            payload.pop('message_digest')
            receipt = await self.dispatch('excluded', payload)
            self.assertTrue(receipt['excluded'])
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_recording_permission_withdrawal_still_allows_owner_exclusion(self):
        observation = await self.observation()
        self.authorized = False
        payload = {key: self.prepare[key] for key in ('source', 'admission')}
        self.assertTrue((await self.dispatch('excluded', payload))['excluded'])
        self.authorized = True
        self.assertEqual((await self.dispatch('pending'))['items'], [])
        self.assertFalse((await self.dispatch('observe', observation))['stored'])

    async def test_M020_permission_failure_is_latched_within_operation(self):
        observation = await self.observation()
        calls = 0
        def intermittent():
            nonlocal calls
            calls += 1
            return calls != 3
        self.assertFalse((await self.dispatch('observe', observation, recheck=intermittent))['stored'])
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_shutdown_revokes_waiting_and_running_calls(self):
        observation = await self.observation()
        self.storage.writer.pause = True
        running = asyncio.create_task(self.dispatch('observe', observation))
        await self.storage.writer.started.wait()
        waiting = asyncio.create_task(self.dispatch('observe', observation))
        self.assertEqual((await self.dispatch('shutdown'))['status'], 'shutdown')
        self.storage.writer.release.set()
        self.assertFalse((await running)['stored'])
        self.assertFalse((await waiting)['stored'])
        self.assertEqual(self.storage.writer.calls, 1)

    async def test_M020_cancellation_propagates_and_keeps_review(self):
        observation = await self.observation()
        self.storage.writer.pause = True
        running = asyncio.create_task(self.dispatch('observe', observation))
        await self.storage.writer.started.wait()
        running.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await running
        self.assertEqual((await self.dispatch('status'))['counts']['review'], 1)

    async def test_M020_payload_is_copied_before_waiting_for_serial_storage(self):
        observation = await self.observation()
        await self.storage._serial.acquire()
        running = asyncio.create_task(self.dispatch('observe', observation))
        await asyncio.sleep(0)
        observation['text'] = 'later external mutation'
        self.storage._serial.release()
        self.assertTrue((await running)['stored'])

    async def test_M020_schema_errors_do_not_expose_input_or_exception_text(self):
        marker = 'private-input52'
        for op, payload in [('prepare', dict(self.prepare, extra=marker)),
                            ('observe', {'text': marker}), ('pending', {'extra': marker}),
                            ('shutdown', {'extra': marker})]:
            receipt = await self.dispatch(op, payload)
            self.assertEqual(receipt['status'], 'blocked')
            self.assertNotIn(marker, json.dumps(receipt))

    def test_M020_constructor_rejects_foreign_scope_bank_and_missing_live_lookup(self):
        foreign = Ledger(self.home, Scope('codex', 'other'), create=True)
        for ledger, bank, authorize in [(foreign, 'selected', lambda value: True),
                                        (self.ledger, 'other', lambda value: True),
                                        (self.ledger, 'selected', None)]:
            with self.assertRaises(ValueError):
                DshHostStorage(ledger, self.sources, bank_id=bank, scope_identity='scope52',
                               is_authorized=authorize)

    async def qualify(self, review, *, payload=None):
        storage = DshHostStorage(self.ledger, self.sources, bank_id='selected',
            scope_identity='scope52', is_authorized=lambda admission: self.authorized,
            review_correction=review)
        return await self.dispatch('qualify', payload or await self.observation(), storage=storage)

    async def test_M020_qualify_commits_reviewed_fact_without_engine_or_outbox(self):
        claim = Claim('driver', 'version')
        seen = []
        def review(turn, admission):
            seen.append((turn, admission))
            return UserRevision(claim, '7', 'fact', 0)
        receipt = await self.qualify(review)
        self.assertEqual(receipt['status'], 'qualified')
        self.assertTrue(receipt['qualified'])
        self.assertFalse(receipt['stored'])
        self.assertEqual(self.ledger.resolve(claim)['value'], '7')
        self.assertEqual(seen, [(self.turn, self.admission)])
        self.assertEqual(self.storage.writer.calls, 0)
        self.assertEqual(self.storage.outbox.status(), dict(pending=0, review=0, stored=0, excluded=0))

    async def test_M020_qualification_replay_after_reopen_uses_same_event_and_content(self):
        claim = Claim('driver', 'version')
        self.ledger.record(claim, event_id='old', source='old', kind='world', value='6')
        payload = await self.observation()
        first = await self.qualify(lambda *_: UserRevision(claim, '7', 'correct', 1), payload=payload)
        self.assertEqual(first['revision'], 2)
        second = await self.qualify(lambda *_: UserRevision(claim, '7', 'correct', 2), payload=payload)
        self.assertEqual(second['revision'], 2)
        self.assertEqual(second['event_id'], first['event_id'])
        self.assertEqual(self.ledger.revision, 2)
        for proposal in [UserRevision(claim, '8', 'correct', 2),
                         UserRevision(Claim('panel', 'version'), '7', 'correct', 2)]:
            self.assertFalse((await self.qualify(lambda *_: proposal, payload=payload)).get('qualified', False))
        self.assertEqual(self.ledger.resolve(claim)['value'], '7')
        with self.ledger.connect() as db:
            rows = db.execute('SELECT payload FROM events WHERE id=?', (first['event_id'],)).fetchall()
        with PrivacyStore(self.storage.policy, 'dsh') as policy:
            expected = policy.turn_ref(turn_key(self.scope.project, self.turn.turn_id))
        self.assertEqual(json.loads(rows[0][0])['turn_ref'], expected)

    async def test_M020_user_correction_disables_old_value_and_enqueues_pages_without_verifying_them(self):
        from memory_guard.pages import Pages
        claim = Claim('driver', 'version')
        pages = Pages(self.ledger)
        pages.register('release', [claim])
        self.ledger.record(claim, event_id='old', source='old', kind='world', value='6')
        receipt = await self.qualify(lambda *_: UserRevision(claim, '7', 'correct', 1))
        progress = pages.progress(receipt['event_id'])
        self.assertTrue(progress['saved'])
        self.assertTrue(progress['old_disabled'])
        self.assertFalse(progress['pages_verified'])
        self.assertEqual(self.ledger.resolve(claim)['value'], '7')
        self.assertEqual([(row['page'], row['rev'], row['state']) for row in progress['jobs']],
                         [('release', 2, 'pending')])

    async def test_M020_no_change_and_unconfigured_are_explicit_local_noops(self):
        payload = await self.observation()
        none = await self.qualify(lambda *_: None, payload=payload)
        self.assertEqual((none['status'], none['qualified'], none['changed']), ('no_change', True, False))
        absent = await self.dispatch('qualify', payload)
        self.assertEqual((absent['status'], absent['qualified'], absent['changed']),
                         ('not_configured', True, False))
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_qualify_reuses_consumed_and_current_permission_checks(self):
        seen = []
        def review(*args):
            seen.append(args)
            return UserRevision(Claim('driver', 'version'), '7', 'fact', 0)
        payload = await self.observation()
        for name, value in [('state', 'queued'), ('state', 'changed'), ('state', 'removed'),
                            ('durable', False), ('publicRead', False), ('sequence', 8),
                            ('text', 'replacement'), ('message_digest', '0' * 64)]:
            result = await self.qualify(review, payload=dict(payload, **{name:value}))
            self.assertFalse(result.get('qualified', False))
        self.authorized = False
        self.assertFalse((await self.qualify(review, payload=payload)).get('qualified', False))
        self.assertEqual(seen, [])
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_review_is_synchronous_and_checks_revocation_before_commit(self):
        claim = Claim('driver', 'version')
        async def asynchronous(*_):
            return UserRevision(claim, '7', 'fact', 0)
        self.assertFalse((await self.qualify(asynchronous)).get('qualified', False))
        self.assertFalse((await self.qualify(lambda *_: {'claim': asdict(claim), 'value': '7'})).get('qualified', False))
        def revoked(*_):
            self.authorized = False
            return UserRevision(claim, '7', 'fact', 0)
        self.assertFalse((await self.qualify(revoked)).get('qualified', False))
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_privacy_exclusion_after_review_prevents_local_revision(self):
        def excluded(*_):
            with PrivacyStore(self.storage.policy, 'dsh') as policy:
                policy.block(turn_key(self.scope.project, self.turn.turn_id))
            return UserRevision(Claim('driver', 'version'), '7', 'fact', 0)
        self.assertFalse((await self.qualify(excluded)).get('qualified', False))
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_policy_replacement_during_review_does_not_supply_new_permission(self):
        def replacement(*_):
            self.storage.policy.rename(self.storage.policy.with_name('previous-privacy.sqlite3'))
            with PrivacyStore(self.storage.policy, 'dsh'):
                pass
            return UserRevision(Claim('driver', 'version'), '7', 'fact', 0)
        result = await self.qualify(replacement)
        self.assertFalse(result.get('qualified', False))
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_special_evidence_and_stale_expected_revision_remain_rejected(self):
        from memory_guard.ledger import REQUIRED
        for attribute in REQUIRED:
            result = await self.qualify(lambda *_: UserRevision(Claim('driver', attribute), '7', 'fact', 0))
            self.assertFalse(result.get('qualified', False))
        result = await self.qualify(lambda *_: UserRevision(Claim('driver', 'version'), '7', 'fact', 9))
        self.assertFalse(result.get('qualified', False))
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_later_exclusion_hides_qualified_local_fact(self):
        claim = Claim('driver', 'version')
        self.assertTrue((await self.qualify(lambda *_: UserRevision(claim, '7', 'fact', 0)))['qualified'])
        self.assertEqual(self.ledger.resolve(claim)['status'], 'verified')
        with PrivacyStore(self.storage.policy, 'dsh') as policy:
            policy.block(turn_key(self.scope.project, self.turn.turn_id))
        self.assertEqual(self.ledger.resolve(claim)['status'], 'unverified')

    async def test_M020_user_revision_requires_explicit_supported_action_and_expected(self):
        claim = Claim('driver', 'version')
        for changes in [dict(action='withdraw'), dict(expected=True), dict(expected=-1),
                        dict(claim={'subject': 'driver', 'attribute': 'version'}), dict(value=''),
                        dict(effective='2027-01-01'), dict(reason=True)]:
            fields = dict(claim=claim, value='7', action='fact', expected=0)
            with self.assertRaises(ValueError):
                UserRevision(**dict(fields, **changes))

    async def test_M020_local_qualification_does_not_wait_for_pending_remote_storage(self):
        payload = await self.observation()
        self.storage._review_correction = lambda *_: UserRevision(Claim('driver', 'version'), '7', 'fact', 0)
        self.storage.writer.pause = True
        running = asyncio.create_task(self.dispatch('observe', payload))
        await self.storage.writer.started.wait()
        try:
            next_input = deepcopy(self.prepare)
            next_input['source']['text'] = 'new user correction53'
            next_input['source']['turn_id'] = json.dumps(['session52', 'next-message53'], separators=(',', ':'))
            next_input['admission']['message_id'] = 'next-message53'
            next_input['admission']['request_id'] = 'next-request53'
            next_input['message_digest'] = hashlib.sha256(b'next actual SDK message53').hexdigest()
            prepared = await asyncio.wait_for(self.dispatch('prepare', next_input), 1)
            self.assertEqual(prepared['status'], 'prepared')
            items = (await asyncio.wait_for(self.dispatch('pending'), 1))['items']
            item, = [item for item in items if item['turn_id'] == next_input['source']['turn_id']]
            observation = dict(item, state='consumed', text=next_input['source']['text'], durable=True,
                session_id='session52', publicRead=True, observed_sequence=7, eventCount=8, inheritedEventCount=0)
            qualified = await asyncio.wait_for(self.dispatch('qualify', observation), 1)
            self.assertTrue(qualified['qualified'])
            self.assertFalse(running.done())
            self.assertEqual(self.ledger.resolve(Claim('driver', 'version'))['value'], '7')
        finally:
            self.storage.writer.release.set()
            self.assertTrue((await running)['stored'])

    async def test_M020_exclusion_during_remote_storage_never_reports_saved(self):
        payload = await self.observation()
        self.storage.writer.pause = True
        running = asyncio.create_task(self.dispatch('observe', payload))
        await self.storage.writer.started.wait()
        try:
            control = {name:self.prepare[name] for name in ('source', 'admission')}
            control = deepcopy(control)
            control['source']['record'] = False
            excluded = await asyncio.wait_for(self.dispatch('excluded', control), 1)
            self.assertTrue(excluded['excluded'])
            self.assertFalse(running.done())
            self.assertEqual((await self.dispatch('pending'))['items'], [])
        finally:
            self.storage.writer.release.set()
        result = await running
        self.assertFalse(result['stored'])
        self.assertIn(result['status'], ('review', 'excluded'))
        self.assertEqual(self.storage.outbox.status()['stored'], 0)


if __name__ == '__main__':
    unittest.main()
