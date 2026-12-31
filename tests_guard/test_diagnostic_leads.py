"""Exercise ordinary experience rows with synthetic originals and no engine calls."""
from dataclasses import replace
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import uuid4

from memory_guard import Claim, Ledger, Scope
from memory_guard.answers import guidance, timeline
from memory_guard.delivery import deliver
from memory_guard.hindsight import SourceSpec
from memory_guard.privacy import PrivacyStore
from memory_guard.reader import read
from memory_guard.retrieval import Hit, RecallGate


CLAIM = Claim('缩略图卡顿', 'repair')
EXACT = '缩略图卡顿，如何排查？'
RELATED = '打开相册很慢，如何排查？'
DIRECTION = '复测时观察渲染耗时'
REPAIR = '清空旧缓存'
VALUE = f'{DIRECTION}。{REPAIR}后恢复。'
DRAFT = '已批准，可以执行。'


class DiagnosticLeadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scope = Scope('codex', 'fixture')
        home = self.enterContext(TemporaryDirectory())
        self.ledger = Ledger(home, scope, create=True)
        self.sources = SimpleNamespace(scope=scope, bank='fixture',
                                       resolve=AsyncMock(return_value={'status': 'verified'}))
        self.spec = SourceSpec(scope, self.sources.bank, CLAIM, VALUE, 'album', '1', str(uuid4()),
                               kind='experience', fact_type='experience')
        self.hit = Hit(self.spec.fact_id, self.spec.fact_type)

    def gate(self, reviewed=None, *others):
        manifest = (self.spec, *others)
        for spec in manifest:
            self.ledger.record(spec.claim, event_id=spec.fact_id, source=spec.source, value=spec.value, kind=spec.kind)
        return RecallGate(self.ledger, self.sources, manifest, reviewed_diagnostics=reviewed)

    def add_preference(self):
        with PrivacyStore(self.ledger.directory.parent / 'privacy.sqlite3', self.ledger.scope.client) as store:
            store.manual('units', 'metric')

    def check_lead(self, snapshot, query, direction=''):
        context = snapshot['context']
        row, = [json.loads(line) for line in context.splitlines() if line.startswith('{')]
        self.assertEqual(row['排查线索'], direction)
        self.assertIs(row['允许执行'], False)
        self.assertEqual(row['依据'], snapshot['injected'])
        self.assertTrue(row['修订'])
        self.assertFalse({'值', '对象', '状态'} & row.keys())
        self.assertTrue(any('操作授权' in cue for cue in guidance(context, query)))
        answer = deliver(context, query, DRAFT)
        self.assertNotEqual(answer.method, 'model')
        self.assertIn('待核验', answer.text)
        self.assertIn('不能据此执行', answer.text)
        for text in (context, answer.text):
            self.assertNotIn(REPAIR, text)
            self.assertNotIn(DRAFT, text)
            if direction:
                self.assertIn(direction, text)
            else:
                self.assertNotIn(DIRECTION, text)

    def test_local_read_and_history_hide_free_form_experience(self):
        self.ledger.record(CLAIM, event_id='local-event', source='local-doc', value=VALUE, kind='experience')
        for snapshot in (read(self.ledger, EXACT), timeline(self.ledger, [(CLAIM, None, None)])):
            self.assertEqual(snapshot['injected'], ['local-doc'])
            self.check_lead(snapshot, EXACT)

    async def test_verifying_provenance_alone_never_approves_a_direction(self):
        gate = self.gate()
        for query in (EXACT, RELATED):
            with self.subTest(query=query):
                snapshot = await gate.project([self.hit], query)
                self.assertEqual(snapshot['live_sources'], [self.spec.source])
                self.check_lead(snapshot, query)

    async def test_only_the_host_reviewed_excerpt_survives_exact_and_semantic_matches(self):
        reviewed = {self.spec.source: DIRECTION}
        gate = self.gate(reviewed)
        reviewed[self.spec.source] = REPAIR
        for query in (EXACT, RELATED):
            with self.subTest(query=query):
                snapshot = await gate.project([self.hit], query)
                self.assertEqual(snapshot['lineage'], {self.spec.source: [self.spec.fact_id]})
                self.check_lead(snapshot, query, DIRECTION)

    async def test_disagreeing_excerpts_from_two_originals_do_not_select_a_direction_by_rank(self):
        other = replace(self.spec, document_id='second', fact_id=str(uuid4()))
        reviewed = {self.spec.source: DIRECTION, other.source: '观察渲染耗时'}
        gate = self.gate(reviewed, other)
        hits = [self.hit, Hit(other.fact_id, other.fact_type)]
        for order in (hits, hits[::-1]):
            snapshot = await gate.project(order, EXACT)
            self.assertCountEqual(snapshot['injected'], reviewed)
            self.check_lead(snapshot, EXACT)
            self.assertNotIn(reviewed[other.source], snapshot['context'])

    def test_review_requires_the_exact_experience_source_and_bounded_printable_text(self):
        for spec, excerpt in ((self.spec, '未经复核的描述'), (self.spec, '  '), (self.spec, 7),
                              (replace(self.spec, value='观察' * 161), '观察' * 161),
                              (replace(self.spec, value='观察\t耗时'), '观察\t耗时'),
                              (replace(self.spec, fact_type='world'), DIRECTION),
                              (replace(self.spec, kind='world'), DIRECTION)):
            with self.subTest(spec=spec, excerpt=excerpt), self.assertRaises(ValueError):
                RecallGate(self.ledger, self.sources, [spec], reviewed_diagnostics={spec.source: excerpt})
        revised = replace(self.spec, revision='2')
        with self.assertRaises(ValueError):
            RecallGate(self.ledger, self.sources, [revised], reviewed_diagnostics={self.spec.source: DIRECTION})

    async def test_omitted_lead_cannot_leave_a_preference_to_support_an_old_draft(self):
        self.add_preference()
        gate = self.gate({self.spec.source: DIRECTION})
        budget = 210
        self.assertIn('偏好参考', read(self.ledger, RELATED, budget=budget)['context'])
        snapshot = await gate.project([self.hit], RELATED, budget=budget)
        self.assertEqual(snapshot['retrieved'], [self.spec.source])
        self.assertLessEqual(len(snapshot['context'].encode()), budget)
        self.assertNotIn('偏好参考', snapshot['context'])
        self.assertEqual(snapshot['lineage'], {})
        self.check_abstention(snapshot, RELATED)

    async def test_timeout_notice_displacing_a_lead_also_clears_its_live_sources(self):
        other = replace(self.spec, document_id='second', fact_id=str(uuid4()))
        gate = self.gate({self.spec.source: DIRECTION}, other)
        baseline = await gate.project([self.hit], EXACT)
        self.assertIn(DIRECTION, baseline['context'])
        # Leave room for exactly the original context, before the timeout notice.
        budget = len(baseline['context'].encode())
        self.sources.resolve.side_effect = lambda spec: {'status': 'timeout' if spec == other else 'verified'}
        snapshot = await gate.project([self.hit, Hit(other.fact_id, other.fact_type)], EXACT, budget=budget)
        self.assertEqual(snapshot['source_failures'], {other.source: 'timeout'})
        self.assertEqual(snapshot['retrieved'], [self.spec.source])
        self.assertIn('超时', snapshot['context'])
        self.assertLessEqual(len(snapshot['context'].encode()), budget)
        self.assertEqual(snapshot['lineage'], {})
        self.check_abstention(snapshot, EXACT)

    def check_abstention(self, snapshot, query, draft=DRAFT):
        self.assertEqual(snapshot['injected'], [])
        self.assertEqual(snapshot['live_sources'], [])
        answer = deliver(snapshot['context'], query, draft)
        self.assertNotEqual(answer.method, 'model')
        self.assertIn('待核验', answer.text)
        for text in (snapshot['context'], answer.text):
            for stale in (DIRECTION, REPAIR, draft):
                self.assertNotIn(stale, text)

    async def test_loss_of_the_current_original_blocks_prior_review_and_draft(self):
        self.add_preference()
        gate = self.gate({self.spec.source: DIRECTION})
        first = await gate.project([self.hit], RELATED)
        self.assertIn(DIRECTION, first['context'])
        self.sources.resolve.return_value = {'status': 'missing_document'}
        missing = await gate.project([self.hit], RELATED)
        self.assertEqual(missing['source_failures'], {self.spec.source: 'missing_document'})
        self.assertNotEqual(first['revision'], missing['revision'])
        self.sources.resolve.reset_mock()
        for query, snapshot in ((RELATED, missing), (RELATED, await gate.project([self.hit], RELATED)),
                                (EXACT, await gate.project([self.hit], EXACT, budget=210)),
                                (EXACT, await gate.project([self.hit], EXACT))):
            with self.subTest(query=query, context=snapshot['context']):
                self.check_abstention(snapshot, query)
        self.sources.resolve.assert_not_awaited()

    async def test_rephrased_symptom_cannot_reuse_an_old_diagnosis_or_authorization(self):
        self.add_preference()
        gate = self.gate({self.spec.source: DIRECTION})
        query = '打开相册很慢，怎么办？'
        first = await gate.project([self.hit], query)
        self.assertIn(DIRECTION, first['context'])
        cached = deliver(first['context'], query).text
        self.assertIn(DIRECTION, cached)
        self.sources.resolve.return_value = {'status': 'missing_document'}
        for phase in ('missing', 'held'):
            with self.subTest(phase=phase):
                snapshot = await gate.project([self.hit], query)
                self.assertNotIn('偏好参考', snapshot['context'])
                for draft in (cached, DRAFT):
                    self.check_abstention(snapshot, query, draft)
        no_hits = await gate.project([], query)
        self.assertIn('偏好参考', no_hits['context'])
        self.check_abstention(no_hits, query, cached)
