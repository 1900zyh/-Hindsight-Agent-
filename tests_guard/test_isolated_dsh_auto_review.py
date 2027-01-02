"""Optional source reviewer composition, all model and engine responses scripted."""
import asyncio,json,sys,unittest
from dataclasses import replace
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
from tests_guard import test_isolated_dsh_factory as helpers
from memory_guard.isolated_dsh_factory import create_worker


class AutoReviewFactory(unittest.IsolatedAsyncioTestCase):
    write_manifest=helpers.FactoryTests.write_manifest
    scope=helpers.FactoryTests.scope
    context=helpers.FactoryTests.context
    async def asyncSetUp(self):
        await helpers.FactoryTests.asyncSetUp(self)
        self.row['fact_text']='';self.write_manifest()
        self.extra_allowed=True;self.reviews=[];self.verdict='supported';self.on_review=None
        async def reviewer(request):
            self.reviews.append(request)
            if self.on_review:await self.on_review(request)
            return dict(verdict=self.verdict)
        sys.modules['factory_unit_holder'].reviewer=reviewer
        sys.modules['factory_unit_holder'].authorized=lambda:self.extra_allowed
        review_builder=self.root/'source_reviewer.py'
        review_builder.write_text("async def create_reviewer(sources,options,*,is_authorized):\n from memory_guard.source_review import SourceMappingReviewer\n import factory_unit_holder\n factory_unit_holder.review_instance=SourceMappingReviewer(sources,factory_unit_holder.reviewer,reviewer_version='test1',rules_version='rules1',is_authorized=lambda: is_authorized() and factory_unit_holder.authorized())\n return factory_unit_holder.review_instance\n")
        self.runtime.options.update(source_review_factory=str(review_builder),source_review_options={})
    compose=helpers.FactoryTests.compose
    async def test_supported_actual_full_candidate_maps_once_then_cache_hits_reread(self):
        bindings=await self.compose();reads,value=await self.context(bindings)
        self.assertIn('"值":"6"',value['context']);self.assertEqual(len(self.reviews),1)
        self.assertEqual(self.reviews[0]['candidate']['text'],'The driver version is 6.')
        self.assertEqual(self.reviews[0]['original']['text'],self.row['original'])
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        count=len(self.calls);reads,value=await self.context(bindings)
        self.assertIn('"值":"6"',value['context']);self.assertEqual(len(self.reviews),1)
        self.assertGreater(len(self.calls),count)
    async def test_unknown_or_additional_assertion_never_records(self):
        self.units[0]['text']='The driver version is 6. Production is ready.';self.verdict='unknown'
        bindings=await self.compose();_,value=await self.context(bindings)
        self.assertEqual(self.reviews[0]['candidate']['text'],self.units[0]['text'])
        self.assertEqual(bindings.storage.ledger.revision,0);self.assertNotIn('"值"',value['context'])
    async def test_two_supported_actual_candidates_refuse_mapping(self):
        self.units.append(dict(self.units[0],id=str(uuid4()),text='driver current version is 6.'))
        bindings=await self.compose()
        with self.assertRaisesRegex(ValueError,'ambiguous'):
            await self.context(bindings)
        self.assertEqual(len(self.reviews),2);self.assertEqual(bindings.storage.ledger.revision,0)
    async def test_withdrawal_during_model_await_never_records(self):
        from memory_guard.privacy import PrivacyStore
        from memory_guard.turns import turn_key
        bindings=await self.compose()
        async def withdraw(request):
            with PrivacyStore(bindings.storage.outbox.policy,'dsh')as policy:
                policy.block(turn_key(self.binding['project'],'unit-original'))
        self.on_review=withdraw
        with self.assertRaises((ValueError,PermissionError)):await self.context(bindings)
        self.assertEqual(bindings.storage.ledger.revision,0)
    async def test_fact_mutation_invalidates_cached_approval_and_reviews_full_new_text(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        self.units[0]['text']='The driver version is 6. Production is ready.';self.verdict='unknown'
        _,value=await self.context(bindings)
        self.assertEqual(len(self.reviews),2);self.assertNotIn('"值"',value['context'])
    async def test_restart_does_not_reuse_review_approval(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        await reads.request(self.scope(),'revision','',recheck=lambda:True);await bindings.close()
        again=await self.compose();_,value=await self.context(again)
        self.assertIn('"值":"6"',value['context']);self.assertEqual(len(self.reviews),2)
    async def test_static_manifest_path_with_configured_reviewer_still_zero_model_calls(self):
        self.row['fact_text']=self.units[0]['text'];self.write_manifest()
        bindings=await self.compose();_,value=await self.context(bindings)
        self.assertIn('"值":"6"',value['context']);self.assertEqual(self.reviews,[])

    async def test_extra_reviewer_permission_revokes_cached_approval(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        await reads.request(self.scope(),'revision','',recheck=lambda:True)
        self.extra_allowed=False
        count=len(self.calls)
        with self.assertRaises((ValueError,PermissionError)):await self.context(bindings)
        self.assertEqual(len(self.reviews),1)
        # The read guard rejects before any source read or cached approval use.
        self.assertEqual(len(self.calls),count)

    async def test_unrelated_whole_fact_does_not_prevent_reviewing_target_candidate(self):
        self.units.insert(0,dict(self.units[0],id=str(uuid4()),text='Unrelated tool status is ready.'))
        bindings=await self.compose();_,value=await self.context(bindings)
        self.assertIn('"值":"6"',value['context']);self.assertEqual(len(self.reviews),1)
        self.assertEqual(self.reviews[0]['candidate']['text'],'The driver version is 6.')


    async def test_reviewer_permission_revoked_between_context_and_revision(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        self.extra_allowed=False
        with self.assertRaises(PermissionError):
            await reads.request(self.scope(),'revision','',recheck=lambda:True)
        self.assertIsNone(reads._reader)
    async def test_reviewer_rules_change_between_context_and_revision(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        sys.modules['factory_unit_holder'].review_instance.rules_version='changed-rules'
        with self.assertRaises(PermissionError):
            await reads.request(self.scope(),'revision','',recheck=lambda:True)
    async def test_reviewer_permission_revoked_at_context_final_delivery(self):
        bindings=await self.compose();reads,value=await self.context(bindings)
        self.extra_allowed=False
        with self.assertRaises(PermissionError):
            reads.check_delivery(self.scope(),value,recheck=lambda:True)
    async def test_reviewer_rules_change_at_revision_final_delivery(self):
        bindings=await self.compose();reads,_=await self.context(bindings)
        value=await reads.request(self.scope(),'revision','',recheck=lambda:True)
        sys.modules['factory_unit_holder'].review_instance.rules_version='changed-rules'
        with self.assertRaises(PermissionError):
            reads.check_delivery(self.scope(),value,recheck=lambda:True)
    async def test_new_supported_fact_during_review_invalidates_whole_inventory(self):
        bindings=await self.compose()
        async def append(request):
            if len(self.units)==1:
                self.units.append(dict(self.units[0],id=str(uuid4()),text='driver current version is 6.'))
        self.on_review=append
        with self.assertRaisesRegex(ValueError,'inventory changed'):
            await self.context(bindings)
        self.assertEqual(bindings.storage.ledger.revision,0)
        self.assertEqual(len(self.reviews),1)
    async def test_mutable_unrelated_fact_changed_during_review_invalidates_inventory(self):
        self.units.insert(0,dict(self.units[0],id=str(uuid4()),text='Tool status is ready.'))
        bindings=await self.compose()
        async def mutate(request):self.units[0]['text']='Tool status is paused.'
        self.on_review=mutate
        with self.assertRaisesRegex(ValueError,'inventory changed'):
            await self.context(bindings)
        self.assertEqual(bindings.storage.ledger.revision,0)


if __name__=='__main__':unittest.main(verbosity=2)
