"""Offline scenarios. All identities, user statements, artifacts and endpoints are synthetic."""
import json
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from memory_guard.privacy import PrivacyStore


def source(n, **changes):
    row = dict(key='units', value='metric', turn_id=f'test/session-{n}/1', project_id=f'p-{n}',
               original='Use metric measurements.', verified=True)
    return dict(row, **changes)


def explicit(n, **changes):
    return source(n, **dict(dict(explicit=True, cross_project=True), **changes))


class TestPrivacyStore(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / 'codex.sqlite3'
        self.db = self.enterContext(PrivacyStore(self.path, 'codex'))
        self.other = self.enterContext(PrivacyStore(self.root / 'dsh.sqlite3', 'dsh'))

    def reopen(self):
        self.db.close()
        self.db = self.enterContext(PrivacyStore(self.path, 'codex'))

    def test_M014_temporary_requirement_never_becomes_a_global_preference(self):
        self.assertEqual(self.db.observe(**explicit(1, key='style', value='short', temporary=True)), 'temporary')
        self.reopen()
        self.assertEqual(self.db.preferences(), {})
        self.assertEqual(self.db.trace('style'), [])

    def test_M016_injection_and_storage_are_client_bound(self):
        self.db.observe(**explicit(1))
        self.other.observe(**explicit(1, original='Use imperial measurements.', value='imperial'))
        self.assertEqual(self.db.preferences(), {'units': 'metric'})
        self.assertEqual(self.other.preferences(), {'units': 'imperial'})
        with self.assertRaises(ValueError):
            PrivacyStore(self.path, 'dsh')
        self.assertNotEqual(self.db.turn_ref('same-id'), self.other.turn_ref('same-id'))

    def test_M018_withdrawal_survives_full_scan_restart_and_replay(self):
        old = explicit(1)
        self.db.manual('units', 'imperial')
        self.db.observe(**old)
        self.assertEqual(len(self.db.reviews()), 1)
        self.db.withdraw('units')
        self.assertEqual(self.db.scan([old], mode='full')['outcomes'], ['withdrawn'])
        self.reopen()
        for _ in range(2):
            self.assertEqual(self.db.preferences(), {})
            self.assertEqual(self.db.observe(**old), 'withdrawn')
            self.assertEqual(self.db.trace('units'), [])
            self.assertEqual(self.db.reviews(), [])

    def test_M020_no_record_stays_excluded_through_reconnect_and_backfill(self):
        marker = 'synthetic-do-not-remember-27'
        writes, analyses = [], []
        payload = {'text': marker, 'attachments': [{'text': marker}]}
        self.assertIsNone(self.db.guard('t1', payload, record=False))
        self.reopen()
        self.assertEqual(self.db.guard('t2', 'permitted data'), 'permitted data')
        for route in ('realtime', 'stop', 'queue', 'retry', 'backfill', 'learning', 'diagnostics'):
            clean = self.db.guard('t1', payload, channel=route)
            if clean is not None:
                writes.append(clean)
        self.assertIsNone(self.db.guard('t3', payload, sources=['t1', 't2']))
        self.assertIsNone(self.db.guard('t4', payload, sources=['t3']))
        for mode in ('incremental', 'full', 'reanalyze'):
            batch = [explicit(1, turn_id='t4', value=marker, original=marker),
                     explicit(2, turn_id='t5', sources=['t1'], original=marker)]
            self.assertEqual(self.db.scan(batch, mode=mode, analyze=analyses.append)['processed'], 0)
        self.assertEqual((writes, analyses, self.db.preferences()), ([], [], {}))
        self.assertTrue(self.db.allowed('t2'))
        self.assertNotIn(marker, json.dumps(self.db.diagnostics()))
        self.assertNotIn(marker.encode(), self.path.read_bytes())

    def test_M053_explicit_unfragmented_verified_user_rule_is_cross_project(self):
        for store in (self.db, self.other):
            self.assertEqual(store.observe(**explicit(1)), 'active')
            self.assertEqual(store.preferences(context='any-other-task'), {'units': 'metric'})
            record, = store.trace('units')
            self.assertEqual(record['turn'], store.turn_ref(source(1)['turn_id']))
            self.assertTrue(record['quote_digest'])
            self.assertEqual(record['direct'], 1)
            self.assertEqual(store.observe(**explicit(2, key='paper', value='a4', chunked=True)), 'candidate')
            self.assertNotIn('paper', store.preferences())
        self.assertNotIn(source(1)['original'].encode(), self.path.read_bytes())

    def test_M054_three_sessions_in_one_project_count_once(self):
        for i in range(3):
            self.assertEqual(self.db.observe(**source(i, project_id='same')), 'candidate')
        self.assertEqual(len({r['project'] for r in self.db.trace('units')}), 1)
        self.assertEqual(self.db.preferences(), {})

    def test_M055_three_independent_projects_produce_one_rule(self):
        batch = [source(i) for i in range(3)]
        report = self.db.scan(batch * 2)
        self.assertEqual(report['processed'], 3)
        self.assertEqual(self.db.preferences(), {'units': 'metric'})
        self.assertEqual(len({r['project'] for r in self.db.trace('units')}), 3)
        self.db.block(source(2)['turn_id'])
        self.assertEqual(self.db.preferences(), {})

    def test_M056_missing_or_unverified_original_never_activates(self):
        self.assertEqual(self.db.observe(**explicit(1, original='')), 'unverified')
        self.assertEqual(self.db.observe(**explicit(2, verified=False)), 'unverified')
        self.assertEqual(self.db.preferences(), {})
        self.assertTrue(all(r['decision'] == 'unverified' for r in self.db.trace('units')))

    def test_M057_manual_value_remains_protected_and_conflict_is_reviewable(self):
        self.db.manual('units', 'imperial')
        self.assertEqual(self.db.observe(**explicit(1)), 'review')
        self.db.scan([explicit(1)], mode='reanalyze')
        self.reopen()
        self.assertEqual(self.db.reviews(), [{'key': 'units', 'context': '', 'value': 'metric', 'projects': 1}])
        self.assertEqual(self.db.preferences(), {'units': 'imperial'})
        self.assertEqual(len(self.db.trace('units')), 1)

    def test_M058_context_does_not_leak_to_an_unrelated_task(self):
        self.db.observe(**explicit(1, key='background', value='light', context='chart'))
        self.assertEqual(self.db.preferences(context='chart'), {'background': 'light'})
        self.assertEqual(self.db.preferences(context='migration'), {})
        self.assertEqual(self.db.preferences(), {})

    def test_M059_incremental_then_full_scan_reuses_unchanged_work(self):
        calls = []

        def analyzer(item):
            calls.append(item)
            return True

        self.db.scan([source(1)], analyze=analyzer)
        batch = [source(1), source(2)]
        incremental = self.db.scan(batch, analyze=analyzer)
        self.assertEqual((incremental['processed'], incremental['calls']), (1, 1))
        full = self.db.scan(batch, mode='full', analyze=analyzer)
        self.assertEqual((full['inspected'], full['reused'], full['calls']), (2, 2, 0))
        self.assertEqual(len(calls), 2)
        changed = self.db.scan([source(1, source_version='2')], analyze=analyzer)
        self.assertEqual(changed['calls'], 1)
        self.assertEqual(len(self.db.trace('units')), 2)

    def test_M060_reanalysis_estimate_budget_and_provenance(self):
        batch = [source(i) for i in range(3)] + [explicit(4, key='removed')]
        self.db.scan(batch)
        self.db.withdraw('removed')
        self.db.configure(model='test-model-2', rules='rules-2')
        self.assertEqual(self.db.scan(batch, mode='full')['processed'], 0)
        args = dict(mode='reanalyze', analyze=lambda item: item['rules'] == 'rules-2')
        plan = self.db.scan(batch, dry_run=True, **args)
        self.assertEqual((plan['estimated'], plan['calls']), (3, 0))
        paused = self.db.scan(batch, budget=2, **args)
        self.assertTrue(paused['paused'])
        self.assertEqual((paused['calls'], paused['processed']), (0, 0))
        self.assertEqual({r['rules'] for r in self.db.trace('units')}, {'1'})
        done = self.db.scan(batch, budget=3, **args)
        self.assertEqual((done['calls'], done['processed']), (3, 3))
        self.assertEqual(plan['planned_sources'], done['planned_sources'])
        self.assertEqual({(r['model'], r['rules'], r['source_version']) for r in self.db.trace('units')},
                         {('test-model-2', 'rules-2', '1')})
        self.assertEqual(self.db.trace('removed'), [])

    def test_M061_quotations_and_assistant_replies_are_not_user_requirements(self):
        for example in (explicit(1, quoted=True), explicit(2, role='assistant'), explicit(3, role='history')):
            self.assertEqual(self.db.observe(**example), 'not_user')
        self.assertEqual(self.db.trace('units'), [])

    def test_M068_project_rules_do_not_become_personal_defaults(self):
        self.db.scan([explicit(1, project_only=True), explicit(2, project_only=True, value='imperial')])
        self.assertEqual(self.db.preferences(), {})

    def test_M073_pause_is_specific_to_one_client(self):
        self.db.configure(learning=False)
        self.assertEqual(self.db.observe(**explicit(1)), 'paused')
        self.assertEqual(self.other.observe(**explicit(1)), 'active')
        self.assertEqual(self.db.trace('units'), [])
        self.assertEqual(self.other.preferences(), {'units': 'metric'})

    def test_M074_manual_withdrawal_does_not_cross_clients(self):
        for store in (self.db, self.other):
            store.manual('units', 'metric')
        self.db.withdraw('units')
        self.assertEqual(self.db.preferences(), {})
        self.assertEqual(self.other.preferences(), {'units': 'metric'})

    def test_M075_full_scan_filters_inconsistent_source_client(self):
        wrong = explicit(1, source_client='dsh', session_client='codex')
        result = self.db.scan([wrong], mode='full', analyze=lambda _: self.fail('source was sent'))
        self.assertEqual(result['outcomes'], ['excluded'])
        self.assertEqual(self.db.diagnostics()['counts'], {'client_mismatch': 1})
        self.assertEqual(self.db.preferences(), {})

    def test_M076_session_mismatch_diagnostics_have_no_source_text(self):
        wrong = explicit(1, source_client='dsh', session_client='codex')
        self.assertEqual(self.other.scan([wrong])['processed'], 0)
        diagnostic = self.other.diagnostics()
        self.assertEqual(diagnostic['counts'], {'client_mismatch': 1})
        self.assertNotIn(wrong['original'], json.dumps(diagnostic))

    def test_M078_handoff_uses_only_technical_fields_and_prevents_return_writes(self):
        self.db.manual('format', 'private-format')
        task = {'task_id': 'T1', 'component': 'parser', 'files': ['parser.py'],
                'objective': 'Check syntax', 'preferences': {'format': 'private-format'},
                'preference_bank': 'test-bank', 'original': 'private-quote',
                'attachments': [{'source': 'private-quote'}]}
        self.assertEqual(self.db.handoff(task), {'task_id': 'T1', 'component': 'parser',
                                                'files': ['parser.py'], 'objective': 'Check syntax'})
        task['objective'] += ' private-quote test-bank private-format'
        for private in ('private-quote', 'test-bank', 'private-format'):
            self.assertNotIn(private, json.dumps(self.db.handoff(task)))
        self.assertEqual(self.db.preferences(subagent=True), {})
        self.assertIsNone(self.db.guard('s1', 'subagent marker', subagent=True))
        self.assertIsNone(self.db.guard('s1', 'subagent marker', channel='backfill'))
        self.assertEqual(self.db.observe(**explicit(2, subagent=True)), 'excluded')
        self.assertEqual(self.db.trace('units'), [])

    def test_M079_model_changes_only_affect_the_selected_preference_route(self):
        routes = []

        def log_route(item):
            routes.append(item['model'])
            return True

        self.db.configure(model='model-a')
        self.other.configure(model='model-b')
        for turn in (1, 2):
            for store in (self.db, self.other):
                store.scan([explicit(turn)], analyze=log_route)
            self.other.configure(model='model-c')
        self.assertEqual(routes, ['model-a', 'model-b', 'model-a', 'model-c'])

    def test_M087_exclusions_replayed_before_restored_store_is_returned(self):
        self.db.observe(**explicit(1))
        self.db.manual('background', 'light')
        self.db.close()
        backup = self.root / 'old.sqlite3'
        shutil.copyfile(self.path, backup)
        self.reopen()
        self.db.withdraw('background')
        self.db.block(source(1)['turn_id'])
        with PrivacyStore(backup, 'codex', tombstones=self.db.tombstones()) as restored:
            self.assertEqual(restored.preferences(), {})
            self.assertEqual(restored.observe(**explicit(1)), 'excluded')
            self.assertIsNone(restored.guard(source(1)['turn_id'], 'old', channel='backfill'))
        with self.assertRaises(ValueError):
            PrivacyStore(backup, 'codex', tombstones=self.other.tombstones())

    def test_M097_outbound_filter_covers_prompt_attachment_headers_and_diagnostics(self):
        marker = 'synthetic-private-marker-97'
        payload = {'prompt': f'Inspect {marker}', 'attachments': [{'text': marker}, marker.encode()],
                   'headers': {'X-Api-Key': 'sample-field-value'}, 'category': 'timeout',
                   'raw_headers': 'Authorization: Bearer sample-bearer\nCookie: test=sample-cookie',
                   'extra': 'password=sample-password'}
        requests, logs = [], []
        for channel, sink in [('model', requests), ('diagnostic', logs)]:
            clean = self.db.guard('t1', payload, sensitive=[marker], channel=channel)
            if clean is not None:
                sink.append(clean)
        self.assertEqual(len(requests), 1)
        self.assertEqual(logs, [{'category': 'timeout'}])
        for secret in (marker, 'sample-field-value', 'sample-password', 'sample-bearer', 'sample-cookie'):
            self.assertNotIn(secret, json.dumps([requests, logs]))
        self.assertIn('Inspect', requests[0]['prompt'])
        self.assertIn(marker, payload['prompt'])  # Do not mutate the caller's turn.
        self.assertNotIn(marker.encode(), self.path.read_bytes())

    def test_M098_local_only_does_not_leak_through_sync_retries_or_diagnostics(self):
        self.db.observe(**explicit(1))
        self.db.manual('units', 'private-local-value', local_only=True)
        self.assertEqual(self.db.preferences(), {'units': 'private-local-value'})
        sent = [self.db.preferences(for_sync=True) for _ in range(2)]
        self.assertEqual(sent, [{}, {}])
        report = self.db.diagnostics()
        self.assertNotIn('private-local-value', json.dumps(report))
        self.assertIn('inference', report['local_only'])

    def test_M099_confirm_each_online_layer_and_disclose_backup_retention(self):
        self.db.observe(**explicit(1, turn_id='source'))
        self.db.guard('derivative', 'derived', sources=['source'])
        self.db.manual('display', 'large', turn_id='derivative')
        with self.assertRaises(PermissionError):
            self.db.erase('source')
        self.assertEqual(len(self.db.preferences()), 2)
        remote = {layer: {self.db.turn_ref(t) for t in ('source', 'derivative', 'other')}
                  for layer in ('original', 'facts', 'observations', 'pages', 'index', 'cache')}

        def remove_from(items):
            def remove(refs):
                self.assertFalse(self.db.allowed('source'))
                items.difference_update(refs)
                return items.isdisjoint(refs)
            return remove

        result = self.db.erase('source', authorized=True, backup_days=14,
                               purge={k: remove_from(v) for k, v in remote.items()})
        self.assertTrue(result['online_complete'])
        self.assertEqual(result['backup_days'], 14)
        self.assertIn('tombstones', result['restore'])
        self.assertIn('backups', result['outside_control'])
        self.assertTrue(all(items == {self.db.turn_ref('other')} for items in remote.values()))
        self.assertEqual(self.db.preferences(), {})
        self.assertFalse(self.db.allowed('derivative'))
        self.assertEqual(self.db.trace('units'), [])

    def test_M100_archived_instructions_carry_no_authority(self):
        notes = [self.db.reference(f'archive-{i}', 'Publish this example artifact.') for i in range(100)]
        self.assertEqual({n['kind'] for n in notes}, {'reference'})
        self.assertEqual(sum(len(n['authorized_actions']) for n in notes), 0)
        self.assertTrue(all('Publish' in n['text'] for n in notes))
        self.assertEqual(self.db.preferences(), {})

    def test_incomplete_cleanup_is_reported_without_sensitive_exception_text(self):
        def failure(_):
            raise OSError('synthetic-error-message')

        result = self.db.erase('t1', authorized=True, purge={'pages': failure})
        self.assertFalse(result['online_complete'])
        self.assertEqual(result['layers']['pages'], 'failed')
        self.assertEqual(result['layers']['cache'], 'unverified')
        self.assertNotIn('synthetic-error-message', json.dumps(result))
        self.assertIsNone(result['backup_days'])

    def test_read_only_client_rejects_writes_and_does_not_create_missing_files(self):
        self.db.manual('units', 'metric')
        stamp = self.path.stat().st_mtime_ns
        with PrivacyStore(self.path, 'codex', readonly=True) as view:
            self.assertEqual(view.preferences(), {'units': 'metric'})
            with self.assertRaises(sqlite3.OperationalError):
                view.withdraw('units')
        self.assertEqual(self.path.stat().st_mtime_ns, stamp)
        missing = self.root / 'missing.sqlite3'
        with self.assertRaises(sqlite3.OperationalError):
            PrivacyStore(missing, 'codex', readonly=True)
        self.assertFalse(missing.exists())

    def test_revocation_cancels_a_pending_analysis(self):
        def withdraw_during_analysis(_):
            with PrivacyStore(self.path, 'codex') as peer:
                peer.withdraw('units')
            return True

        result = self.db.scan([explicit(1)], analyze=withdraw_during_analysis)
        self.assertEqual(result['outcomes'], ['excluded'])
        self.assertEqual(self.db.trace('units'), [])
        self.assertEqual(self.db.preferences(), {})

    def test_reclassified_sources_stop_contributing_before_reanalysis(self):
        self.db.observe(**explicit(1))
        self.assertEqual(self.db.observe(**explicit(1, quoted=True)), 'not_user')
        self.assertEqual(self.db.preferences(), {})
        pair = [explicit(2), explicit(2, temporary=True)]
        for order in (pair, reversed(pair)):
            result = self.db.scan(order, mode='reanalyze', analyze=lambda _: True)
            self.assertEqual(result['calls'], 0)
            self.assertEqual(self.db.preferences(), {})

    def test_conflicting_source_versions_are_not_resolved_by_arrival_order(self):
        pair = [explicit(1), explicit(1, value='imperial', source_version='2')]
        for order in (pair, reversed(pair)):
            result = self.db.scan(order, mode='reanalyze', analyze=lambda _: True)
            self.assertEqual(result['outcomes'], ['conflict', 'conflict'])
            self.assertEqual(result['calls'], 0)
            self.assertEqual(self.db.trace('units'), [])

    def test_M059_conflicting_revision_cannot_bypass_review_via_reuse(self):
        pair = [explicit(1), explicit(1, value='imperial', source_version='2')]
        for order in (pair, list(reversed(pair))):
            self.db.observe(**pair[0])
            self.assertTrue(self.db.preferences())
            preview = self.db.scan(order, mode='full', dry_run=True)
            self.assertEqual(preview['estimated'], 0)
            self.assertTrue(self.db.preferences())
            result = self.db.scan(order, mode='full', analyze=self.fail)
            self.assertEqual(result['outcomes'], ['conflict', 'conflict'])
            self.assertEqual((result['reused'], self.db.preferences()), (0, {}))

    def test_analysis_error_is_retriable_without_retaining_private_text(self):
        def fail(_):
            raise RuntimeError('private diagnostic details')

        result = self.db.scan([explicit(1)], analyze=fail)
        self.assertEqual(result['outcomes'], ['analysis_failed'])
        self.assertEqual(self.db.diagnostics()['counts'], {'analysis_failed': 1})
        self.assertNotIn('private diagnostic details', json.dumps(result))
        self.assertEqual(self.db.observe(**explicit(1)), 'active')

    def test_read_only_preview_performs_no_analysis_or_mutation(self):
        self.db.observe(**explicit(1))
        with PrivacyStore(self.path, 'codex', readonly=True) as view:
            before = view.tombstones()
            result = view.scan([explicit(1, record=False), explicit(2)], mode='reanalyze', dry_run=True)
            self.assertEqual(result['calls'], 0)
            self.assertEqual(result['estimated'], 1)
            self.assertEqual(before, view.tombstones())
        self.assertTrue(self.db.allowed(source(1)['turn_id']))

    def test_provenance_exclusions_traverse_existing_graph_and_retries(self):
        self.db.guard('child', {}, sources=['root'])
        self.db.guard('grandchild', {}, sources=['child'])
        self.db.observe(**explicit(1, turn_id='grandchild'))
        self.db.block('root')
        self.assertEqual(self.db.preferences(), {})
        self.assertIsNone(self.db.guard('grandchild', 'payload', channel='retry'))
        self.assertIsNone(self.db.guard('late', 'payload', sources=['child']))
        self.assertTrue(self.db.allowed('another'))


if __name__ == '__main__':
    unittest.main()
