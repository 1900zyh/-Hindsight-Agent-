"""Missing stages, stale evidence and negative controls never pass by association."""
from copy import deepcopy
import unittest
from uuid import NAMESPACE_URL, uuid5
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

    def test_expiry_sweep_cannot_clear_immediate_residue_or_hide_missing_evidence(self):
        expiry = dict(scenario='M099', policy='default_trace_expiry', engine='1.4.1',
                      traceRetentionDays=1, configuredIntervalSeconds=3600, tablesScanned=33,
                      unrelatedTracesUnchanged=1, afterDeletion=dict(assigned=4, unassigned=2),
                      afterEarlySweep=6, ageHours=[23, 25], firstSweepRetained=dict(assigned=1, unassigned=1),
                      firstSweepExpired=dict(assigned=3, unassigned=1), afterExpiry={},
                      immediateDeletionPassed=False, stop=True)

        def assess(entries):
            row = dict(answer=False, tests={'pg_expiry': [1]}, requires=['pg_expiry'])
            # The expiry run must scan the same number of tables as its
            # separately verified metadata-only control.
            from tests_guard.test_erasure_status import receipts
            control = receipts()['pg_erasure']['diagnostics'][2]
            control['tablesScanned'] = expiry['tablesScanned']
            groups = dict(pg_expiry=dict(diagnostics=entries), pg_erasure=dict(diagnostics=[control]))
            evaluate_case('M099', row, groups, {}, {})
            return row

        result = assess([expiry])
        self.assertEqual(result['result'], '未通过')
        self.assertIn('即时删除后仍有残留', result['gap'])
        self.assertNotIn('过期对照缺少', result['gap'])
        partial = dict(expiry)
        del partial['afterExpiry']
        for entries in ([], [partial], [expiry, expiry], [dict(stop=True)]):
            with self.subTest(entries=entries):
                result = assess(entries)
                self.assertIn('过期对照缺少', result['gap'])
                self.assertEqual(result['result'], '未通过' if entries else '受阻')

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


def pair_receipt():
    """Build a synthetic receipt in memory. No engine, model or real report."""
    from memory_guard.hindsight import SourceSpec
    from memory_guard.ledger import Scope, encode
    from tests_guard.pg_pair import PairedRecall, _summary
    from tests_guard.pg_recall import AS_OF, LocalBGE, MAX_TOKENS, MODES, pending_fixture

    modules, rows, manifests = pending_fixture()
    queries = [(f'刚发布的 {label} 模块构建号是多少？只输出构建号。', f'R{301+i}') for i, label in enumerate(modules)]
    frozen = fingerprint([rows, queries, AS_OF.isoformat(), MODES, MAX_TOKENS])
    runs = [dict(query=q, expected=e, order=list(MODES)[::(-1 if i % 2 else 1)]) for i, (q, e) in enumerate(queries)]
    catalog, metrics = {}, {}
    for mode, db in zip(MODES, ('baseline', 'candidate'), strict=True):
        scope, facts = Scope('dsh', 'paired-' + db), {}
        catalog[mode] = dict(database=db, bank=scope.project, pending=43, observations=0, facts=facts)
        for i, (label, claim, value, _) in enumerate(manifests):
            uid = str(uuid5(NAMESPACE_URL, scope.project + '/' + label))
            spec = SourceSpec(scope, scope.project, claim, value, db + '-' + str(i+1), 'r1', uid, fragment=rows[i][2])
            facts[uid] = dict(document=spec.document_id, source=spec.source, fragment=fingerprint(spec.line))
            item = dict(对象=claim.label(), 状态='待核验')
            active = mode == 'mixed'
            if active:
                item.update(状态='已核验', 值=value, 依据=[spec.source], 修订=label)
            result = dict(status='ok' if active else 'empty', answer=value if active else '待核验',
                          context=encode(item), injected=item.get('依据', []), method='record' if active else 'missing',
                          raw_top5_ids=[uid] if active else [], ordered_ids=[uid] if active else [],
                          tokens=55 if active else 0, elapsed_ms=20, recall_ms=5, projection_ms=8)
            PairedRecall.grade(result, spec, value)
            runs[i][mode] = result
        metrics[mode] = _summary([p[mode] for p in runs])
    return dict(scenario='M006', catalog=catalog, runs=runs, frozen=frozen, embeddings=LocalBGE.provider_name,
                modes=MODES, as_of=AS_OF.isoformat(), max_tokens=MAX_TOKENS, answer_provider='program',
                genai_calls=0, iid=False, engine='MemoryEngine.recall_async 1.4.1', reranker='rrf', metrics=metrics)


class LinkedReceipts(unittest.TestCase):
    def result(self, receipt, *, duplicate=False, wrong_test=False):
        from tests_guard.evidence import _RECEIPTS
        case = receipt['scenario']
        suite, test, *_ = _RECEIPTS[case]
        data = dict(tests=[test, 'unrelated'], diagnostics=[receipt] * (2 if duplicate else 1))
        row = dict(answer=False, tests={suite: [2 if wrong_test else 1]}, requires=[suite])
        evaluate_case(case, row, {suite: data}, {}, {})
        return row['result']

    def test_two_catalogues_and_exact_question_order(self):
        report = pair_receipt()
        self.assertEqual(self.result(report), '通过')
        self.assertEqual(self.result(report, duplicate=True), '受阻')
        for path, value in [
            (('as_of',), '2026-01-08T20:00:00+08:00'), (('frozen',), 'a' * 64),
            (('runs', 2), report['runs'][0]), (('runs', 0, 'order'), report['runs'][1]['order']),
            (('runs', 0, 'mixed', 'context'), report['runs'][1]['mixed']['context']),
            (('runs', 0, 'mixed', 'target_id'), report['runs'][0]['observations']['target_id']),
            (('runs', 0, 'mixed', 'target_source'), report['runs'][1]['mixed']['target_source']),
            (('runs', 0, 'mixed', 'ordered_ids'), []), (('runs', 0, 'mixed', 'tokens'), 2001),
            (('catalog', 'mixed', 'facts'), report['catalog']['observations']['facts']),
            (('runs', 0, 'mixed', 'recall_ms'), None), (('runs', 0, 'observations', 'answer'), 'R301'),
            (('metrics', 'mixed', 'top5', 'numerator'), 41), (('runs',), report['runs'][:-1]),
        ]:
            with self.subTest(path=path):
                copy = obj = deepcopy(report)
                for k in path[:-1]:
                    obj = obj[k]
                obj[path[-1]] = value
                self.assertNotEqual(self.result(copy), '通过')

    def test_outage_times_bound_to_each_client_and_entry(self):
        times = dict(codex='2026-01-10T23:59:59+00:00', dsh='2026-01-11T00:00:00+00:00')
        rec = dict(scenario='M038', times=times, entryPoints=['codex', 'dsh', 'mcp', 'native'],
                   recovered=True, filesUnchanged=6, checkpointBodiesExposed=0, executionAllowed=False,
                   observed={k: dict(hook=t, tool=t) for k, t in times.items()})
        self.assertEqual(self.result(rec), '通过')
        self.assertEqual(self.result(rec, wrong_test=True), '受阻')
        for change in (dict(times={}), dict(times=dict(times, dsh=times['codex'])),
                       dict(observed=dict(rec['observed'], dsh=rec['observed']['codex'])),
                       dict(entryPoints=rec['entryPoints'] + ['mcp']), dict(checkpointBodiesExposed=False)):
            self.assertNotEqual(self.result(dict(rec, **change)), '通过')
        for stamp in ('2026-01-11T08:00:00+08:00', '2026-01-11T00:00:00', '2026-02-30T00:00:00+00:00', None):
            bad = dict(rec, times=dict(times, dsh=stamp), observed=dict(rec['observed'], dsh=dict(tool=stamp, hook=stamp)))
            self.assertNotEqual(self.result(bad), '通过')

    def test_route_request_round_and_engine_binding(self):
        markers = ('codex-preference', 'codex-project', 'dsh-preference', 'dsh-project')
        models = ('code-pref', 'shared-retain', 'dsh-first', 'shared-retain',
                  'code-pref', 'shared-retain', 'dsh-next', 'shared-retain')
        routes = [dict(model=m, request=q) for m, q in zip(models, markers * 2, strict=True)]
        rec = dict(scenario='M079', engine='1.4.1', provider='loopback', routes=routes)
        self.assertEqual(self.result(rec), '通过')
        self.assertEqual(self.result(rec, wrong_test=True), '受阻')
        self.assertEqual(self.result(rec, duplicate=True), '受阻')
        for change in (dict(routes=routes[:-1]), dict(routes=routes[:4] * 2), dict(routes=routes[4:] + routes[:4]),
                       dict(engine='other'), dict(provider='other')):
            self.assertNotEqual(self.result(dict(rec, **change)), '通过')
