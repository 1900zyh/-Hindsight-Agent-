"""A missing original cannot corroborate a sibling host snapshot."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, scan_turns


class PreferenceBatchSourceConsistencyTests(unittest.TestCase):
    def open_store(self, *, seed=True):
        home = Path(self.enterContext(TemporaryDirectory(prefix='preference-source-consistency-')))
        path = home / 'privacy.sqlite3'
        store = self.enterContext(PrivacyStore(path, 'codex'))
        old = HostTurn('codex', 'codex', 'alpha', 'one', 'user',
                       'Always use metric units.', version='v1')
        if seed:
            self.assertEqual(scan_turns(store, [self.candidate(old)], lambda *_: old)['outcomes'], ['active'])
        return store, path, old, replace(old, version='v2')

    @staticmethod
    def candidate(source, *, key='units'):
        return PreferenceCandidate('alpha', 'one', key, 'metric', source.text)

    def assert_conflict(self, report, analyzer):
        self.assertEqual(report['outcomes'], ['conflict', 'conflict'])
        self.assertEqual((report['calls'], report['processed'], report['reused']), (0, 0, 0))
        analyzer.assert_not_called()

    def test_batch_missing_sibling_cannot_leave_accepted_evidence_after_stale_report(self):
        store, _, _, new = self.open_store()
        candidate = self.candidate(new)
        lookup = Mock(side_effect=[new, None, new, new, None])
        infer = Mock(return_value={'accepted': True, 'total_tokens': 1})
        batch = PreferenceBatch(store, lambda client, after: [(1, candidate), (2, candidate)],
                                lookup, infer, 'synthetic-project', 8)
        report = batch.run()
        self.assertEqual(store.preferences(), {})
        self.assertEqual(store.trace('units'), [])
        self.assert_conflict(report, infer)
        self.assertEqual(report['cursor'], 0)

    def test_missing_and_present_same_key_conflict_in_both_orders_with_or_without_prior_revision(self):
        for seed in (True, False):
            for missing_first in (True, False):
                with self.subTest(seed=seed, missing_first=missing_first):
                    store, _, _, new = self.open_store(seed=seed)
                    readings = [None, new] if missing_first else [new, None]
                    def lookup(*_):
                        return readings.pop(0) if readings else new
                    analyzer = Mock(return_value=True)
                    report = scan_turns(store, [self.candidate(new)] * 2, lookup, analyze=analyzer)
                    self.assertEqual(store.preferences(), {})
                    self.assertEqual(store.trace('units'), [])
                    self.assert_conflict(report, analyzer)

    def test_missing_and_present_different_keys_conflict_in_both_orders(self):
        for missing_first in (True, False):
            with self.subTest(missing_first=missing_first):
                store, _, old, _ = self.open_store()
                common = replace(old, version='v2', text='Always use metric.')
                sources = [replace(common, key='units'), replace(common, key='spacing')]
                present = sources[1 if missing_first else 0]
                readings = [None, present] if missing_first else [present, None]
                def lookup(*_):
                    return readings.pop(0) if readings else present
                analyzer = Mock(return_value=True)
                report = scan_turns(store, [self.candidate(common, key='units'),
                                             self.candidate(common, key='spacing')], lookup, analyze=analyzer)
                self.assertEqual(store.preferences(), {})
                self.assertEqual(store.trace('units'), [])
                self.assertEqual(store.trace('spacing'), [])
                self.assert_conflict(report, analyzer)

    def test_source_conflict_preserves_manual_and_independent_evidence(self):
        store, _, _, new = self.open_store()
        store.manual('units', 'custom')
        other = HostTurn('codex', 'codex', 'beta', 'two', 'user', 'Always use blue theme.')
        self.assertEqual(scan_turns(store, [PreferenceCandidate('beta', 'two', 'theme', 'blue', other.text)],
                                    lambda *_: other)['outcomes'], ['active'])
        independent = store.trace('theme')
        readings = [new, None]
        def lookup(*_):
            return readings.pop(0) if readings else new
        analyzer = Mock(return_value=True)
        report = scan_turns(store, [self.candidate(new)] * 2, lookup, analyze=analyzer)
        self.assertEqual(store.preferences(), {'units': 'custom', 'theme': 'blue'})
        self.assertEqual(store.trace('units'), [])
        self.assertEqual(store.trace('theme'), independent)
        self.assert_conflict(report, analyzer)

    def test_conflict_cleanup_cannot_remove_independently_published_newer_revision(self):
        store, path, _, new = self.open_store()
        newest = replace(new, version='v3')
        count, published = [0], []
        def lookup(*_):
            count[0] += 1
            if count[0] == 1:
                return new
            if count[0] == 2:
                with PrivacyStore(path, 'codex') as other:
                    self.assertEqual(scan_turns(other, [self.candidate(newest)],
                                                lambda *_: newest)['outcomes'], ['active'])
                    published.extend(other.trace('units'))
                return None
            return newest
        analyzer = Mock(return_value=True)
        report = scan_turns(store, [self.candidate(new)] * 2, lookup, analyze=analyzer)
        self.assertEqual(store.preferences(), {'units': 'metric'})
        self.assertEqual(store.trace('units'), published)
        self.assertEqual(published[0]['source_version'], 'v3')
        self.assert_conflict(report, analyzer)

    def test_all_missing_originals_keep_existing_unverified_behavior(self):
        for seed in (True, False):
            with self.subTest(seed=seed):
                store, _, old, _ = self.open_store(seed=seed)
                analyzer = Mock(return_value=True)
                report = scan_turns(store, [self.candidate(old)] * 2, lambda *_: None, analyze=analyzer)
                self.assertEqual(report['outcomes'], ['unverified', 'duplicate'])
                self.assertEqual((report['calls'], report['processed']), (0, 1))
                self.assertEqual(store.preferences(), {})
                trace = store.trace('units')
                self.assertEqual(len(trace), 1)
                self.assertEqual(trace[0]['decision'], 'unverified')
                self.assertEqual(trace[0]['quote_digest'], '')
                analyzer.assert_not_called()

    def test_dry_run_detects_missing_sibling_without_writes_or_model_calls(self):
        store, path, _, new = self.open_store()
        before, trace = path.read_bytes(), store.trace('units')
        analyzer = Mock(return_value=True)
        with PrivacyStore(path, 'codex', readonly=True) as view:
            report = scan_turns(view, [self.candidate(new)] * 2, Mock(side_effect=[new, None]),
                                dry_run=True, analyze=analyzer)
            self.assertEqual(view.preferences(), {'units': 'metric'})
            self.assertEqual(view.trace('units'), trace)
        self.assertEqual(path.read_bytes(), before)
        self.assert_conflict(report, analyzer)

    def test_conflicted_batch_can_retry_consistent_source_and_advance_cursor(self):
        store, _, _, new = self.open_store()
        candidate = self.candidate(new)
        lookup = Mock(side_effect=[new, None])
        infer = Mock(return_value={'accepted': True, 'total_tokens': 1})
        batch = PreferenceBatch(store, lambda client, after: [(1, candidate), (2, candidate)],
                                lookup, infer, 'synthetic-project', 8)
        first = batch.run()
        self.assert_conflict(first, infer)
        self.assertEqual(first['cursor'], 0)
        retry = replace(batch, lookup=lambda *_: new).run()
        self.assertEqual(retry['outcomes'], ['active', 'duplicate'])
        self.assertEqual((retry['calls'], retry['processed'], retry['cursor']), (1, 1, 2))
        self.assertEqual(store.preferences(), {'units': 'metric'})
        self.assertEqual(store.trace('units')[0]['source_version'], 'v2')

    def test_missing_original_in_one_project_does_not_conflict_with_same_turn_in_another(self):
        store, _, old, _ = self.open_store()
        other = HostTurn('codex', 'codex', 'beta', 'one', 'user', 'Always use blue theme.')
        candidates = [self.candidate(old), PreferenceCandidate('beta', 'one', 'theme', 'blue', other.text)]
        def lookup(client, project, turn):
            self.assertEqual((client, turn), ('codex', 'one'))
            return None if project == 'alpha' else other
        analyzer = Mock(return_value=True)
        report = scan_turns(store, candidates, lookup, analyze=analyzer)
        self.assertEqual(report['outcomes'], ['unverified', 'active'])
        self.assertEqual((report['calls'], report['processed']), (1, 2))
        self.assertEqual(store.preferences(), {'theme': 'blue'})
        self.assertEqual(store.trace('units')[0]['decision'], 'unverified')
        self.assertEqual(store.trace('theme')[0]['decision'], 'accepted')
        self.assertEqual(analyzer.call_count, 1)


if __name__ == '__main__':
    unittest.main()
