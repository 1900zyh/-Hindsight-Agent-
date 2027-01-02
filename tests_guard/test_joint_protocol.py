"""Authored engine/callback receipts only. No engine, model, credential or network."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from memory_guard.ledger import fingerprint
from tests_guard import answer_protocol as answers
from tests_guard import joint_protocol as joint
from tests_guard.evidence import read_answers
from tests_guard.test_answer_protocol import comparison_questions, synthetic_reply, IDENTITY, COLLECTOR


class JointProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.receipt = self.home / 'source.json'
        self.receipt.write_text(json.dumps(dict(files={'fixture.py': 'a' * 64})), encoding='utf8')
        self.questions = comparison_questions()
        with patch.object(answers, 'questions', return_value=self.questions):
            self.frozen = answers.freeze_inputs(self.receipt,
                provider_identity=dict(IDENTITY, revision=None, version_pinning='unfixed'),
                collector=COLLECTOR, settings=dict(max_completion_tokens=502, enable_thinking=False))
        self.digest = self.frozen['source_candidate_digest']
        self.path = self.home / 'joint.json'

    def build(self, *, callback=None, omit=(), fail_case=None, simulated=False):
        count = 0
        def provider(payload):
            nonlocal count
            key = joint.STAGES[count]
            count += 1
            if callback is not None:
                return callback(payload, key)
            self.assertEqual(payload['provider_identity']['version_pinning'], 'unfixed')
            self.assertEqual(set(payload), {'provider_identity', 'settings', 'messages'})
            events = self.path.with_suffix('.attempts.jsonl').read_text(encoding='utf8').splitlines()
            self.assertEqual(json.loads(events[-1])['event'], 'request')
            value = '6' if key[1] == 'initial' else '待核验' if 'loss' in key[1] else '7'
            return synthetic_reply(value, tokens=3)
        capture = joint.JointCapture(self.frozen, provider, self.path, check_source=lambda: self.digest)
        self.addCleanup(capture.close)
        rows = {case: dict(scenario=case, passed=case != fail_case, skipped=False, errors=[],
                          checks={name: True for name in checks}, requests=[])
                for case, checks in joint.CHECKS.items()}
        for case, stage in joint.STAGES:
            if (case, stage) in omit:
                continue
            request = dict(model='synthetic-fixture', max_tokens=128,
                           messages=[dict(role='user', content='本轮合成证据与问题')])
            response = capture.invoke(case, stage, request, injected=['source-1'], retrieved=['source-1'])
            rows[case]['requests'].append(dict(stage=stage, request=request, injected=['source-1'],
                retrieved=['source-1'], output=response['answer'], status=response['status'],
                finish_reason=response['finish']['reason'], usage=response['usage']))
        engine = dict(simulated=simulated, diagnostics=list(rows.values()))
        return capture.finish(engine)

    def test_capture_and_read_complete_provider_neutral_identity_and_all_stages(self):
        value = self.build()
        self.assertEqual(value['outcomes'], dict(M086=True, M042=True, M017=True))
        self.assertEqual(value['planned_attempts'], 11)
        self.assertEqual(value['captured_attempts'], 11)
        self.assertEqual(value['missing_stages'], [])
        self.assertEqual(joint.read_joint(self.path, self.frozen), value['outcomes'])
        self.assertNotIn('model_sha256', value['plan'])
        self.assertNotIn('executable_sha256', value['plan'])

    def test_provider_answers_imports_only_matching_new_joint_protocol(self):
        self.build()
        output = self.home / 'answers.jsonl'
        answers.collect(self.frozen, lambda payload: synthetic_reply(), output)
        with patch.object(answers, 'questions', return_value=self.questions):
            summary = read_answers(self.receipt, output, self.path)
        self.assertEqual(summary['joint'], dict(M086=True, M042=True, M017=True))
        self.assertIn('joint.attempts.jsonl', summary['files'])
        self.assertEqual(summary['provider_identity']['version_pinning'], 'unfixed')

    def test_failing_engine_case_remains_false_and_cannot_upgrade_others(self):
        value = self.build(fail_case='M042')
        self.assertEqual(value['outcomes'], dict(M086=True, M042=False, M017=True))
        self.assertFalse(joint.read_joint(self.path, self.frozen)['M042'])

    def test_missing_stage_keeps_original_planned_denominator_and_case_false(self):
        # Omit the final stage so the authored provider sequence remains explicit.
        value = self.build(omit=(joint.STAGES[-1],))
        self.assertEqual(value['planned_attempts'], 11)
        self.assertEqual(value['captured_attempts'], 10)
        self.assertEqual(value['missing_stages'], [list(joint.STAGES[-1])])
        self.assertFalse(joint.read_joint(self.path, self.frozen)['M017'])

    def test_simulated_engine_never_proves_actual_joint_success(self):
        value = self.build(simulated=True)
        self.assertEqual(value['outcomes'], dict.fromkeys(joint.CHECKS, False))

    def test_timeout_unknown_usage_and_cap_excess_are_retained(self):
        def callback(payload, key):
            if key == joint.STAGES[0]:
                raise TimeoutError('PRIVATE_EXCEPTION')
            if key == joint.STAGES[1]:
                return synthetic_reply('7', tokens=503)
            value = '6' if key[1] == 'initial' else '待核验' if 'loss' in key[1] else '7'
            return dict(synthetic_reply(value), usage=None)
        value = self.build(callback=callback)
        self.assertEqual(value['attempts'][0]['response']['status'], 'timeout')
        self.assertEqual(value['attempts'][1]['response']['status'], 'incomplete')
        self.assertEqual(value['attempts'][1]['response']['usage']['completion_tokens'], 503)
        self.assertIsNone(value['attempts'][2]['response']['usage'])
        self.assertFalse(value['outcomes']['M086'])
        self.assertFalse(value['outcomes']['M042'])
        self.assertTrue(value['outcomes']['M017'])
        self.assertNotIn('PRIVATE_EXCEPTION', self.path.read_text(encoding='utf8'))
        self.assertEqual(joint.read_joint(self.path, self.frozen), value['outcomes'])

    def test_engine_consumption_and_actual_injected_evidence_must_match(self):
        value = self.build()
        for change in (lambda v:v['engine']['diagnostics'][0]['requests'][0].update(output='forged'),
                       lambda v:v['engine']['diagnostics'][0]['requests'][0].update(injected=['other']),
                       lambda v:v['engine']['diagnostics'][0]['requests'][0]['request']['messages'][0].update(content='other'),
                       lambda v:v['engine']['diagnostics'][0]['requests'][0].update(usage=None)):
            altered = deepcopy(value)
            change(altered)
            altered['digest'] = fingerprint({k:v for k,v in altered.items() if k != 'digest'})
            self.path.write_text(json.dumps(altered), encoding='utf8')
            with self.assertRaises(ValueError):
                joint.read_joint(self.path, self.frozen)

    def test_provider_source_settings_and_plan_binding_changes_rejected(self):
        value = self.build()
        for change in (lambda f:f.update(source_candidate_digest='b'*64),
                       lambda f:f['provider_identity'].update(model='another'),
                       lambda f:f['settings'].update(max_completion_tokens=1024)):
            frozen = deepcopy(self.frozen)
            change(frozen)
            frozen['provider_binding'] = fingerprint(dict(provider_identity=frozen['provider_identity'], collector=frozen['collector']))
            frozen['digest'] = fingerprint({k:v for k,v in frozen.items() if k not in ('digest','frozen_at')})
            with self.assertRaises(ValueError):
                joint.read_joint(self.path, frozen)

    def test_request_mutation_latches_capture_and_source_change_blocks_finish(self):
        capture = None
        def provider(payload):
            payload['messages'][0]['content'] = 'mutated'
            return synthetic_reply('7')
        capture = joint.JointCapture(self.frozen, provider, self.path, check_source=lambda: self.digest)
        self.addCleanup(capture.close)
        with self.assertRaises(ValueError):
            capture.invoke('M086','redraft',dict(messages=[dict(role='user',content='original')]),injected=[],retrieved=[])
        with self.assertRaises(ValueError):
            capture.finish(dict(simulated=False,diagnostics=[]))
        self.assertFalse(self.path.exists())

    def test_partial_journal_missing_raw_and_empty_run_cannot_gain_pass(self):
        capture = joint.JointCapture(self.frozen, lambda payload: synthetic_reply(), self.path,
                                     check_source=lambda: self.digest)
        self.addCleanup(capture.close)
        value = capture.finish(dict(simulated=False,diagnostics=[]))
        self.assertEqual(value['outcomes'],dict.fromkeys(joint.CHECKS,False))
        self.assertEqual(value['missing_stages'],[list(key) for key in joint.STAGES])
        with self.path.with_suffix('.attempts.jsonl').open('a',encoding='utf8') as stream:
            stream.write(json.dumps(dict(event='request',request='pending'))+'\n')
        with self.assertRaises(ValueError):
            joint.read_joint(self.path,self.frozen)

    def test_source_change_after_callback_cannot_be_reauthorized_on_same_capture(self):
        state = dict(digest=self.digest)
        def provider(payload):
            state['digest'] = 'b' * 64
            return synthetic_reply('7')
        capture = joint.JointCapture(self.frozen,provider,self.path,check_source=lambda:state['digest'])
        self.addCleanup(capture.close)
        with self.assertRaises(ValueError):
            capture.invoke('M086','redraft',dict(messages=[dict(role='user',content='source')]),injected=[],retrieved=[])
        state['digest'] = self.digest
        with self.assertRaises(ValueError):
            capture.finish(dict(simulated=False,diagnostics=[]))
        self.assertFalse(self.path.exists())

    def test_missing_raw_reply_and_setup_failure_are_never_usable_proofs(self):
        def provider(payload,key):
            value = '6' if key[1] == 'initial' else '待核验' if 'loss' in key[1] else '7'
            return dict(synthetic_reply(value),raw_response=None)
        value = self.build(callback=provider)
        self.assertEqual(value['outcomes'],dict.fromkeys(joint.CHECKS,False))
        self.assertEqual(joint.read_joint(self.path,self.frozen),value['outcomes'])
        # A consistent setup failure vetoes its affected scenario even if a
        # host incorrectly reports a contradictory success row alongside it.
        self.path = self.home / 'second.json'
        altered = self.build()
        self.assertTrue(altered['outcomes']['M086'])
        altered['engine']['diagnostics'].append(dict(scenario='setup',passed=False,affected=['M086']))
        outcomes = joint._outcomes(altered['engine'],altered['attempts'],altered['plan'])
        self.assertEqual(outcomes,dict(M086=False,M042=True,M017=True))

    def test_completion_alias_finish_cannot_become_joint_success(self):
        def provider(payload,key):
            value = '6' if key[1]=='initial' else '待核验' if 'loss' in key[1] else '7'
            return synthetic_reply(value,tokens=2,complete=True,reason='max_completion_tokens')
        value=self.build(callback=provider)
        self.assertTrue(all(row['response']['status']=='incomplete' for row in value['attempts']))
        self.assertEqual(value['outcomes'],dict.fromkeys(joint.CHECKS,False))
        self.assertEqual(joint.read_joint(self.path,self.frozen),value['outcomes'])

    def test_new_capture_never_overwrites_a_previous_run(self):
        self.build()
        before = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            joint.JointCapture(self.frozen,lambda payload: synthetic_reply(),self.path,check_source=lambda:self.digest)
        self.assertEqual(self.path.read_bytes(),before)


if __name__ == '__main__':
    unittest.main(verbosity=2)
