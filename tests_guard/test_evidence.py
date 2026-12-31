"""Missing stages, stale evidence and negative controls never pass by association."""
import unittest
from tests_guard.evidence import evaluate_case, _check_reply
from memory_guard.ledger import fingerprint


class ReceiptTests(unittest.TestCase):
    def check(self, *, name='sample', groups=None, answers=None, reviews=None, **options):
        row = dict(answer=True, requires=['python'], tests={'python': [1]}, **options)
        evaluate_case(name, row, groups or {}, answers or {}, reviews or {})
        return row['result']

    def test_missing_provider_or_specific_suite(self):
        self.assertEqual(self.check(), '受阻')
        batch = dict(ids=['q'], raw_misses=[], misses=[])
        self.assertEqual(self.check(answers={'cases': {'sample': batch}}, joint=True), '受阻')
        self.assertEqual(self.check(answers={'cases': {'sample': batch}, 'joint': {'sample': False}}, joint=True), '未通过')

    def test_review_cannot_apply_to_a_different_answer(self):
        batch = dict(ids=['q'], raw_misses=['q'], misses=['q'], answer_digests={'q': 'answer-hash'})
        answers = {'cases': {'sample': batch}}
        review = {'q': dict(reason='Same cited identifier and platform', digest='other')}
        self.assertEqual(self.check(answers=answers, reviews=review), '未通过')
        review['q']['digest'] = 'answer-hash'
        self.assertEqual(self.check(answers=answers, reviews=review), '通过')
        self.assertEqual(batch['misses'], ['q'])

    def test_negative_controls_stop_even_with_clean_prevention_case(self):
        row = dict(answer=False, tests={'pg_erasure': [1, 2, 3]}, requires=['pg_erasure'])
        groups = dict(pg_erasure=dict(diagnostics=[dict(policy=k, stop=bool(n), onlineMarkerAbsent=not n,
                                                          after=dict(traces=n)) for k, n in (
            ('full_trace_default', 3), ('full_trace_delete_linked', 2), ('metadata_from_ingestion', 0))]))
        evaluate_case('M099', row, groups, {}, {})
        self.assertEqual(row['result'], '未通过')
        self.assertIn('3 条', row['gap'])

    def test_changed_messages_and_stale_score_rejected(self):
        prompt = dict(id='query', context='暂无可核验的相关记录。', query='只答结果', must=[['待核验']], forbid=[])
        result = dict(id='query', digest='key', messages_digest='changed', status='answered',
                      answer='待核验', delivered='待核验', usage={'completion_tokens': 2},
                      checked=dict(matched=True, missing=[], forbidden=[]), matched=True, missing=[], forbidden=[])
        frozen = dict(digest='key', system='evidence only')
        with self.assertRaisesRegex(ValueError, 'mismatch'):
            _check_reply(prompt, result, frozen)
        result['messages_digest'] = fingerprint([dict(role='system', content=frozen['system']),
            dict(role='user', content='本轮记录\n' + prompt['context'] + '\n问题\n' + prompt['query'])])
        self.assertTrue(_check_reply(prompt, result, frozen)['matched'])
        result['answer'] = '已上线'
        with self.assertRaisesRegex(ValueError, 'score changed'):
            _check_reply(prompt, result, frozen)

    def test_repeated_history_visit_cannot_prove_two_projects(self):
        from tests_guard.evidence import _browser_history
        visits = [dict(bank=b, seen=[b], reads=[b], frames=10, mutations=1, mismatches=[]) for b in 'AB']
        check = dict(banks=['A', 'B'], browserHistory=visits, reads=list('ABABA'), seen=list('ABABA'),
                     frames=80, mutations=12, mismatches=[])
        self.assertTrue(_browser_history(check))
        for change in (dict(browserHistory=visits[:1] * 2), dict(frames=0), dict(mismatches=['frame']),
                       dict(reads=list('ABAAA')), dict(browserHistory=[visits[0], dict(visits[1], reads=['A'])])):
            self.assertFalse(_browser_history(dict(check, **change)))
