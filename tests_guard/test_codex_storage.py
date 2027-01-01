"""Synthetic native supervisor and real encrypted local stores, no engine call."""
import asyncio
from copy import deepcopy
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.codex_storage import CodexHostStorage
from memory_guard.dsh_storage import UserRevision
from memory_guard.guarded_retain import GuardedRetain
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import turn_key


class Writer(GuardedRetain):
    def __init__(self, storage):
        self.scope, self.bank, self.path = storage.scope, storage.bank, storage.policy
        self.calls = self.reconciles = 0
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.hold = False
        self.result = 'retained'
    async def retain(self, turn, *, recheck):
        self.calls += 1
        self.entered.set()
        if self.hold:
            await self.release.wait()
        if not recheck():
            return dict(status='review')
        with PrivacyStore(self.path, 'codex', readonly=True) as policy:
            document = 'turn-' + policy.turn_ref(turn_key(turn.project, turn.turn_id))
        return dict(status=self.result, document_id=document, trace_mode='metadata')
    async def reconcile(self, turn, *, recheck):
        self.reconciles += 1
        return dict(await self.retain(turn, recheck=recheck), status='duplicate')


class CodexStorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory(prefix='codex-native-storage-')))
        self.cwd = self.home / 'checkout'
        self.cwd.mkdir()
        self.scope = Scope('codex', 'synthetic-native')
        self.ledger = Ledger(self.home / 'guard', self.scope, create=True)
        self.sources = SimpleNamespace(scope=self.scope, bank='chosen', engine=None, request=None)
        self.allowed = self.authorized = True
        self.review = lambda turn, admission: None
        self.storage = self.make_storage()
        self.storage.writer = Writer(self.storage)
        self.text = '之前driver版本记错了，正确是7。'
        self.admission = dict(client='codex', project=self.scope.project, bank='chosen', scope_identity='fixed-scope',
            submission_id=str(uuid4()), session_id=str(uuid4()), native_turn_id=str(uuid4()),
            prompt_digest=sha256(self.text.encode('utf8')).hexdigest())
        self.approval = dict(policy=dict(record=True, withdrawn=False, subagent=False, temporary=False,
            project_only=False, quoted=False, chunked=False, sensitive=[]),
            provenance=dict(version='submission-v1', context='', sources=[]), topic=None)
        self.observation = dict(state='consumed', session_id=self.admission['session_id'],
            turn_id=self.admission['native_turn_id'], cwd=str(self.cwd), message_id=str(uuid4()),
            retained_message_id='msg_' + str(uuid4()), source_version='retained_' + str(uuid4()),
            text=self.text, prompt_digest=self.admission['prompt_digest'], ordinal=4, start_ordinal=1,
            context_ordinal=2, retained_ordinal=3, complete_ordinal=5, event_count=6)

    def make_storage(self):
        return CodexHostStorage(self.ledger, self.sources, bank_id='chosen', scope_identity='fixed-scope',
            cwd=self.cwd, is_authorized=lambda admission: self.authorized,
            review_correction=lambda turn, admission: self.review(turn, admission))

    async def call(self, operation, payload=None, storage=None):
        if payload is None:
            payload = dict(self.admission)
            if operation == 'prepare':
                payload.update(text=self.text, approval=deepcopy(self.approval))
            elif operation in ('qualify', 'observe'):
                payload['observation'] = deepcopy(self.observation)
            else:
                payload = {}
        return await (storage or self.storage).dispatch(operation, payload, recheck=lambda: self.allowed)

    async def test_M017_M020_prepare_has_native_turn_identity_and_no_native_message_claim(self):
        result = await self.call('prepare')
        self.assertEqual(result['status'], 'prepared')
        self.assertNotIn('message_id', result)
        self.assertEqual(self.storage.writer.calls, 0)
        self.assertEqual(self.ledger.revision, 0)
        items = (await self.call('pending'))['items']
        self.assertEqual(items, [self.admission])
        self.assertNotIn('text', items[0])
        for path in (self.storage.path, self.storage.outbox.path):
            self.assertNotIn(self.text.encode('utf8'), path.read_bytes())

    async def test_M017_consumed_correction_precedes_any_remote_delivery(self):
        self.ledger.record(Claim('driver', 'version'), event_id='old', source='old-source', kind='world', value='6')
        self.review = lambda turn, admission: UserRevision(Claim('driver', 'version'), '7', 'correct', 1)
        await self.call('prepare')
        result = await self.call('qualify')
        self.assertTrue(result['qualified'])
        self.assertEqual(self.ledger.resolve(Claim('driver', 'version'))['value'], '7')
        self.assertEqual(self.storage.writer.calls, 0)
        self.assertEqual((await self.call('qualify'))['event_id'], result['event_id'])
        self.assertEqual(self.ledger.revision, 2)
        stored = await self.call('observe')
        self.assertTrue(stored['stored'])
        self.assertEqual(self.storage.writer.calls, 1)

    async def test_M020_wrong_fold_or_identity_never_qualifies_or_delivers(self):
        await self.call('prepare')
        changes = [dict(state='review'), dict(message_id='not-native'), dict(session_id=str(uuid4())),
            dict(turn_id=str(uuid4())), dict(text='changed'), dict(prompt_digest='0' * 64),
            dict(retained_message_id='invalid'), dict(source_version='wrong'), dict(ordinal=True),
            dict(complete_ordinal=3), dict(cwd=str(self.home))]
        original = deepcopy(self.observation)
        for change in changes:
            with self.subTest(change=change):
                self.observation = dict(original, **change)
                for operation in ('qualify', 'observe'):
                    self.assertEqual((await self.call(operation))['status'], 'blocked')
        self.observation = original
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_duplicate_submission_is_idempotent_native_turn_conflict_is_rejected(self):
        self.assertEqual((await self.call('prepare'))['status'], 'prepared')
        self.assertEqual((await self.call('prepare'))['status'], 'duplicate')
        other = dict(self.admission, submission_id=str(uuid4()), text=self.text, approval=self.approval)
        self.assertEqual((await self.call('prepare', other))['status'], 'conflict')
        self.assertEqual(len((await self.call('pending'))['items']), 1)

    async def test_M020_consumed_native_message_cannot_change_after_first_binding(self):
        await self.call('prepare')
        self.assertTrue((await self.call('qualify'))['qualified'])
        self.observation['message_id'] = str(uuid4())
        self.assertEqual((await self.call('observe'))['status'], 'blocked')
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_corrupt_native_binding_is_rejected_before_delivery(self):
        await self.call('prepare')
        self.assertTrue((await self.call('qualify'))['qualified'])
        self.assertNotIn(self.observation['message_id'].encode('ascii'), self.storage.path.read_bytes())
        with closing(sqlite3.connect(self.storage.path)) as db, db:
            db.execute('UPDATE preparations SET native_binding=?', (b'corrupted native binding',))
        self.assertEqual((await self.call('observe'))['status'], 'blocked')
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_reopened_registry_requires_fresh_current_authorization(self):
        await self.call('prepare')
        reopened = self.make_storage()
        self.authorized = False
        pending = await self.call('pending', storage=reopened)
        self.assertEqual(pending['items'], [])
        self.assertEqual(pending['status'], 'blocked')
        self.assertEqual((await self.call('qualify', storage=reopened))['status'], 'blocked')
        self.authorized = True
        self.assertTrue((await self.call('qualify', storage=reopened))['qualified'])

    async def test_M017_unavailable_original_cannot_disappear_from_startup_discovery(self):
        await self.call('prepare')
        with closing(sqlite3.connect(self.storage.outbox.path)) as db, db:
            db.execute('DELETE FROM originals')
        pending = await self.call('pending')
        self.assertEqual(pending['status'], 'blocked')
        self.assertEqual(pending['reason'], 'unresolved_preparation')
        self.assertEqual(pending['items'], [])

    async def test_M020_explicitly_excluded_pending_source_does_not_block_startup(self):
        await self.call('prepare')
        self.approval['policy']['record'] = False
        await self.call('excluded',dict(self.admission,text=self.text,approval=self.approval))
        self.authorized = False
        pending = await self.call('pending')
        self.assertEqual(pending, {'status':'ok','items':[]})

    async def test_M020_no_record_never_releases_plaintext_or_original(self):
        self.approval['policy']['record'] = False
        self.assertEqual((await self.call('prepare'))['status'], 'excluded')
        self.assertEqual((await self.call('pending'))['items'], [])
        self.assertEqual((await self.call('observe'))['status'], 'blocked')
        self.assertEqual(self.storage.writer.calls, 0)
        self.assertNotIn(self.text.encode('utf8'), self.storage.outbox.path.read_bytes())

    async def test_M020_sensitive_literal_is_removed_while_reviewed_safe_original_survives(self):
        secret = 'synthetic-sensitive-marker-56'
        self.text += ' ' + secret
        self.admission['prompt_digest'] = sha256(self.text.encode('utf8')).hexdigest()
        self.observation.update(text=self.text, prompt_digest=self.admission['prompt_digest'])
        self.approval['policy']['sensitive'] = [secret]
        self.assertEqual((await self.call('prepare'))['status'], 'prepared')
        self.assertTrue((await self.call('qualify'))['qualified'])
        turn = self.storage.outbox.lookup('codex', self.scope.project, json.dumps(
            [self.admission['session_id'], self.admission['native_turn_id']], separators=(',', ':')),
            recheck=lambda: True)
        self.assertNotIn(secret, turn.text)
        self.assertIn('正确是7', turn.text)
        self.assertEqual(turn.sensitive, ())
        self.assertTrue((await self.call('observe'))['stored'])
        for path in (self.storage.path, self.storage.outbox.path):
            self.assertNotIn(secret.encode('utf8'), path.read_bytes())

    async def test_M020_later_restrictive_review_persists_even_after_allowed_preparation(self):
        self.assertEqual((await self.call('prepare'))['status'], 'prepared')
        self.approval['policy']['record'] = False
        self.assertEqual((await self.call('prepare'))['status'], 'excluded')
        self.assertEqual((await self.call('pending'))['items'], [])
        self.approval['policy']['record'] = True
        self.assertEqual((await self.call('prepare'))['status'], 'excluded')
        self.assertEqual((await self.call('observe'))['status'], 'blocked')
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M020_exclusion_can_tighten_policy_after_recording_grant_revoked(self):
        await self.call('prepare')
        self.authorized = False
        self.approval['policy']['record'] = False
        payload = dict(self.admission, text=self.text, approval=self.approval)
        result = await self.call('excluded', payload)
        self.assertTrue(result['excluded'])
        self.assertTrue(self.storage.check_delivery('excluded', payload, result, recheck=lambda: True))
        self.authorized = True
        self.assertEqual((await self.call('pending'))['items'], [])
        self.assertEqual((await self.call('observe'))['status'], 'blocked')

    async def test_M020_exclusion_needs_current_primary_and_cannot_admit_allowed_original(self):
        payload = dict(self.admission, text=self.text, approval=self.approval)
        self.assertEqual((await self.call('excluded', payload))['status'], 'blocked')
        payload['approval']['policy']['record'] = False
        self.allowed = False
        self.assertEqual((await self.call('excluded', payload))['status'], 'blocked')

    async def test_M020_final_delivery_rechecks_current_permission_and_file_identity(self):
        payload = dict(self.admission, text=self.text, approval=self.approval)
        result = await self.call('prepare', payload)
        self.assertTrue(self.storage.check_delivery('prepare', payload, result, recheck=lambda: self.allowed))
        self.authorized = False
        self.assertFalse(self.storage.check_delivery('prepare', payload, result, recheck=lambda: self.allowed))
        self.authorized = True
        original = self.storage.path.read_bytes()
        self.storage.path.unlink()
        self.storage.path.write_bytes(original)
        self.assertFalse(self.storage.check_delivery('prepare', payload, result, recheck=lambda: self.allowed))

    async def test_M020_exclusion_after_response_preparation_blocks_late_descriptor_delivery(self):
        payload = dict(self.admission, text=self.text, approval=self.approval)
        prepared = await self.call('prepare', payload)
        pending = await self.call('pending')
        self.assertEqual(len(pending['items']), 1)
        with PrivacyStore(self.storage.policy, 'codex') as policy:
            policy.guard(turn_key(self.scope.project, json.dumps([self.admission['session_id'],
                self.admission['native_turn_id']], separators=(',', ':'))), self.text, record=False)
        self.assertFalse(self.storage.check_delivery('pending', {}, pending, recheck=lambda: True))
        self.assertFalse(self.storage.check_delivery('prepare', payload, prepared, recheck=lambda: True))
        self.assertEqual((await self.call('pending'))['items'], [])

    async def test_M017_review_callback_excluding_source_cannot_commit_a_revision(self):
        await self.call('prepare')
        def review(turn, admission):
            with PrivacyStore(self.storage.policy, 'codex') as policy:
                policy.guard(turn_key(turn.project, turn.turn_id), turn.text, record=False)
            return UserRevision(Claim('driver', 'version'), '7', 'fact', 0)
        self.review = review
        self.assertEqual((await self.call('qualify'))['status'], 'blocked')
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_sync_authorization_callback_closing_storage_cannot_prepare(self):
        def authorize(admission):
            self.storage.close()
            return True
        self.storage._authorize = authorize
        self.assertEqual((await self.call('prepare'))['status'], 'blocked')
        self.assertEqual(self.storage.outbox.status()['pending'], 0)

    async def test_M020_outer_recheck_closing_storage_cannot_persist_exclusion(self):
        payload = dict(self.admission, text=self.text, approval=deepcopy(self.approval))
        payload['approval']['policy']['record'] = False
        def recheck():
            self.storage.close()
            return True
        result = await self.storage.dispatch('excluded', payload, recheck=recheck)
        self.assertEqual(result['status'], 'blocked')
        with PrivacyStore(self.storage.policy, 'codex', readonly=True) as policy:
            self.assertTrue(policy.allowed(turn_key(self.scope.project, json.dumps([self.admission['session_id'],
                self.admission['native_turn_id']], separators=(',', ':')))))

    async def test_M017_remote_delivery_wait_does_not_block_local_qualification(self):
        await self.call('prepare')
        self.storage.writer.hold = True
        delivering = asyncio.create_task(self.call('observe'))
        await self.storage.writer.entered.wait()
        self.assertTrue((await self.call('qualify'))['qualified'])
        self.storage.writer.release.set()
        self.assertTrue((await delivering)['stored'])

    async def test_M020_current_permission_loss_rejects_late_delivery(self):
        await self.call('prepare')
        self.storage.writer.hold = True
        delivering = asyncio.create_task(self.call('observe'))
        await self.storage.writer.entered.wait()
        self.authorized = False
        self.storage.writer.release.set()
        self.assertFalse((await delivering)['stored'])
        self.assertEqual(self.storage.outbox.status()['review'], 1)

    async def test_M020_wrong_client_scope_and_unprepared_observation_rejected(self):
        self.assertEqual((await self.call('observe'))['status'], 'blocked')
        for field, value in [('client', 'dsh'), ('bank', 'other'), ('project', 'other'), ('scope_identity', 'other')]:
            payload = dict(self.admission, text=self.text, approval=self.approval)
            payload[field] = value
            self.assertEqual((await self.call('prepare', payload))['status'], 'blocked')
        self.assertEqual(self.storage.writer.calls, 0)

    async def test_M017_special_attributes_still_require_their_evidence_types(self):
        await self.call('prepare')
        self.review = lambda turn, admission: UserRevision(Claim('driver', 'deployment'), 'yes', 'fact', 0)
        self.assertEqual((await self.call('qualify'))['status'], 'blocked')
        self.assertEqual(self.ledger.revision, 0)

    async def test_M020_async_review_and_closed_storage_fail_without_writes(self):
        await self.call('prepare')
        async def review(turn, admission):
            return UserRevision(Claim('driver', 'version'), '7', 'fact', 0)
        self.review = review
        self.assertEqual((await self.call('qualify'))['status'], 'blocked')
        self.storage.close()
        self.assertEqual((await self.call('pending'))['status'], 'blocked')
        self.assertEqual(self.ledger.revision, 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
