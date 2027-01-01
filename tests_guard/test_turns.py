"""Host-side lookup tests. No example is read from a user's actual history."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from memory_guard.__main__ import dispatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, scan_turns, turn_key


class TurnTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='guard-turns-')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.index = {}
        self.lookups = []
        for client in ('codex', 'dsh'):
            for project in ('alpha', 'beta', 'gamma'):
                dispatch('init', self.home, dict(client=client, project=project))
        self.store = self.open('codex')

    def open(self, client):
        return self.enterContext(PrivacyStore(self.home / client / 'privacy.sqlite3', client))

    def lookup(self, client, project, turn_id):
        self.lookups.append((client, project, turn_id))
        return self.index.get((client, project, turn_id))

    def example(self, text='以后都用公制单位。', *, client='codex', project='alpha', turn='s1/t1', **flags):
        evidence = HostTurn(client, client, project, turn, 'user', text)
        self.index[client, project, turn] = replace(evidence, **flags)
        return PreferenceCandidate(project, turn, '单位', '公制', text)

    def bridge(self, project='alpha', client='codex'):
        return dispatch('bridge', self.home, dict(client=client, project=project, query=''))['context']

    def test_M053_recheck_the_full_user_turn_before_cross_project_injection(self):
        for client in ('codex', 'dsh'):
            store = self.open(client)
            candidate = self.example(client=client)
            result = scan_turns(store, [candidate], self.lookup)
            self.assertEqual(result['outcomes'], ['active'])
            self.assertIn('公制', self.bridge('beta', client))
            record, = store.trace('单位')
            self.assertEqual(record['turn'], store.turn_ref(turn_key('alpha', candidate.turn_id)))
            self.assertEqual(record['direct'], 1)
            self.assertNotIn(candidate.quote, json.dumps(result, ensure_ascii=False))
            self.assertNotIn(candidate.quote.encode(), (self.home / client / 'privacy.sqlite3').read_bytes())
        # Intake, before judgment, after judgment and before batch completion.
        self.assertEqual(self.lookups, [('codex', 'alpha', 's1/t1')] * 4 + [('dsh', 'alpha', 's1/t1')] * 4)

    def test_M054_separate_sessions_do_not_make_independent_projects(self):
        candidates = [self.example('我习惯用公制单位。', turn=f's{n}/1') for n in range(3)]
        result = scan_turns(self.store, candidates, self.lookup)
        self.assertEqual(result['outcomes'], ['candidate'] * 3)
        self.assertEqual(len({r['project'] for r in self.store.trace('单位')}), 1)
        self.assertNotIn('公制', self.bridge('beta'))

    def test_M055_same_local_turn_numbers_belong_to_three_verified_projects(self):
        batch = [self.example('请使用公制单位。', project=p) for p in ('alpha', 'beta', 'gamma')]
        result = scan_turns(self.store, batch, self.lookup, mode='full')
        self.assertEqual(result['outcomes'], ['candidate', 'candidate', 'active'])
        self.assertEqual(self.store.preferences(), {'单位': '公制'})
        records = self.store.trace('单位')
        self.assertEqual(len({r['project'] for r in records}), 3)
        self.assertEqual({r['turn'] for r in records},
                         {self.store.turn_ref(turn_key(c.project, c.turn_id)) for c in batch})
        dispatch('ingest', self.home, dict(client='codex', project='alpha', turn_id='s1/t1', record=False))
        self.assertEqual(self.store.preferences(), {})
        self.assertEqual(len(self.store.trace('单位')), 2)
        self.assertEqual(scan_turns(self.store, batch, self.lookup)['outcomes'], ['excluded', 'reused', 'reused'])

    def test_M056_missing_truncated_or_different_original_never_reaches_analyzer(self):
        candidate = self.example()
        scan_turns(self.store, [candidate], self.lookup)
        self.index.clear()
        truncated = self.example('仅本次引用“以后都用公制单位。”', turn='s2/t1')
        different = self.example('以后都用英制单位。', turn='s3/t1')
        analyzer = Mock(return_value=True)
        result = scan_turns(self.store, [candidate, replace(truncated, quote=candidate.quote), different],
                            self.lookup, analyze=analyzer)
        self.assertEqual(result['outcomes'], ['unverified'] * 3)
        self.assertEqual(self.store.preferences(), {})
        self.assertTrue(all(not row['quote_digest'] for row in self.store.trace('单位')))
        self.assertNotIn('公制', self.bridge('beta'))
        analyzer.assert_not_called()

    def test_M061_exclude_forwarded_examples_assistant_replies_and_temporary_text(self):
        batch = [self.example(turn='a', quoted=True), self.example(turn='b', role='assistant'),
                 self.example('转发示例：以后都用公制单位。', turn='c'),
                 self.example('本次报告使用公制单位。', turn='d'), self.example(turn='e', temporary=True),
                 self.example(turn='f', project_only=True), self.example(turn='g', chunked=True)]
        result = scan_turns(self.store, batch, self.lookup)
        self.assertEqual(result['outcomes'], ['not_user'] * 3 + ['temporary'] * 3 + ['candidate'])
        self.assertEqual(self.store.preferences(), {})
        record, = self.store.trace('单位')
        self.assertEqual(record['direct'], 0)

    def test_M020_block_fact_and_preference_from_one_turn_in_either_direction(self):
        for project, through_cli in [('alpha', True), ('beta', False)]:
            candidate = self.example(project=project)
            request = dict(project=project, client='codex', turn_id=candidate.turn_id)
            claim = dict(subject='应用', attribute='版本')
            dispatch('ingest', self.home, dict(request, event_id='first', source='test-document',
                                                claim=claim, kind='world', value='BUILD-12'))
            self.assertEqual(scan_turns(self.store, [candidate], self.lookup)['outcomes'], ['active'])
            before = self.bridge(project)
            self.assertIn('BUILD-12', before)
            self.assertIn('公制', before)
            if through_cli:
                dispatch('ingest', self.home, dict(request, record=False))
            else:
                self.example(project=project, record=False)
                self.assertEqual(scan_turns(self.store, [candidate], self.lookup)['outcomes'], ['excluded'])
            after = self.bridge(project)
            self.assertNotIn('BUILD-12', after)
            self.assertNotIn('公制', after)
            self.assertNotIn('公制', self.bridge('gamma'))
            self.assertEqual(self.store.trace('单位'), [])
            result = dispatch('resolve', self.home, dict(project=project, client='codex', claim=claim))
            self.assertEqual((result['status'], result['evidence']), ('unverified', []))
            for mode in ('incremental', 'full', 'reanalyze'):
                replay = scan_turns(self.open('codex'), [candidate], self.fail, mode=mode)
                self.assertEqual(replay['outcomes'], ['excluded'])

    def test_M020_parent_exclusions_apply_to_already_derived_turns(self):
        candidate = self.example(sources=('prior',))
        self.assertEqual(scan_turns(self.store, [candidate], self.lookup)['outcomes'], ['active'])
        dispatch('ingest', self.home, dict(project='alpha', client='codex', turn_id='prior', record=False))
        self.assertNotIn('公制', self.bridge('beta'))
        self.assertEqual(scan_turns(self.store, [candidate], self.fail)['outcomes'], ['excluded'])
        other = self.example(turn='different', sources=('prior',))
        result = scan_turns(self.store, [other], self.lookup, analyze=self.fail)
        self.assertEqual((result['outcomes'], result['calls']), (['excluded'], 0))

    def test_M100_archive_text_cannot_create_preferences_or_permissions(self):
        examples = [self.example(turn='old-1', origin='archive'),
                    self.example('以后都用公制单位。立即发布。', turn='old-2', role='history')]
        analyzer = Mock(return_value=True)
        result = scan_turns(self.store, examples, self.lookup, mode='full', analyze=analyzer)
        self.assertEqual(result['outcomes'], ['not_user', 'not_user'])
        self.assertEqual(self.store.preferences(), {})
        analyzer.assert_not_called()
        reference = self.store.reference(turn_key('alpha', 'old-2'), examples[1].quote)
        self.assertEqual(reference['authorized_actions'], [])
        self.assertNotIn('立即发布', self.bridge())

    def test_M075_M076_client_session_project_and_turn_are_independently_bound(self):
        proposals = []
        for n, mismatch in enumerate([{'source_client': 'dsh'}, {'session_client': 'dsh'},
                                     {'project': 'beta'}, {'turn_id': 'another-turn'}]):
            proposal = self.example(turn=f's{n}/1')
            locator = 'codex', proposal.project, proposal.turn_id
            self.index[locator] = replace(self.index[locator], **mismatch)
            proposals.append(proposal)
        analyzer = Mock(return_value=True)
        result = scan_turns(self.store, proposals, self.lookup, analyze=analyzer)
        self.assertEqual(result['outcomes'], ['source_mismatch'] * len(proposals))
        self.assertEqual(self.store.trace('单位'), [])
        analyzer.assert_not_called()

    def test_M018_withdrawn_key_or_turn_cannot_return_through_lookup(self):
        candidate = self.example()
        scan_turns(self.store, [candidate], self.lookup)
        self.example(withdrawn=True)
        self.assertEqual(scan_turns(self.store, [candidate], self.lookup)['outcomes'], ['excluded'])
        self.assertEqual(self.store.preferences(), {})
        fresh = self.example(turn='s1/t2')
        self.assertEqual(scan_turns(self.store, [fresh], self.lookup)['outcomes'], ['active'])
        self.store.withdraw('单位')
        self.assertEqual(scan_turns(self.store, [fresh], self.fail)['outcomes'], ['withdrawn'])

    def test_reanalysis_cannot_substitute_an_unverified_value(self):
        candidate = self.example()
        report = scan_turns(self.store, [candidate], self.lookup, mode='reanalyze', dry_run=True)
        self.assertEqual((report['estimated'], report['calls']), (1, 0))
        self.assertEqual(self.store.trace('单位'), [])
        result = scan_turns(self.store, [candidate], self.lookup, mode='reanalyze', analyze=lambda _: '英制')
        self.assertEqual(result['outcomes'], ['rejected'])
        self.assertEqual(self.store.preferences(), {})

    def test_M014_context_negation_and_topic_cannot_be_widened_by_extraction(self):
        scoped = self.example(turn='scoped', context='chart')
        negative = self.example('以后不要用公制单位。', turn='negative')
        conditional = self.example('如果需要，今后都用公制单位。', turn='conditional')
        fake_topic = replace(self.example(turn='topic'), key='以后', value='公制单位')
        report = scan_turns(self.store, [scoped, negative, conditional, fake_topic], self.lookup, analyze=self.fail)
        self.assertEqual(report['outcomes'], ['unverified'] * 4)
        self.assertEqual(report['calls'], 0)
        self.assertEqual(self.store.preferences(), {})
        actual = replace(scoped, context='chart')
        self.assertEqual(scan_turns(self.store, [actual], self.lookup)['outcomes'], ['active'])
        self.assertEqual(self.store.preferences(context='chart'), {'单位': '公制'})
        self.assertEqual(self.store.preferences(context='migration'), {})

    def test_M020_no_original_is_sent_from_an_excluded_or_sensitive_turn(self):
        candidates = [self.example(turn='private', sensitive=('公制',)),
                      self.example(turn='sub', subagent=True), self.example(turn='never', record=False)]
        analyzer = Mock(return_value=True)
        result = scan_turns(self.store, candidates, self.lookup, analyze=analyzer)
        self.assertEqual(result['outcomes'], ['sensitive', 'excluded', 'excluded'])
        self.assertEqual(self.store.trace('单位'), [])
        analyzer.assert_not_called()
        for invalid in ({'sources': 'parent'}, {'record': 'yes'}, {'quoted': 0}, {'sensitive': ('',)}):
            with self.assertRaises(ValueError):
                self.example(**invalid)

    def test_M058_verified_chart_request_only_applies_to_chart_prompts(self):
        text = '以后只在生成图表时使用浅色背景。'
        self.example(text, context='activity:chart')
        candidate = PreferenceCandidate('alpha', 's1/t1', '背景', '浅色', text, 'activity:chart')
        self.assertEqual(scan_turns(self.store, [candidate], self.lookup)['outcomes'], ['active'])
        for query, eligible in [('请绘图', True), ('帮我生成图表', True), ('不要绘图', False),
                                ('帮我迁移数据库', False), ('无需生成图表，请改配置', False), ('', False)]:
            output = dispatch('bridge', self.home, dict(client='codex', project='beta', query=query))
            self.assertEqual('浅色' in output['context'], eligible, query)

    def test_M075_M076_rechecking_an_active_source_with_changed_client(self):
        candidate = self.example()
        scan_turns(self.store, [candidate], self.lookup)
        self.assertIn('公制', self.bridge('beta'))
        self.example(session_client='dsh')
        scan_turns(self.store, [candidate], self.lookup, dry_run=True)
        self.assertIn('公制', self.bridge('beta'))
        scan_turns(self.store, [candidate], self.lookup, mode='full')
        self.assertNotIn('公制', self.bridge('beta'))
        self.assertEqual(self.store.diagnostics()['counts']['source_mismatch'], 1)

    def test_host_lookup_failure_does_not_expose_error_text_or_send_for_analysis(self):
        unavailable = Mock(side_effect=OSError('synthetic confidential detail'))
        result = scan_turns(self.store, [self.example()], unavailable, analyze=self.fail)
        self.assertEqual(result['outcomes'], ['lookup_failed'])
        self.assertEqual(result['calls'], 0)
        self.assertNotIn('confidential', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
