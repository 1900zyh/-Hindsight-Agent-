"""Deterministic source races using synthetic originals and separate SQLite owners."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, scan_turns, turn_key


class PreferenceSourceRecheckConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(TemporaryDirectory(prefix='preference-source-race-'))
        self.path = Path(self.home) / 'privacy.sqlite3'
        self.store = self.enterContext(PrivacyStore(self.path, 'codex'))
        self.old = HostTurn('codex', 'codex', 'alpha', 'one', 'user',
                            'Always use metric units.', version='v1')
        self.new = replace(self.old, text='Always use imperial units.', version='v2')
        self.assertEqual(scan_turns(self.store, [self.candidate(self.old)],
                                    lambda *_: self.old)['outcomes'], ['active'])

    @staticmethod
    def candidate(source):
        value = 'imperial' if 'imperial' in source.text else 'metric'
        return PreferenceCandidate(source.project, source.turn_id, 'units', value,
                                   source.text, source.context)

    def publish_new(self):
        with PrivacyStore(self.path, 'codex') as other:
            report = scan_turns(other, [self.candidate(self.new)], lambda *_: self.new)
            self.assertEqual(report['outcomes'], ['active'])
            return other.trace('units')

    def assert_new_preserved(self, expected_trace):
        self.assertEqual(self.store.preferences(), {'units': 'imperial'})
        self.assertEqual(self.store.trace('units'), expected_trace)
        self.assertEqual(expected_trace[0]['source_version'], 'v2')
        with PrivacyStore(self.path, 'codex') as reopened:
            self.assertEqual(reopened.preferences(), {'units': 'imperial'})
            self.assertEqual(reopened.trace('units'), expected_trace)

    def assert_initial_failure_preserves_new(self, error_type):
        newer = []
        def lookup(*_):
            newer[:] = self.publish_new()
            raise error_type('synthetic source unavailable')

        analyzer = Mock(side_effect=AssertionError('No judgment is needed'))
        report = scan_turns(self.store, [self.candidate(self.old)], lookup, analyze=analyzer)
        self.assertEqual(report['outcomes'], ['lookup_failed'])
        self.assertEqual((report['calls'], report['processed'], report['reused']), (0, 0, 0))
        analyzer.assert_not_called()
        self.assert_new_preserved(newer)

    def test_initial_oserror_cannot_erase_a_newer_committed_revision(self):
        self.assert_initial_failure_preserves_new(OSError)

    def test_initial_lookuperror_cannot_erase_a_newer_committed_revision(self):
        self.assert_initial_failure_preserves_new(LookupError)

    def test_initial_runtimeerror_cannot_erase_a_newer_committed_revision(self):
        self.assert_initial_failure_preserves_new(RuntimeError)

    def test_initial_valueerror_cannot_erase_a_newer_committed_revision(self):
        self.assert_initial_failure_preserves_new(ValueError)

    def test_unexpected_initial_failure_retires_prior_evidence_without_leaking_details(self):
        report = scan_turns(self.store, [self.candidate(self.old)],
                            Mock(side_effect=RuntimeError('synthetic-private-detail')))
        self.assertEqual(report['outcomes'], ['lookup_failed'])
        self.assertEqual(self.store.preferences(), {})
        self.assertEqual(self.store.trace('units'), [])
        self.assertNotIn('synthetic-private-detail', str(report))

    def test_initial_lookup_wrong_owner_cannot_erase_a_newer_committed_revision(self):
        newer = []
        def lookup(*_):
            newer[:] = self.publish_new()
            return replace(self.old, project='other-project')

        analyzer = Mock(side_effect=AssertionError('No judgment is needed'))
        report = scan_turns(self.store, [self.candidate(self.old)], lookup, analyze=analyzer)
        self.assertEqual(report['outcomes'], ['source_mismatch'])
        self.assertEqual((report['calls'], report['processed'], report['reused']), (0, 0, 0))
        analyzer.assert_not_called()
        self.assert_new_preserved(newer)

    def assert_missing_original_preserves_new(self):
        newer = []
        def lookup(*_):
            newer[:] = self.publish_new()
            return None

        report = scan_turns(self.store, [self.candidate(self.old)], lookup)
        self.assertEqual(report['outcomes'], ['stale'])
        self.assertEqual(report['processed'], 0)
        self.assert_new_preserved(newer)

    def test_missing_initial_original_cannot_overwrite_a_newer_committed_revision(self):
        self.assert_missing_original_preserves_new()

    def test_missing_initial_original_with_no_prior_revision_cannot_overwrite_new_data(self):
        with self.store._write():
            self.store._db.execute('DELETE FROM evidence')
            self.store._db.execute('DELETE FROM preference_revisions')
        self.assert_missing_original_preserves_new()

    def test_revision_filtered_after_slow_old_lookup_does_not_recheck_or_erase_new_data(self):
        newer = []
        def lookup(*_):
            newer[:] = self.publish_new()
            return self.old

        original_lookup = Mock(side_effect=lookup)
        analyzer = Mock(side_effect=AssertionError('The old revision must be filtered'))
        report = scan_turns(self.store, [self.candidate(self.old)], original_lookup, analyze=analyzer)
        self.assertEqual(report['outcomes'], ['stale'])
        self.assertEqual((report['calls'], report['processed'], report['reused']), (0, 0, 0))
        self.assertEqual(original_lookup.call_count, 1)
        analyzer.assert_not_called()
        self.assert_new_preserved(newer)

    def test_post_inference_old_cleanup_preserves_an_independently_committed_new_revision(self):
        current, newer = [self.old], []
        def analyze(_):
            newer[:] = self.publish_new()
            current[0] = self.new
            return True

        report = scan_turns(self.store, [self.candidate(self.old)], lambda *_: current[0],
                            mode='reanalyze', analyze=analyze)
        self.assertEqual(report['outcomes'], ['stale'])
        self.assertEqual((report['calls'], report['processed'], report['reused']), (1, 0, 0))
        self.assert_new_preserved(newer)

    def test_initial_lookup_failure_retires_all_automatic_siblings_and_preserves_manual(self):
        turn = turn_key(self.old.project, self.old.turn_id)
        self.store.observe('spacing', 'wide', turn_id=turn, project_id=self.old.project,
                           original=self.old.text, verified=True, explicit=True,
                           cross_project=True, source_version=self.old.version)
        self.store.manual('units', 'custom', turn_id=turn)
        self.store.manual('local-choice', 'retained', turn_id=turn)
        self.assertTrue(self.store.trace('units'))
        self.assertTrue(self.store.trace('spacing'))
        analyzer = Mock(side_effect=AssertionError('No original is available'))
        report = scan_turns(self.store, [self.candidate(self.old)],
                            Mock(side_effect=OSError('synthetic source unavailable')), analyze=analyzer)
        self.assertEqual(report['outcomes'], ['lookup_failed'])
        self.assertEqual(self.store.trace('units'), [])
        self.assertEqual(self.store.trace('spacing'), [])
        self.assertEqual(self.store.preferences(), {'units': 'custom', 'local-choice': 'retained'})
        self.assertEqual((report['calls'], report['processed'], report['reused']), (0, 0, 0))
        analyzer.assert_not_called()

    def test_delayed_ineligible_original_cannot_remove_a_newer_revision(self):
        changes = ({'quoted': True}, {'role': 'assistant'}, {'temporary': True},
                   {'sensitive': ('metric',)}, {'text': None}, {'record': False},
                   {'sources': ('blocked-parent',)}, {'origin': 'imported_note'})
        for change in changes:
            with self.subTest(change=change), TemporaryDirectory(prefix='preference-ineligible-race-') as tmp:
                path = Path(tmp) / 'privacy.sqlite3'
                with PrivacyStore(path, 'codex') as store:
                    scan_turns(store, [self.candidate(self.old)], lambda *_: self.old)
                    store.manual('local-choice', 'retained', turn_id=turn_key('alpha', 'one'))
                    store.block(turn_key('alpha', 'blocked-parent'))
                    delayed = replace(self.old, version='delayed-v0', **change)
                    # A missing-text candidate still carries the older quote.
                    proposal = self.candidate(self.old)
                    published = []
                    def lookup(*_):
                        if published:
                            return self.new
                        with PrivacyStore(path, 'codex') as other:
                            result = scan_turns(other, [self.candidate(self.new)], lambda *_: self.new)
                            self.assertEqual(result['outcomes'], ['active'])
                            published.extend(other.trace('units'))
                        return delayed
                    analyzer = Mock(side_effect=AssertionError('The delayed source must not be judged'))
                    report = scan_turns(store, [proposal], lookup, analyze=analyzer)
                    self.assertEqual(store.preferences(), {'units': 'imperial', 'local-choice': 'retained'})
                    self.assertEqual(store.trace('units'), published)
                    self.assertTrue(store.allowed(turn_key('alpha', 'one')))
                    self.assertEqual((report['calls'], report['processed'], report['reused']), (0, 0, 0))
                    analyzer.assert_not_called()

    def test_multiple_canonical_keys_require_one_consistent_host_snapshot(self):
        changes = ({'version': 'v2'}, {'sensitive': ('blue',)},
                   {'sources': ('new-parent',)}, {'record': False}, {'quoted': True},
                   {'temporary': True}, {'context': 'activity:chart'})
        for change in changes:
            with self.subTest(change=change), TemporaryDirectory(prefix='preference-snapshot-conflict-') as tmp:
                first = HostTurn('codex', 'codex', 'alpha', 'one', 'user',
                                 'Always use blue.', key='theme', version='v1')
                current = replace(first, key='background', **change)
                candidates = [PreferenceCandidate('alpha', 'one', 'theme', 'blue', first.text),
                              PreferenceCandidate('alpha', 'one', 'background', 'blue', current.text, current.context)]
                originals = [first]
                def lookup(*_):
                    return originals.pop() if originals else current
                analyzer = Mock(side_effect=AssertionError('Conflicting host snapshots must not reach inference'))
                with PrivacyStore(Path(tmp) / 'privacy.sqlite3', 'codex') as store:
                    report = scan_turns(store, candidates, lookup, analyze=analyzer)
                    self.assertEqual(report['outcomes'], ['conflict', 'conflict'])
                    self.assertEqual(store.preferences(), {})
                    self.assertEqual(store.trace('theme'), [])
                    self.assertEqual(store.trace('background'), [])
                    self.assertEqual((report['calls'], report['processed'], report['reused']), (0, 0, 0))
                    analyzer.assert_not_called()


if __name__ == '__main__':
    unittest.main()
