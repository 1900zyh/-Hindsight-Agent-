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

from memory_guard import Ledger, Scope
from memory_guard.dsh_storage import DshHostStorage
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


if __name__ == '__main__':
    unittest.main()
