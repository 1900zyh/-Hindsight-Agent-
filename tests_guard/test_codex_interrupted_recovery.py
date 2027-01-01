"""Strict consumed-original interruption branches using synthetic log shapes."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
import unittest
from memory_guard.codex_recovery import fold_codex_original
from tests_guard.codex_rollout_fixture import synthetic_codex_rollout
from tests_guard.test_codex_storage import CodexStorageTests
from memory_guard import Claim
from memory_guard.dsh_storage import UserRevision

def synthetic_interrupted_rollout():
    fixture=synthetic_codex_rollout(str(Path(__file__).resolve().parents[1]/'synthetic-checkout'))
    rows=deepcopy(fixture['transcripts'][0]['rows'][:9]);meta=rows[0]['payload'];turn=rows[8]['payload']['turn_id']
    text=rows[8]['payload']['item']['content'][0]['text']
    rows.append(dict(ordinal=9,type='response_item',payload=dict(type='message',id='msg_'+str(uuid4()),role='user',
        content=[dict(type='input_text',text='Synthetic interruption notice.')],internal_chat_message_metadata_passthrough=dict(
            turn_id=turn,content_item_kinds=['generic.turn_aborted'],content_item_metadata=[dict(provenance=dict(type='harness',hook=False))])),
        metadata=dict(client_authored=False)))
    rows.append(dict(ordinal=10,type='event_msg',payload=dict(type='turn_aborted',turn_id=turn,root_turn_id=turn,reason='interrupted')))
    options=dict(session_id=meta['session_id'],cwd=meta['cwd'],turn_id=turn,prompt_digest=sha256(text.encode()).hexdigest(),owner_primary=True)
    return rows,options

class InterruptedFoldTests(unittest.TestCase):
    def test_complete_consumed_user_before_native_interruption_keeps_explicit_terminal_kind(self):
        rows,options=synthetic_interrupted_rollout();original=deepcopy(rows)
        result=fold_codex_original(rows,**options)
        self.assertEqual(rows,original);self.assertEqual(result['state'],'consumed')
        self.assertEqual((result['terminal_kind'],result['terminal_reason'],result['abort_notice_ordinal'],result['complete_ordinal']),('turn_aborted','interrupted',9,10))
        self.assertEqual(result['ordinal'],8);self.assertEqual(result['text'],rows[8]['payload']['item']['content'][0]['text'])
    def test_missing_forged_foreign_duplicate_and_wrong_order_interruption_stays_review(self):
        rows,options=synthetic_interrupted_rollout()
        changes=[
            lambda r:r[10]['payload'].update(reason='timeout'),
            lambda r:r[10]['payload'].update(turn_id=str(uuid4())),
            lambda r:r[10]['payload'].update(root_turn_id=str(uuid4())),
            lambda r:r[9]['payload']['internal_chat_message_metadata_passthrough'].update(turn_id=str(uuid4())),
            lambda r:r[9]['payload']['internal_chat_message_metadata_passthrough'].update(content_item_metadata=[dict(provenance=dict(type='user'))]),
            lambda r:r[9]['payload']['internal_chat_message_metadata_passthrough'].update(content_item_metadata=[dict(provenance=dict(type='harness',hook=True))]),
            lambda r:r[9]['metadata'].update(client_authored=True),
            lambda r:r[9]['metadata'].update(retained_source={}),
            lambda r:r[9]['payload'].update(id=r[7]['payload']['id']),
            lambda r:r[9]['payload']['internal_chat_message_metadata_passthrough'].update(content_item_kinds=['generic.unknown']),
            lambda r:r.pop(9),lambda r:r.pop(8),lambda r:r.pop(7),lambda r:r.pop(5),lambda r:r.pop(10),
            lambda r:r.insert(10,deepcopy(r[9])),
            lambda r:r.append(deepcopy(r[10])),
            lambda r:r[8]['payload']['item']['content'][0].update(text='changed'),
            lambda r:r[7]['metadata']['retained_source'].update(complete=False),
            lambda r:r[10]['payload'].update(type='task_complete')]
        for change in changes:
            altered=deepcopy(rows);change(altered)
            for ordinal,row in enumerate(altered):row['ordinal']=ordinal
            with self.subTest(change=change):self.assertEqual(fold_codex_original(altered,**options)['state'],'review')
    def test_owner_permission_and_original_digest_still_required(self):
        rows,options=synthetic_interrupted_rollout()
        for changes in(dict(owner_primary=False),dict(prompt_digest='0'*64),dict(session_id=str(uuid4()))):
            self.assertEqual(fold_codex_original(rows,**dict(options,**changes))['state'],'review')

class InterruptedStorageTests(CodexStorageTests):
    async def test_interrupted_observation_has_closed_schema_and_fresh_correction_permission(self):
        self.ledger.record(Claim('driver','version'),event_id='old',source='old-source',kind='world',value='6')
        self.review=lambda turn,admission:UserRevision(Claim('driver','version'),'7','correct',1)
        self.observation.update(terminal_kind='turn_aborted',terminal_reason='interrupted',abort_notice_ordinal=5,complete_ordinal=6,event_count=7)
        await self.call('prepare');original=deepcopy(self.observation)
        for change in(dict(terminal_kind='task_complete'),dict(terminal_reason='timeout'),dict(abort_notice_ordinal=True),
                      dict(abort_notice_ordinal=4),dict(abort_notice_ordinal=6),dict(unexpected=True)):
            self.observation=dict(original,**change)
            self.assertEqual((await self.call('qualify'))['status'],'blocked')
            self.assertEqual(self.ledger.resolve(Claim('driver','version'))['value'],'6')
        self.observation=original;self.authorized=False
        self.assertEqual((await self.call('qualify'))['status'],'blocked')
        self.assertEqual(self.storage.writer.calls,0)
        self.authorized=True;self.assertTrue((await self.call('qualify'))['qualified'])
        self.assertEqual(self.ledger.resolve(Claim('driver','version'))['value'],'7')
        self.assertEqual(self.storage.writer.calls,0)
        self.assertTrue((await self.call('observe'))['stored'])
        self.assertEqual(self.storage.writer.calls,1)

def load_tests(loader,tests,pattern):
    return unittest.TestSuite(loader.loadTestsFromName(name)for name in(
        __name__+'.InterruptedFoldTests',__name__+'.InterruptedStorageTests.test_interrupted_observation_has_closed_schema_and_fresh_correction_permission'))

if __name__=='__main__':unittest.main(verbosity=2)
