"""Strict fold checks using self-contained synthetic native rollout shapes."""
from copy import deepcopy
from hashlib import sha256
import importlib.util
from pathlib import Path
import unittest
from tests_guard.codex_rollout_fixture import synthetic_codex_rollout

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('codex_recovery',ROOT/'memory_guard/codex_recovery.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
fold=module.fold_codex_original


def renumber(rows):
    for index,row in enumerate(rows):row['ordinal']=index
    return rows


class CodexRecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture=synthetic_codex_rollout(str(ROOT/'synthetic-checkout'))
        cls.rows=cls.fixture['transcripts'][0]['rows']
        cls.prompts=[row for row in cls.fixture['hookEvents'] if row['hook_event_name']=='UserPromptSubmit']
        cls.prompts.sort(key=lambda row:next(event['ordinal'] for event in cls.rows
            if event['type']=='event_msg' and event['payload'].get('type')=='task_started' and
            event['payload'].get('turn_id')==row['turn_id']))

    def options(self,index=1):
        event=self.prompts[index]
        return dict(session_id=event['session_id'],cwd=event['cwd'],turn_id=event['turn_id'],
                    prompt_digest=sha256(event['prompt'].encode('utf8')).hexdigest(),owner_primary=True)

    def result(self,rows=None,index=1,**changes):
        return fold(deepcopy(self.rows) if rows is None else rows,**dict(self.options(index),**changes))

    def review(self,rows=None,reason=None,**changes):
        result=self.result(rows,**changes)
        self.assertEqual(result['state'],'review',result)
        self.assertEqual(set(result),{'state','reason'})
        if reason:self.assertEqual(result['reason'],reason)
        return result

    def mutate(self,ordinal,callback):
        rows=deepcopy(self.rows)
        callback(rows[ordinal])
        return rows

    def test_two_synthetic_native_turns_have_exact_consumed_text_and_distinct_ids(self):
        for index in (0,1):
            with self.subTest(index=index):
                value=self.result(index=index)
                self.assertEqual(value['state'],'consumed',value)
                self.assertEqual(value['text'],self.prompts[index]['prompt'])
                self.assertNotEqual(value['message_id'],value['retained_message_id'])
                self.assertEqual(value['ordinal'],[8,17][index])
                self.assertEqual(value['complete_ordinal'],[13,22][index])

    def test_both_synthetic_rollout_snapshots_fold_identically(self):
        for row in self.fixture['transcripts']:
            self.assertEqual(self.result(rows=row['rows']),self.result())

    def test_owner_primary_must_be_explicit_true(self):
        for value in (False,None,0,1,'owner',{},[]):
            with self.subTest(value=value):self.review(owner_primary=value,reason='owner_primary_required')

    def test_host_binding_identifiers_and_prompt_digest_are_strict(self):
        for key,value in (('session_id','unknown'),('turn_id','unknown'),('cwd',''),
                          ('prompt_digest','A'*64),('prompt_digest','0'*63)):
            with self.subTest(key=key):self.review(**{key:value})

    def test_non_json_and_nonfinite_values_are_review(self):
        for value in (object(),float('nan'),float('inf')):
            rows=deepcopy(self.rows);rows[0]['value']=value
            self.review(rows,reason='non_json_log')

    def test_cyclic_python_object_cannot_escape_review(self):
        rows=deepcopy(self.rows);rows[0]['cycle']=rows
        self.review(rows,reason='non_json_log')

    def test_unpaired_unicode_is_review_without_leaking_text(self):
        rows=deepcopy(self.rows)
        rows[16]['payload']['content'][0]['text']='bad\ud800'
        rows[17]['payload']['item']['content'][0]['text']='bad\ud800'
        self.review(rows,reason='invalid_user_unicode')

    def test_full_log_ordinals_cannot_have_gaps_duplicates_or_bool(self):
        for value in (0,18,True,-1,None):
            with self.subTest(value=value):self.review(self.mutate(17,lambda row:row.update(ordinal=value)),reason='noncontiguous_ordinals')
        self.review(self.rows[1:],reason='noncontiguous_ordinals')

    def test_session_meta_is_first_and_unique(self):
        rows=deepcopy(self.rows);rows[0],rows[1]=rows[1],rows[0]
        self.review(renumber(rows),reason='session_meta_not_first_unique')
        rows=deepcopy(self.rows);rows.append(deepcopy(rows[0]))
        self.review(renumber(rows),reason='session_meta_not_first_unique')

    def test_session_meta_id_session_cwd_and_source_must_match(self):
        for key,value in (('id',self.options()['turn_id']),('session_id',self.options()['turn_id']),
                          ('cwd','elsewhere'),('source','cli'),('source',{'subagent':{}}),
                          ('thread_source','subagent')):
            with self.subTest(key=key,value=value):self.review(self.mutate(0,lambda row:row['payload'].update({key:value})))

    def test_missing_source_never_implies_primary(self):
        for key in ('source','thread_source'):
            self.review(self.mutate(0,lambda row:row['payload'].pop(key)),reason='session_meta_source')

    def test_any_explicit_child_or_parent_attribution_is_review(self):
        for ordinal in (0,14,15,17):
            for key,value in (('agent_id','child'),('agent_type','explorer'),('parent_turn_id','parent'),
                              ('parent_thread_id','parent'),('initiating_agent_path',[]),
                              ('forked_from_id','fork-parent')):
                with self.subTest(ordinal=ordinal,key=key):
                    self.review(self.mutate(ordinal,lambda row:row['payload'].update({key:value})),reason='foreign_attribution')

    def test_turn_attribution_requires_explicit_null_parent_and_initiator(self):
        for key in ('parent_turn_id','initiating_agent_path'):
            self.review(self.mutate(14,lambda row:row['payload']['turn_attribution'].pop(key)),reason='task_not_primary_exec')
            self.review(self.mutate(14,lambda row:row['payload']['turn_attribution'].update({key:'child'})),reason='task_not_primary_exec')

    def test_root_and_exec_trigger_must_be_exact(self):
        for key,value in (('turn_id',self.options(0)['turn_id']),('root_turn_id',self.options(0)['turn_id']),
                          ('turn_trigger','subagent')):
            self.review(self.mutate(14,lambda row:row['payload']['turn_attribution'].update({key:value})))

    def test_unknown_attribution_fields_and_sources_are_review(self):
        self.review(self.mutate(14,lambda row:row['payload']['turn_attribution'].update(source='future')),
                    reason='task_attribution_binding')
        for ordinal in (14,15,17):
            self.review(self.mutate(ordinal,lambda row:row['payload'].update(source='future')),
                        reason='unknown_attribution_source')

    def test_duplicate_started_or_complete_is_review(self):
        for index in (14,22):
            rows=deepcopy(self.rows);rows.insert(index+1,deepcopy(rows[index]))
            self.review(renumber(rows))

    def test_duplicate_context_is_review(self):
        rows=deepcopy(self.rows);rows.insert(16,deepcopy(rows[15]))
        self.review(renumber(rows),reason='duplicate_turn_context')

    def test_context_wrong_turn_root_or_cwd_is_review(self):
        for key,value in (('turn_id',self.options(0)['turn_id']),('root_turn_id',self.options(0)['turn_id']),('cwd','foreign')):
            self.review(self.mutate(15,lambda row:row['payload'].update({key:value})))

    def test_missing_context_retained_user_or_completion_is_review(self):
        for index in (15,16,17,22):
            rows=deepcopy(self.rows);rows.pop(index)
            with self.subTest(index=index):self.review(renumber(rows))

    def test_native_user_is_not_a_response_item_fallback(self):
        rows=deepcopy(self.rows);rows[17]['payload']['item']['type']='AgentMessage'
        self.review(rows,reason='incomplete_completed_turn')

    def test_consumption_requires_exact_thread_turn_and_native_message_id(self):
        for key,value in (('thread_id',self.options()['turn_id']),('turn_id',self.options(0)['turn_id'])):
            self.review(self.mutate(17,lambda row:row['payload'].update({key:value})))
        self.review(self.mutate(17,lambda row:row['payload']['item'].update(id='not-native-uuid')))
        self.review(self.mutate(17,lambda row:row['payload']['item'].update(id=self.rows[8]['payload']['item']['id'])))

    def test_duplicate_native_user_and_changed_consumed_text_are_review(self):
        rows=deepcopy(self.rows);rows.insert(18,deepcopy(rows[17]))
        self.review(renumber(rows),reason='duplicate_user_message')
        self.review(self.mutate(17,lambda row:row['payload']['item']['content'][0].update(text='changed')),reason='changed_consumed_text')

    def test_retained_source_must_be_complete_user_provenance(self):
        for key,value in (('content_item_kinds',['hook.context']),('content_item_metadata',[{'provenance':{'type':'harness'}}])):
            self.review(self.mutate(16,lambda row:row['payload']['internal_chat_message_metadata_passthrough'].update({key:value})),reason='unsupported_user_source')
        for mutate in (lambda row:row['metadata']['retained_source'].update(complete=False),
                       lambda row:row['metadata']['retained_source']['id'].update(role='developer'),
                       lambda row:row['metadata'].update(client_authored=True)):
            self.review(self.mutate(16,mutate))

    def test_retained_text_cannot_be_changed_even_with_valid_native_prompt(self):
        self.review(self.mutate(16,lambda row:row['payload']['content'][0].update(text='changed')),reason='changed_consumed_text')

    def test_prompt_digest_mismatch_is_review_without_text(self):
        self.review(prompt_digest='0'*64,reason='prompt_digest_mismatch')

    def test_native_text_must_be_single_plain_exact_part(self):
        for content in ([],[{'type':'image','url':'local'}],[{'type':'text','text':'part1'},{'type':'text','text':'part2'}],
                        [{'type':'text','text':'raw','text_elements':[{'start':0}]}]):
            self.review(self.mutate(17,lambda row:row['payload']['item'].update(content=content)),reason='unsupported_user_content')

    def test_invalid_consumption_times_are_review(self):
        for key,value in (('started_at_ms',True),('completed_at_ms',0),('completed_at_ms',None)):
            self.review(self.mutate(17,lambda row:row['payload'].update({key:value})),reason='invalid_consumption_time')

    def test_unknown_records_and_events_are_review(self):
        self.review(self.mutate(20,lambda row:row.update(type='future_record')),reason='unknown_record_type')
        self.review(self.mutate(21,lambda row:row['payload'].update(type='turn_aborted')),reason='abort_without_active_primary_turn')
        self.review(self.mutate(20,lambda row:row['payload'].update(type='future_response_item')),reason='unknown_response_item')

    def test_foreign_session_in_prior_turn_invalidates_full_snapshot(self):
        self.review(self.mutate(8,lambda row:row['payload'].update(thread_id=self.options()['turn_id'])),reason='foreign_session')

    def test_missing_retained_provenance_does_not_fall_back_to_native_only(self):
        self.review(self.mutate(16,lambda row:row['payload'].pop('internal_chat_message_metadata_passthrough')),
                    reason='user_response_turn_binding')

    def test_false_startup_provenance_cannot_hide_second_user(self):
        self.review(self.mutate(3,lambda row:row['payload']['internal_chat_message_metadata_passthrough'].update(
            content_item_metadata=[{'provenance':{'type':'user'}}])),reason='unsupported_startup_user_source')

    def test_earlier_completed_target_survives_later_pending_turn(self):
        value=self.result(rows=deepcopy(self.rows[:16]),index=0)
        self.assertEqual(value['state'],'consumed',value)
        self.review(rows=deepcopy(self.rows[:16]),reason='target_turn_incomplete')

    def test_no_mutation_of_supplied_rows(self):
        rows=deepcopy(self.rows);expected=deepcopy(rows)
        self.assertEqual(self.result(rows)['state'],'consumed')
        self.assertEqual(rows,expected)


if __name__=='__main__':
    unittest.main(verbosity=2)
