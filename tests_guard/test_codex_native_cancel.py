"""Pure protocol/receipt negative controls. No CLI, sockets or local stores."""
from copy import deepcopy
import unittest
from tests_guard.codex_native_cancel import interruption_binding, validate_receipt, PROMPT


def rows():
    return [
        dict(ordinal=0, type='session_meta', payload={}),
        dict(ordinal=1, type='event_msg', payload=dict(type='item_completed', turn_id='synthetic-turn',
             item=dict(type='UserMessage', content=[dict(type='text', text=PROMPT, text_elements=[])]))),
        dict(ordinal=2, type='response_item', payload=dict(type='message', role='user',
             internal_chat_message_metadata_passthrough=dict(content_item_kinds=['generic.turn_aborted']))),
        dict(ordinal=3, type='event_msg', payload=dict(type='turn_aborted', reason='interrupted',
             turn_id='synthetic-turn', root_turn_id='synthetic-turn')),
    ]


def receipt():
    return dict(status='passed', actualCLI=True, actualOfficialNodeHooks=True, actualPrivateIPC=True,
        actualLocalStores=True, nativeInterrupted=True, preparedBeforeInterrupt=True, beforeReadBlocked=True,
        signalAcknowledged=True, hostCancelCalled=False, hostCancelCalls=0, qualificationCalls=1, engineCalls=0,
        realModelCalls=0, cliExitCode=1, operations=['prepare', 'readTranscript', 'foldTranscript', 'qualify'],
        storageResults=[dict(operation='prepare',status='prepared',qualified=False),dict(operation='qualify',status='blocked',qualified=False)],folds=[dict(state='consumed',terminal_kind='turn_aborted',terminal_reason='interrupted')],currentStoragePermissionRevoked=True,qualifiedOriginals=0,
        host=dict(recoverRejected=True, readBlocked=True), ledger=dict(value='6', revision=1),
        nativeUserOrdinal=1, nativeNoticeOrdinal=2, nativeAbortOrdinal=3,native_interruption=interruption_binding(rows(),prompt=PROMPT)['native_interruption'])


class NativeCancelReceiptTests(unittest.TestCase):
    def test_synthetic_protocol_preserves_read_barrier_without_fresh_recovery_permission(self):
        original=rows();before=deepcopy(original)
        self.assertEqual({k:v for k,v in interruption_binding(original,prompt=PROMPT).items() if k!='native_interruption'},dict(
            turn_id='synthetic-turn',user_ordinal=1,notice_ordinal=2,abort_ordinal=3))
        self.assertEqual(original,before)
        self.assertTrue(validate_receipt(receipt()))

    def test_host_cancel_or_terminate_receipts_cannot_substitute_for_native_interrupt(self):
        for change in [dict(hostCancelCalled=True),dict(hostCancelCalls=1),dict(hostCancelCalls=False),
                       dict(cliExitCode=3221225786),dict(cliExitCode=True),dict(signalAcknowledged=False),dict(nativeInterrupted=False)]:
            with self.subTest(change=change),self.assertRaises(ValueError):validate_receipt({**receipt(),**change})

    def test_unsupported_terminal_handoff_or_unblocked_read_cannot_be_claimed(self):
        for change in [dict(currentStoragePermissionRevoked=False),dict(folds=[dict(state='consumed')]),dict(beforeReadBlocked=False),dict(qualifiedOriginals=1),
                       dict(engineCalls=1),dict(realModelCalls=1),dict(operations=['prepare','qualify','observe']),
                       dict(host=dict(recoverRejected=True,readBlocked=False)),dict(ledger=dict(value='7',revision=2))]:
            with self.subTest(change=change),self.assertRaises(ValueError):validate_receipt({**receipt(),**change})

    def test_receipt_ordinals_are_exact_non_boolean_and_ordered(self):
        for change in [dict(nativeUserOrdinal=True),dict(nativeNoticeOrdinal=1),dict(nativeAbortOrdinal=0),
                       dict(nativeAbortOrdinal=None),dict(nativeUserOrdinal=-1)]:
            with self.subTest(change=change),self.assertRaises(ValueError):validate_receipt({**receipt(),**change})

    def test_persisted_native_reason_identity_and_notice_kind_are_required(self):
        for field,key,value in [('abort','turn_id','foreign'),('abort','root_turn_id','foreign'),('abort','reason','termination'),('notice','content_item_kinds',[]),('user','ordinal',0)]:
            altered=receipt();altered['native_interruption'][field][key]=value
            with self.subTest(field=field,key=key),self.assertRaises(ValueError):validate_receipt(altered)

    def test_native_missing_duplicate_foreign_or_completed_turn_is_rejected(self):
        candidates=[]
        for index in [1,2,3]:
            altered=rows();altered.pop(index)
            for ordinal,row in enumerate(altered):row['ordinal']=ordinal
            candidates.append(altered)
        altered=rows();altered[3]['payload']['turn_id']='other';candidates.append(altered)
        altered=rows();altered[3]['payload']['reason']='termination';candidates.append(altered)
        altered=rows();altered[1]['payload']['item']['content'][0]['text']='other';candidates.append(altered)
        altered=rows();altered.append(dict(ordinal=4,type='event_msg',payload=dict(type='task_complete')));candidates.append(altered)
        altered=rows();altered.append({**deepcopy(altered[3]),'ordinal':4});candidates.append(altered)
        for candidate in candidates:
            with self.subTest(candidate=candidate),self.assertRaises(ValueError):interruption_binding(candidate,prompt=PROMPT)


if __name__=='__main__':
    unittest.main(verbosity=2)
