"""Scripted intent decisions, real existing consumption and privacy stores."""
import asyncio
from copy import deepcopy
from dataclasses import asdict,replace
import unittest

from memory_guard import Claim
from memory_guard.correction_intent import CorrectionIntentReviewer
from memory_guard.dsh_storage import DshHostStorage,UserRevision
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import turn_key
from tests_guard.test_dsh_storage import DshStorageTests,Writer


class IntentTests(DshStorageTests):
    def setUp(self):
        super().setUp()
        self.claim=Claim('driver','version')
        self.turn=replace(self.turn,text='之前driver版本记错了，正确是7。')
        self.prepare['source']=asdict(self.turn)
        self.calls=[]
        self.reply=dict(intent='correction',currentness='current',value_quote='7')
        self.hook=None
        async def model(request):
            self.calls.append(deepcopy(request))
            if self.hook:await self.hook(request)
            return deepcopy(self.reply)
        self.model=model
        self.adapter=self.make_adapter()
        self.storage=DshHostStorage(self.ledger,self.sources,bank_id='selected',scope_identity='scope52',
            is_authorized=lambda a:self.authorized,review_correction_async=self.adapter)
        self.storage.writer=Writer(self.ledger)

    def make_adapter(self,**kwargs):
        return CorrectionIntentReviewer(self.ledger,self.claim,self.model,reviewer_version='intent1',rules_version='rules1',
            is_authorized=lambda:self.authorized,**kwargs)

    async def qualify(self):return await self.dispatch('qualify',await self.observation())

    async def test_consumed_exact_span_creates_only_host_claim_user_event(self):
        self.ledger.record(self.claim,event_id='initial',source='initial',kind='world',value='6')
        result=await self.qualify()
        self.assertTrue(result['qualified']);self.assertTrue(result['changed']);self.assertEqual(result['revision'],2)
        current=self.ledger.resolve(self.claim);self.assertEqual(current['value'],'7');self.assertEqual(current['action'],'correct')
        with self.ledger.connect()as db:row=db.execute('SELECT payload FROM events WHERE rev=2').fetchone()
        import json
        payload=json.loads(row['payload']);self.assertEqual(payload['kind'],'user');self.assertTrue(payload['turn_ref'])
        self.assertTrue(payload['source'].startswith('user-turn-'));self.assertFalse(payload['source'].startswith('hs-'))
        request,=self.calls
        for forbidden in('bank','project','admission','owner','expected','event_id'):
            self.assertNotIn(forbidden,request)
        self.assertEqual(request['claim'],asdict(self.claim));self.assertEqual(request['original'],self.turn.text)
        self.assertEqual(request['scope'],asdict(self.ledger.scope))
        self.assertIn('Currentness describes whether the proposed new value applies now',request['instructions'])
        self.assertEqual(self.storage.writer.calls,0)

    async def test_confirmed_question_quote_plan_history_do_not_create_revision(self):
        for intent,currentness in [('question','current'),('quoted','unknown'),('plan','future'),('historical','past')]:
            self.reply=dict(intent=intent,currentness=currentness,value_quote=None)
            result=await self.qualify();self.assertTrue(result['qualified']);self.assertFalse(result['changed'])
            self.assertEqual(self.ledger.revision,0)

    async def test_assertion_and_change_use_host_action_mapping(self):
        self.reply['intent']='assertion';r=await self.adapter(self.turn,self.admission,recheck=lambda:True)
        self.assertEqual((r.claim,r.value,r.action,r.expected),(self.claim,'7','fact',0))
        self.reply['intent']='change';r=await self.adapter(self.turn,self.admission,recheck=lambda:True)
        self.assertEqual((r.action,r.effective),('change',None))

    async def test_existing_equal_assertion_still_gets_owned_replayable_event(self):
        self.ledger.record(self.claim,event_id='initial',source='initial',kind='user',value='7')
        self.reply['intent']='assertion';reviewed=await self.adapter(self.turn,self.admission,recheck=lambda:True)
        self.assertEqual((reviewed.action,reviewed.value,reviewed.expected),('fact','7',1))

    async def test_unknown_or_noncurrent_revision_blocks_qualification(self):
        for changes in [dict(intent='unknown'),dict(currentness='past'),dict(currentness='future')]:
            original=deepcopy(self.reply);self.reply.update(changes)
            result=await self.qualify();self.assertFalse(result.get('qualified',False));self.assertEqual(self.ledger.revision,0)
            self.reply=original

    async def test_extra_authority_or_action_or_expected_is_rejected(self):
        for field,value in [('bank','foreign'),('claim',asdict(self.claim)),('permission',True),('expected',0),('action','correct')]:
            self.reply[field]=value
            self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)
            self.reply.pop(field)

    async def test_invalid_nonunique_and_nonfact_quotes_are_rejected(self):
        original=deepcopy(self.reply)
        for changes in [dict(value_quote=True),dict(value_quote=7),dict(value_quote=''),dict(value_quote=' 7'),
                        dict(value_quote='8'),dict(value_quote=None),dict(value_quote='v7'),
                        dict(intent='question',currentness='current')]:
            self.reply=dict(original,**changes)
            self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)

    async def test_wrong_owner_source_or_unconsumed_never_calls_model(self):
        self.assertFalse((await self.dispatch('qualify',{})).get('qualified',False))
        payload=await self.observation()
        self.authorized=False;self.assertFalse((await self.dispatch('qualify',payload)).get('qualified',False));self.assertEqual(self.calls,[])

    async def test_privacy_blocked_before_and_during_review_prevents_commit(self):
        payload=await self.observation()
        with PrivacyStore(self.storage.policy,'dsh')as p:p.block(turn_key(self.scope.project,self.turn.turn_id))
        self.assertFalse((await self.dispatch('qualify',payload)).get('qualified',False));self.assertEqual(self.calls,[])

    async def test_privacy_withdrawal_during_model_wait_prevents_commit(self):
        async def withdraw(q):
            with PrivacyStore(self.storage.policy,'dsh')as p:p.block(turn_key(self.scope.project,self.turn.turn_id))
        self.hook=withdraw;self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)

    async def test_authorization_revocation_during_model_wait_latches(self):
        async def revoke(q):self.authorized=False
        self.hook=revoke;self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)

    async def test_concurrent_ledger_event_during_model_wait_rejects_stale_expected(self):
        async def changed(q):self.ledger.record(Claim('other','version'),event_id='other',source='other',kind='user',value='1')
        self.hook=changed;self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,1)

    async def test_callback_request_or_rule_mutation_refuses(self):
        for mode in('request','rules','callback'):
            async def changed(q):
                if mode=='request':q['original']='modified'
                elif mode=='rules':self.adapter.rules_version='changed'
                else:self.adapter.model=lambda q:None
            self.hook=changed;self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)
            self.adapter=self.make_adapter();self.storage._review_correction_async=self.adapter

    async def test_replay_same_turn_keeps_stable_event_and_current_value(self):
        first=await self.qualify();second=await self.qualify()
        self.assertEqual(first['event_id'],second['event_id']);self.assertEqual(self.ledger.revision,1)

    async def test_cancellation_and_timeout_never_commit(self):
        started=asyncio.Event()
        async def wait(q):started.set();await asyncio.Event().wait()
        self.hook=wait
        work=asyncio.create_task(self.qualify());await started.wait();work.cancel()
        with self.assertRaises(asyncio.CancelledError):await work
        self.adapter=self.make_adapter(timeout=.01);self.storage._review_correction_async=self.adapter
        self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)

    def test_required_runtime_registration_test_commit_categories_cannot_be_user_events(self):
        for attribute in('deployment','initiative','acceptance','configuration','code','decision'):
            with self.assertRaises(ValueError):CorrectionIntentReviewer(self.ledger,Claim('driver',attribute),self.model,
                reviewer_version='intent1',rules_version='rules1',is_authorized=lambda:True)

    def test_two_review_modes_are_explicitly_mutually_exclusive(self):
        with self.assertRaises(ValueError):DshHostStorage(self.ledger,self.sources,bank_id='selected',scope_identity='scope52',
            is_authorized=lambda a:True,review_correction=lambda *a:None,review_correction_async=self.adapter)

    async def test_nochange_final_callback_cannot_mutate_reply_or_request(self):
        reply=dict(intent='question',currentness='current',value_quote=None)
        entered=False;request=None
        async def model(q):
            nonlocal entered,request
            entered=True;request=q;return reply
        self.adapter=CorrectionIntentReviewer(self.ledger,self.claim,model,reviewer_version='intent1',rules_version='rules1',
            is_authorized=lambda:True)
        count=0
        def recheck():
            nonlocal count
            if entered:
                count+=1
                if count==2:reply['intent']='unknown'
            return True
        with self.assertRaises(PermissionError):await self.adapter(self.turn,self.admission,recheck=recheck)
        self.assertEqual(self.ledger.revision,0)

    async def test_async_serialization_preserves_distinct_owned_turns(self):
        from dataclasses import replace
        self.reply['intent']='assertion'
        first=await self.observation()
        self.turn=replace(self.turn,turn_id='["session52","message-other"]')
        self.admission=dict(self.admission,message_id='message-other')
        self.prepare=dict(self.prepare,source=asdict(self.turn),admission=self.admission,message_digest='b'*64)
        self.assertIn((await self.dispatch('prepare',self.prepare))['status'],('prepared','duplicate'))
        item=next(i for i in (await self.dispatch('pending'))['items']if i['turn_id']==self.turn.turn_id)
        second=dict(item,state='consumed',text=self.turn.text,durable=True,session_id='session52',
            publicRead=True,observed_sequence=4,eventCount=5,inheritedEventCount=0)
        async def pause(q):await asyncio.sleep(.01)
        self.hook=pause
        results=await asyncio.gather(self.dispatch('qualify',first),self.dispatch('qualify',second))
        self.assertTrue(all(r['qualified']for r in results));self.assertEqual(self.ledger.revision,2)
        self.assertNotEqual(results[0]['event_id'],results[1]['event_id'])

    async def test_final_storage_callback_reviewer_rule_change_cannot_commit(self):
        import inspect
        def authorize(a):
            if any(frame.function=='_qualify' for frame in inspect.stack()):self.adapter.rules_version='changed'
            return True
        self.storage._authorize=authorize
        self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)

    async def test_actual_project_scope_is_review_data_and_cannot_change(self):
        async def changed(q):q['scope']['project']='foreign-project'
        self.hook=changed
        self.assertFalse((await self.qualify()).get('qualified',False));self.assertEqual(self.ledger.revision,0)

    async def test_repeated_or_overlapping_quote_is_not_first_matched(self):
        for text,quote in [('driver版本7，正确值也是7。','7'),('driver值aaa。','aa')]:
            turn=replace(self.turn,text=text)
            self.reply=dict(intent='assertion',currentness='current',value_quote=quote)
            with self.assertRaises(PermissionError):await self.adapter(turn,self.admission,recheck=lambda:True)

    async def test_unique_quote_preserves_emoji_fullwidth_and_decimal(self):
        for text,quote in [('🛠️driver当前版本为7.2。','7.2'),('driver当前版本为７。','７')]:
            turn=replace(self.turn,text=text)
            self.reply=dict(intent='assertion',currentness='current',value_quote=quote)
            reviewed=await self.adapter(turn,self.admission,recheck=lambda:True)
            self.assertEqual(reviewed.value,quote)

    async def test_old_offset_protocol_is_not_silently_repaired(self):
        self.reply=dict(intent='assertion',currentness='current',start=0,end=1)
        with self.assertRaises(PermissionError):await self.adapter(self.turn,self.admission,recheck=lambda:True)


class MeaningInstructionsTests(IntentTests):
    async def test_complete_request_explains_value_labels_action_and_unicode_without_extra_authority(self):
        result=await self.adapter(self.turn,self.admission,recheck=lambda:True)
        self.assertEqual(result.value,'7')
        request,=self.calls
        self.assertEqual(set(request),{'format','scope','claim','original','reviewer_version','rules_version',
            'instructions','response_schema','input_binding'})
        self.assertEqual(request['format'],'user-correction-intent-v2')
        self.assertEqual(request['claim'],asdict(self.claim))
        self.assertEqual(request['scope'],asdict(self.ledger.scope))
        for instruction in ('Interpret intent independently from negation and old/new value contrasts',
            'previously communicated or recorded information as mistaken',
            'present-state statement rejecting an alternative value remains assertion',
            'Attribute labels, relational words and explanations are outside that value',
            'prefixes, suffixes, punctuation and leading zeros',
            'Never apply NFC or NFD normalization', 'identical codepoint sequence'):
            self.assertIn(instruction,request['instructions'])
        self.assertEqual(set(request['response_schema']),{'intent','currentness','value_quote'})
        self.assertEqual(self.ledger.revision,0)

    async def test_host_action_mapping_stays_fixed_for_scripted_semantic_categories(self):
        scenarios=[
            ('driver当前不为R3，当前确认为R8。','assertion','fact'),
            ('我先前提供的driver为R3是误报，现在更正为R8。','correction','correct'),
            ('driver先前实际运行R3，本次升级已经完成，现运行R8。','change','change')]
        for text,intent,action in scenarios:
            self.reply=dict(intent=intent,currentness='current',value_quote='R8')
            result=await self.adapter(replace(self.turn,text=text),self.admission,recheck=lambda:True)
            self.assertEqual((result.value,result.action,result.expected),('R8',action,0))
        self.assertEqual(self.ledger.revision,0)

    async def test_verbatim_identifier_preserves_value_punctuation_width_and_combining_marks(self):
        value='v０８.０-e\u0301'
        text='driver当前版本标识为'+value+'。'
        self.reply=dict(intent='assertion',currentness='current',value_quote=value)
        result=await self.adapter(replace(self.turn,text=text),self.admission,recheck=lambda:True)
        self.assertEqual(result.value,value)
        self.assertEqual(result.value.encode('utf8'),value.encode('utf8'))
        self.reply['value_quote']='v０８.０-é'
        with self.assertRaises(PermissionError):
            await self.adapter(replace(self.turn,text=text),self.admission,recheck=lambda:True)

    async def test_added_instructions_keep_unique_quote_schema_and_permission_checks(self):
        for text,reply in [
            ('driver运行R8，记录也写R8。',dict(intent='assertion',currentness='current',value_quote='R8')),
            ('aaa',dict(intent='assertion',currentness='current',value_quote='aa')),
            ('driver运行R8。',dict(intent='assertion',currentness='current',value_quote='R8',action='fact')),
            ('driver运行R8。',dict(intent='assertion',currentness='current',value_quote=' R8'))]:
            self.reply=reply
            with self.assertRaises(PermissionError):
                await self.adapter(replace(self.turn,text=text),self.admission,recheck=lambda:True)
        self.authorized=False
        with self.assertRaises(PermissionError):
            await self.adapter(self.turn,self.admission,recheck=lambda:True)
        self.assertEqual(self.ledger.revision,0)


def load_tests(loader,tests,pattern):
    return unittest.TestSuite(cls(name)for cls in (IntentTests,MeaningInstructionsTests)
        for name in vars(cls)if name.startswith('test_'))


if __name__=='__main__':unittest.main(verbosity=2)
