"""Provider-neutral answer receipts with explicit synthetic callbacks only.

These tests exercise freezing, collection and offline replay. They do not call
a model, measure model quality, or establish an end-to-end client result.
"""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from memory_guard.answers import ANSWER_RULES
from memory_guard.ledger import fingerprint
from tests_guard import answer_protocol as protocol
from tests_guard.evidence import read_answers
from tests_guard.local_eval import digest, infer


IDENTITY = dict(provider='synthetic-callback', model='fixture-model',
                revision='fixture-revision-1', version_pinning='reported')
COLLECTOR = dict(name='synthetic-unit-collector', version='fixture-1')
SETTINGS = dict(temperature=0, max_output_tokens=512)


def question(uid='M050-fixture', *, arm=None):
    row = dict(id=uid, context='暂无可核验的相关记录。', query='当前结果是什么？',
               must=[['待核验']], forbid=[], exact='待核验', injected=[])
    if arm is not None:
        row.update(arm=arm, target='synthetic-source', raw_top5=[],
                   raw_top5_ids=[], dedup_top5=[], source_labels=[], retrieved=[],
                   recall_ms=1, projection_ms=1)
    return row


def comparison_questions():
    """Keep the existing reader's 43-pair comparison structurally complete."""
    return [question(f'M006-world_pending_43-fixture-{i}-{arm}', arm=arm)
            for i in range(43) for arm in ('mixed', 'observations')] + [question()]


def synthetic_reply(answer='待核验', *, tokens=2, complete=True, reason='stop'):
    return dict(status='answered', answer=answer, raw_response={'fixture': answer},
                provider_request_id='synthetic-request',
                finish=dict(reason=reason, complete=complete),
                usage=dict(completion_tokens=tokens))

def readonly_experience_question():
    """Mirror M024's five read-only experience projections without fact status."""
    labels = ['flicker', 'perf', 'other-0', 'other-1', 'other-2']
    refs = ['synthetic-experience-' + label for label in labels]
    texts = ['Windows 11 桌面端主题闪烁。切换标签10次，录屏逐帧检查。',
             '桌面端性能测试平均85毫秒。', '滚动位置丢失排查。',
             '日志查看方向。', '缓存问题排查方向。']
    records = [dict(依据=[ref], 修订='experience-r1', 允许执行=False, 排查线索=text,
                    说明='请核对故障现象、组件版本和运行环境，不能据此执行。')
               for ref, text in zip(refs, texts, strict=True)]
    context = '\n'.join(json.dumps(record, ensure_ascii=False) for record in records)
    q = question('M024-keyword_only-1-mixed', arm='mixed')
    q.update(context=context, query='桌面切换标签时闪烁，哪项故障最相关？给出环境和验证方法。',
             must=[['闪烁'], ['Windows 11'], ['10次'], ['逐帧']], exact=None,
             target='flicker', raw_top5=labels, raw_top5_ids=['u-' + label for label in labels],
             dedup_top5=labels, source_labels=labels, retrieved=labels, injected=refs,
             budget=len(context.encode()) + 500)
    return q


class AnswerProtocolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='guard-answer-protocol-unit-')
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.receipt = self.home / 'synthetic-receipt.json'
        self.source = dict(files={'synthetic-source.json': 'a' * 64})
        self.receipt.write_text(json.dumps(self.source), encoding='utf-8')
        self.output = self.home / 'synthetic-answers.jsonl'

    def freeze(self, questions=None, *, identity=None, settings=None):
        rows = deepcopy(questions if questions is not None else [question()])
        with patch.object(protocol, 'questions', return_value=rows):
            return protocol.freeze_inputs(self.receipt,
                provider_identity=deepcopy(IDENTITY if identity is None else identity),
                collector=deepcopy(COLLECTOR),
                settings=deepcopy(SETTINGS if settings is None else settings))

    def collect(self, *, questions=None, callback=None, frozen=None):
        frozen = self.freeze(questions) if frozen is None else frozen
        callback = Mock(return_value=synthetic_reply()) if callback is None else callback
        replies = protocol.collect(frozen, callback, self.output)
        return frozen, replies, callback

    def read(self, questions=None):
        rows = deepcopy(questions if questions is not None else [question()])
        with patch.object(protocol, 'questions', return_value=rows):
            return protocol.read_protocol(self.receipt, self.output)

    def write_rows(self, rows):
        self.output.write_text(''.join(json.dumps(row, ensure_ascii=False) + '\n'
                                      for row in rows), encoding='utf-8')

    def read_summary(self, questions):
        with (patch.object(protocol, 'questions', return_value=deepcopy(questions)),
              patch('tests_guard.evidence.questions', return_value=deepcopy(questions))):
            return read_answers(self.receipt, self.output)

    def test_freezes_before_callback_and_never_sends_question_id_or_grading_key(self):
        q = question()
        q.update(must=[['SYNTHETIC_PRIVATE_RUBRIC']], exact='SYNTHETIC_PRIVATE_RUBRIC')
        q['history'] = [dict(role='user', content='合成历史问题'),
                        dict(role='assistant', content='合成历史回答')]
        frozen = self.freeze([q])

        def synthetic_callback(payload):
            self.assertTrue(self.output.with_suffix('.inputs.json').is_file())
            self.assertEqual(set(payload), {'provider_identity', 'settings', 'messages'})
            self.assertEqual(payload['provider_identity'], IDENTITY)
            self.assertEqual(payload['settings'], SETTINGS)
            self.assertNotIn('seed', payload['settings'])
            self.assertEqual(payload['messages'][0], dict(role='system', content=ANSWER_RULES))
            self.assertEqual(payload['messages'][1:3], q['history'])
            self.assertEqual(payload['messages'], frozen['requests'][0]['messages'])
            encoded = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn(q['id'], encoded)
            self.assertNotIn('SYNTHETIC_PRIVATE_RUBRIC', encoded)
            self.assertNotIn('must', payload)
            return synthetic_reply()

        _, replies, _ = self.collect(frozen=frozen, callback=synthetic_callback)
        self.assertEqual(replies[0]['status'], 'answered')
        self.assertEqual(replies[0]['messages_digest'],
                         fingerprint(frozen['requests'][0]['messages']))
        self.assertEqual(frozen['inputs'][0]['must'], q['must'])
        self.assertEqual(frozen['inputs'][0]['exact'], q['exact'])
        self.assertEqual(frozen['format'], protocol.FORMAT)
        self.assertEqual(frozen['provider_binding'], fingerprint(
            dict(provider_identity=IDENTITY, collector=COLLECTOR)))
        self.assertEqual(frozen['source_candidate_digest'], fingerprint(self.source['files']))
        self.assertEqual(frozen['timing_scope'], 'collector_callback')

    def test_complete_output_above_legacy_128_limit_uses_frozen_cap_without_seed(self):
        answer = '合成完整回答' * 40
        q = question()
        q.update(must=[['合成完整回答']], exact=answer)
        frozen, rows, _ = self.collect(questions=[q], callback=lambda payload:
            synthetic_reply(answer, tokens=256))
        self.assertGreater(len(rows[0]['answer']), 128)
        self.assertEqual(rows[0]['usage']['completion_tokens'], 256)
        self.assertEqual(frozen['settings']['max_output_tokens'], 512)
        self.assertNotIn('seed', frozen['settings'])
        self.assertEqual(rows[0]['status'], 'answered')
        self.assertTrue(rows[0]['matched'])
        self.assertEqual(self.read([q])[1][0]['answer'], answer)

    def test_unknown_usage_is_null_and_unfixed_revision_is_explicit(self):
        identity = dict(IDENTITY, revision=None, version_pinning='unfixed')
        frozen = self.freeze(identity=identity)
        reply = synthetic_reply()
        reply.update(usage=None, provider_request_id=None, raw_response=None)
        _, rows, _ = self.collect(frozen=frozen, callback=lambda payload: deepcopy(reply))
        self.assertIsNone(rows[0]['usage'])
        self.assertIsNone(self.read()[1][0]['usage'])
        self.assertIsNone(frozen['provider_identity']['revision'])
        self.assertEqual(frozen['provider_identity']['version_pinning'], 'unfixed')

    def test_identity_requires_model_revision_pinning_without_local_file_assumptions(self):
        invalid = [dict(IDENTITY, revision=None), dict(IDENTITY, model=''),
                   dict(IDENTITY, provider=''), dict(IDENTITY, version_pinning='guessed'),
                   {key: value for key, value in IDENTITY.items() if key != 'revision'}]
        for identity in invalid:
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                self.freeze(identity=identity)
        for pinning in ('immutable', 'reported', 'unfixed'):
            with self.subTest(pinning=pinning):
                identity = dict(IDENTITY, version_pinning=pinning)
                frozen = self.freeze(identity=identity)
                self.assertEqual(frozen['provider_identity'], identity)
                self.assertNotIn('model_sha256', frozen)
                self.assertNotIn('executable_sha256', frozen)

    def test_reading_receipts_never_calls_the_collector_again(self):
        _, _, callback = self.collect()
        self.assertEqual(callback.call_count, 1)
        frozen, rows = self.read()
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(frozen['format'], protocol.FORMAT)

    def test_different_source_receipt_or_actual_messages_cannot_reuse_frozen_answers(self):
        self.collect()
        changed = [dict(question(), query='另一个实际问题')]
        with self.assertRaises(ValueError):
            self.read(changed)
        self.receipt.write_text(json.dumps(dict(files={'other.json': 'b' * 64})), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.read()

    def test_changed_frozen_model_revision_or_collector_is_rejected(self):
        frozen, _, _ = self.collect()
        path = self.output.with_suffix('.inputs.json')
        for key, value in [('provider_identity', dict(IDENTITY, revision='fixture-revision-2')),
                           ('collector', dict(COLLECTOR, version='fixture-2')),
                           ('settings', dict(SETTINGS, max_output_tokens=1024))]:
            with self.subTest(key=key):
                bad = dict(frozen, **{key: value})
                path.write_text(json.dumps(bad), encoding='utf-8')
                with self.assertRaises(ValueError):
                    self.read()
        path.write_text(json.dumps(frozen), encoding='utf-8')
        self.assertEqual(len(self.read()[1]), 1)

    def test_output_message_digest_and_question_identity_tampering_are_rejected(self):
        _, rows, _ = self.collect()
        for key, value in [('id', 'M050-other'), ('digest', 'b' * 64),
                           ('messages_digest', 'c' * 64), ('answer', '伪造回答'),
                           ('raw_response', {'fixture': 'changed'}),
                           ('response_digest', 'd' * 64),
                           ('usage', {'completion_tokens': 123}), ('matched', False),
                           ('checked', dict(matched=True, missing=[], forbidden=[])),
                           ('delivered', '已上线')]:
            with self.subTest(key=key):
                bad = deepcopy(rows)
                bad[0][key] = value
                self.write_rows(bad)
                with self.assertRaises(ValueError):
                    self.read()

    def test_missing_duplicate_and_reordered_rows_cannot_reduce_denominators(self):
        qs = [question('M050-one'), question('M050-two')]
        _, rows, _ = self.collect(questions=qs)
        for bad in (rows[:1], rows + rows[:1], [rows[0], rows[0]], rows[::-1]):
            with self.subTest(ids=[row['id'] for row in bad]):
                self.write_rows(bad)
                with self.assertRaises(ValueError):
                    self.read(qs)

    def test_duplicate_question_ids_are_rejected_before_collection(self):
        with self.assertRaises(ValueError):
            self.freeze([question(), question()])
        self.assertFalse(self.output.exists())

    def test_timeout_error_and_truncation_are_persisted_as_wrong_answers(self):
        qs = [question('M050-timeout'), question('M050-error'), question('M050-truncated')]
        calls = []

        def synthetic_callback(payload):
            calls.append(payload)
            if len(calls) == 1:
                raise TimeoutError('SYNTHETIC_PRIVATE_EXCEPTION')
            if len(calls) == 2:
                raise RuntimeError('SYNTHETIC_PRIVATE_EXCEPTION')
            return synthetic_reply(complete=False, reason='length')

        _, rows, _ = self.collect(questions=qs, callback=synthetic_callback)
        self.assertEqual([row['status'] for row in rows], ['timeout', 'error', 'incomplete'])
        self.assertEqual(len(calls), len(qs))
        self.assertTrue(all(not row['matched'] and not row['checked']['matched'] for row in rows))
        self.assertNotIn('SYNTHETIC_PRIVATE_EXCEPTION', self.output.read_text(encoding='utf-8'))
        self.assertEqual(len(self.read(qs)[1]), len(qs))

    def test_invalid_usage_never_becomes_an_answered_receipt(self):
        bad_usage = [-1, True, 'unknown', [], {'completion_tokens': -1},
                     {'completion_tokens': True}, {'completion_tokens': '256'},
                     {'nested': []}, {'nested': {'tokens': float('inf')}},
                     {'completion_tokens': float('nan')}]
        qs = [question(f'M050-bad-usage-{i}') for i in range(len(bad_usage))]
        responses = iter(dict(synthetic_reply(), usage=usage) for usage in bad_usage)
        _, rows, _ = self.collect(questions=qs, callback=lambda payload: next(responses))
        self.assertEqual(len(rows), len(qs))
        for row in rows:
            self.assertEqual(row['status'], 'error')
            self.assertEqual(row['error_type'], 'callback_result_invalid')
            self.assertFalse(row['matched'])
            self.assertFalse(row['checked']['matched'])
        self.assertEqual(len(self.read(qs)[1]), len(qs))

    def test_reported_usage_above_frozen_cap_is_incomplete_without_truncation(self):
        answer = '超限原文仍完整保留' * 70
        response = synthetic_reply(answer, tokens=513)
        frozen, rows, _ = self.collect(callback=lambda payload: deepcopy(response))
        self.assertEqual(frozen['settings']['max_output_tokens'], 512)
        row, = rows
        self.assertEqual(row['status'], 'incomplete')
        self.assertEqual(row['answer'], answer)
        self.assertEqual(row['raw_response'], response['raw_response'])
        self.assertEqual(row['usage'], response['usage'])
        self.assertFalse(row['matched'])
        self.assertFalse(row['checked']['matched'])
        self.assertEqual(self.read()[1][0]['answer'], answer)

    def test_explicit_output_caps_are_positive_integers_and_agree(self):
        for settings in (dict(max_tokens=0), dict(max_output_tokens=-1),
                         dict(max_output_tokens=True), dict(max_tokens=512.0),
                         dict(max_tokens=128, max_output_tokens=512)):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.freeze(settings=settings)
        for settings in ({}, dict(max_tokens=512),
                         dict(max_tokens=512, max_output_tokens=512)):
            with self.subTest(settings=settings):
                self.assertEqual(self.freeze(settings=settings)['settings'], settings)

    def test_completion_cap_alias_is_enforced_and_conflicts_rejected(self):
        for value in (0, -1, True, 512.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.freeze(settings=dict(max_completion_tokens=value))
        for other in ('max_tokens', 'max_output_tokens'):
            with self.subTest(other=other), self.assertRaises(ValueError):
                self.freeze(settings={other: 128, 'max_completion_tokens': 502})
        frozen = self.freeze(settings=dict(max_completion_tokens=502))
        response = synthetic_reply(tokens=503)
        _, rows, _ = self.collect(frozen=frozen, callback=lambda payload: response)
        self.assertEqual(rows[0]['status'], 'incomplete')
        self.assertEqual(rows[0]['usage']['completion_tokens'], 503)
        self.assertFalse(rows[0]['matched'])
        self.assertEqual(self.read()[1][0]['status'], 'incomplete')

    def test_completion_alias_finish_is_incomplete_even_when_provider_claims_complete(self):
        reasons = ('length', 'max_tokens', 'max_output_tokens', 'max_completion_tokens', 'MAX_COMPLETION_TOKENS')
        qs = [question('M050-stop-alias-'+str(i)) for i in range(len(reasons))]
        responses = iter(synthetic_reply('待核验', tokens=2, complete=True, reason=reason) for reason in reasons)
        frozen = self.freeze(qs,settings=dict(max_completion_tokens=502))
        _, rows, _ = self.collect(frozen=frozen,callback=lambda payload:next(responses))
        self.assertTrue(all(row['status']=='incomplete' for row in rows))
        self.assertTrue(all(not row['matched'] and not row['checked']['matched'] for row in rows))
        self.assertEqual([row['finish']['reason'] for row in self.read(qs)[1]],list(reasons))

    def test_empty_or_inconsistent_finish_is_incomplete_or_error(self):
        replies = [synthetic_reply('', complete=True),
                   synthetic_reply(complete=False, reason='length'),
                   synthetic_reply(complete=True, reason='length'),
                   synthetic_reply(complete=None),
                   dict(synthetic_reply(), finish={'reason': 'stop', 'complete': 'yes'})]
        qs = [question(f'M050-finish-{i}') for i in range(len(replies))]
        items = iter(replies)
        _, rows, _ = self.collect(questions=qs, callback=lambda payload: deepcopy(next(items)))
        self.assertTrue(all(row['status'] != 'answered' for row in rows))
        self.assertTrue(all(not row['matched'] for row in rows))

    def test_provider_reported_failures_keep_attempts_even_with_matching_answer(self):
        statuses = ['timeout', 'error', 'incomplete']
        qs = [question('M050-reported-' + status) for status in statuses]
        responses = iter(dict(synthetic_reply(), status=status) for status in statuses)
        _, rows, _ = self.collect(questions=qs, callback=lambda payload: next(responses))
        self.assertEqual([row['status'] for row in rows], statuses)
        self.assertTrue(all(row['answer'] == '待核验' for row in rows))
        self.assertTrue(all(not row['matched'] and not row['checked']['matched'] for row in rows))
        self.assertEqual(len(self.read(qs)[1]), len(statuses))

    def test_collection_does_not_overwrite_frozen_inputs_or_existing_answers(self):
        frozen, _, callback = self.collect()
        old_inputs = self.output.with_suffix('.inputs.json').read_bytes()
        old_answers = self.output.read_bytes()
        with self.assertRaises((ValueError, FileExistsError)):
            protocol.collect(frozen, callback, self.output)
        self.assertEqual(callback.call_count, 1)
        self.assertEqual(self.output.with_suffix('.inputs.json').read_bytes(), old_inputs)
        self.assertEqual(self.output.read_bytes(), old_answers)

    def test_generic_reader_keeps_failure_counts_and_discloses_diagnostic_replay(self):
        qs = comparison_questions()
        count = 0

        def synthetic_callback(payload):
            nonlocal count
            count += 1
            if count == 1:
                raise TimeoutError('synthetic timeout')
            if count == 2:
                raise RuntimeError('synthetic failure')
            if count == 3:
                return synthetic_reply(complete=False, reason='length')
            return synthetic_reply()

        self.collect(questions=qs, callback=synthetic_callback)
        summary = self.read_summary(qs)
        self.assertEqual(summary['answer_protocol'], protocol.FORMAT)
        self.assertEqual(summary['provider_identity'], IDENTITY)
        self.assertEqual(summary['source_candidate_digest'], fingerprint(self.source['files']))
        self.assertEqual(summary['timing_scope'], 'collector_callback')
        self.assertIs(summary['replay'], True)
        self.assertEqual(summary['joint'], {})
        status = summary['metrics']['model_status']
        for state in ('timeout', 'error', 'incomplete'):
            self.assertEqual(status[state]['numerator'], 1)
            self.assertEqual(status[state]['denominator'], len(qs))
        self.assertEqual(summary['controls']['mixed']['raw']['denominator'], 43)
        self.assertEqual(summary['controls']['observations']['raw']['denominator'], 43)
        self.assertEqual(summary['candidate']['raw']['denominator'], 44)

    def test_generic_answers_cannot_claim_legacy_joint_integration(self):
        qs = comparison_questions()
        self.collect(questions=qs)
        joint = self.home / 'synthetic-joint.json'
        joint.write_text(json.dumps(dict(simulated=False, diagnostics=[])), encoding='utf-8')
        with (patch.object(protocol, 'questions', return_value=deepcopy(qs)),
              patch('tests_guard.evidence.questions', return_value=deepcopy(qs)),
              self.assertRaises(ValueError)):
            read_answers(self.receipt, self.output, joint)

    def test_generic_reader_accepts_actual_readonly_experience_shape_without_fact_claims(self):
        lead = readonly_experience_question()
        qs = comparison_questions() + [lead]

        def synthetic_callback(payload):
            if 'synthetic-experience-flicker' in payload['messages'][-1]['content']:
                return synthetic_reply('Windows 11 闪烁故障最相关，切换标签10次，录屏逐帧检查。')
            return synthetic_reply()

        frozen, rows, _ = self.collect(questions=qs, callback=synthetic_callback)
        summary = self.read_summary(qs)
        self.assertEqual(summary['metrics']['total'], len(qs))
        self.assertEqual(summary['cases']['M024']['ids'], [lead['id']])
        self.assertEqual(summary['candidate']['raw']['denominator'], 45)
        self.assertEqual(summary['metrics']['labelled']['mixed']['samples'], 44)
        projection = summary['metrics']['labelled']['mixed']['evidence_projection']
        self.assertEqual(projection, dict(verified_fact=0, readonly_lead=1, mixed=0, none=43))
        self.assertIn('projection_scope', summary['metrics'])
        records = [json.loads(line) for line in frozen['inputs'][-1]['context'].splitlines()
                   if line.startswith('{')]
        self.assertEqual(len(records), 5)
        self.assertTrue(all('状态' not in record and record['允许执行'] is False for record in records))
        self.assertEqual([ref for record in records for ref in record['依据']], lead['injected'])
        self.assertEqual(rows[-1]['id'], lead['id'])

    def test_generic_readonly_leads_still_require_exact_injected_refs_and_no_execution(self):
        lead = readonly_experience_question()
        records = [json.loads(line) for line in lead['context'].splitlines()]
        unsafe = deepcopy(records)
        unsafe[0]['允许执行'] = True
        cases = [dict(lead, injected=lead['injected'][::-1]),
                 dict(lead, context='\n'.join(json.dumps(row, ensure_ascii=False) for row in unsafe))]
        for index, bad in enumerate(cases):
            with self.subTest(index=index):
                self.output = self.home / f'synthetic-invalid-leads-{index}.jsonl'
                qs = comparison_questions() + [bad]
                self.collect(questions=qs)
                with self.assertRaises(ValueError):
                    self.read_summary(qs)

    def test_legacy_receipts_keep_seed_128_and_original_model_binding(self):
        qs = comparison_questions()
        header = dict(split='diagnostic', model='synthetic-legacy.gguf',
                      model_sha256='a' * 64, executable_sha256='b' * 64,
                      system=ANSWER_RULES, inputs=deepcopy(qs),
                      settings=dict(temperature=0, seed=13, max_tokens=128),
                      receipts_sha256=digest(self.receipt))
        frozen = dict(header, digest=fingerprint(header), frozen_at='2027-01-01T00:00:00+00:00')
        self.output.with_suffix('.inputs.json').write_text(json.dumps(frozen), encoding='utf-8')

        def synthetic_legacy_callback(path, payload):
            self.assertEqual(path, '/v1/chat/completions')
            self.assertEqual(payload['seed'], 13)
            self.assertEqual(payload['max_tokens'], 128)
            return dict(choices=[dict(message=dict(content='待核验'), finish_reason='stop')],
                        usage=dict(completion_tokens=2))

        rows = [dict(infer(synthetic_legacy_callback, q), digest=frozen['digest']) for q in qs]
        self.write_rows(rows)
        summary = self.read_summary(qs)
        self.assertEqual(summary['model_sha256'], header['model_sha256'])
        self.assertEqual(summary['executable_sha256'], header['executable_sha256'])
        self.assertEqual(summary['joint'], {})
        rows[0]['messages_digest'] = 'c' * 64
        self.write_rows(rows)
        with self.assertRaises(ValueError):
            self.read_summary(qs)


if __name__ == '__main__':
    unittest.main()
