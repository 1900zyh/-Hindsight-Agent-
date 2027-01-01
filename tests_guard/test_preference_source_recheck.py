"""Recheck independent host evidence after a synthetic model returns."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, scan_turns, turn_key


class PreferenceSourceRecheckTests(unittest.TestCase):
    def setUp(self):
        self.home = self.enterContext(TemporaryDirectory(prefix='preference-source-recheck-'))
        self.store = self.enterContext(PrivacyStore(Path(self.home) / 'privacy.sqlite3', 'codex'))
        self.store.configure(model='synthetic-preference', rules='synthetic-rules')
        self.source = HostTurn('codex', 'codex', 'alpha', 'one', 'user',
                               'Always use metric units.', version='v1')
        self.value, self.seq, self.lookup_error = 'metric', 1, None
        self.lookups, self.requests = [], []
        self.on_infer = lambda: None
        self.batch = PreferenceBatch(self.store, self.history, self.lookup, self.infer,
                                     'synthetic-project', 8)

    def candidate(self):
        return PreferenceCandidate('alpha', 'one', 'units', self.value, self.source.text)

    def history(self, client, after):
        self.assertEqual(client, 'codex')
        return [(self.seq, self.candidate())] if self.seq > after else []

    def lookup(self, client, project, turn):
        self.assertEqual((client, project, turn), ('codex', 'alpha', 'one'))
        self.lookups.append(self.source.version)
        if self.lookup_error:
            raise self.lookup_error
        return self.source

    def infer(self, route, payload):
        self.requests.append((route, payload))
        mutation, self.on_infer = self.on_infer, lambda: None
        mutation()
        return {'accepted': True, 'total_tokens': 1}

    def update_source(self, **changes):
        self.source = replace(self.source, **changes)
        # The trusted host feed advances for every source change.
        self.seq += 1

    def assert_retired(self, key='units'):
        self.assertNotIn(key, self.store.preferences())
        self.assertEqual(self.store.trace(key), [])

    def test_withdrawn_host_source_is_not_published_after_inference(self):
        self.on_infer = lambda: self.update_source(version='v2', withdrawn=True)
        report = self.batch.run()
        self.assert_retired()
        self.assertNotIn('active', report['outcomes'])
        self.assertEqual(self.source.version, 'v2')
        self.assertTrue(self.source.withdrawn)
        self.assertEqual(self.seq, 2)
        self.assertEqual(len(self.requests), 1)
        self.assertGreaterEqual(len(self.lookups), 2)

    def test_changed_host_version_or_text_rejects_old_judgment_and_can_retry(self):
        for changes, expected in [({'version': 'v2'}, 'metric'),
                                  ({'version': 'v2', 'text': 'Always use imperial units.'}, 'imperial')]:
            with self.subTest(changes=changes), TemporaryDirectory() as tmp:
                with PrivacyStore(Path(tmp) / 'privacy.sqlite3', 'codex') as store:
                    self.store = store
                    self.batch = replace(self.batch, store=store)
                    self.source = replace(self.source, version='v1', text='Always use metric units.')
                    self.value, self.seq = 'metric', 1
                    def mutate():
                        self.update_source(**changes)
                        self.value = expected
                    self.on_infer = mutate
                    first = self.batch.run()
                    self.assert_retired()
                    self.assertNotIn('active', first['outcomes'])
                    self.assertEqual(first['calls'], 1)
                    second = self.batch.run()
                    self.assertEqual(second['outcomes'], ['active'])
                    self.assertEqual(self.store.preferences(), {'units': expected})
                    self.assertEqual(self.store.trace('units')[0]['source_version'], 'v2')
                    self.assertEqual(second['cursor'], 2)

    def test_changed_host_privacy_and_eligibility_flags_retire_source(self):
        for change in ({'record': False}, {'quoted': True}, {'temporary': True},
                       {'project_only': True}, {'subagent': True}, {'sensitive': ('metric',)}):
            with self.subTest(change=change), TemporaryDirectory() as tmp:
                with PrivacyStore(Path(tmp) / 'privacy.sqlite3', 'codex') as store:
                    self.store = store
                    self.batch = replace(self.batch, store=store)
                    self.source = HostTurn('codex', 'codex', 'alpha', 'one', 'user',
                                           'Always use metric units.', version='v1')
                    self.seq = 1
                    self.on_infer = lambda: self.update_source(version='v2', **change)
                    report = self.batch.run()
                    self.assert_retired()
                    self.assertNotIn('active', report['outcomes'])
                    self.assertEqual(self.seq, 2)

    def test_failed_post_inference_host_lookup_fails_closed_and_keeps_cursor(self):
        for failure in (OSError('synthetic unavailable'), LookupError('synthetic unavailable')):
            with self.subTest(failure=type(failure).__name__), TemporaryDirectory() as tmp:
                with PrivacyStore(Path(tmp) / 'privacy.sqlite3', 'codex') as store:
                    self.store = store
                    self.batch = replace(self.batch, store=store)
                    self.lookup_error = None
                    def mutate():
                        self.lookup_error = failure
                    self.on_infer = mutate
                    report = self.batch.run()
                    self.assert_retired()
                    self.assertNotIn('active', report['outcomes'])
                    self.assertEqual(report['cursor'], 0)

    def test_source_recheck_preserves_manual_and_independent_source(self):
        self.store.manual('units', 'custom')
        independent = HostTurn('codex', 'codex', 'beta', 'two', 'user', 'Always use blue theme.')
        other = PreferenceCandidate('beta', 'two', 'theme', 'blue', independent.text)
        self.assertEqual(scan_turns(self.store, [other], lambda *_: independent)['outcomes'], ['active'])
        before = self.store.trace('theme')
        self.on_infer = lambda: self.update_source(version='v2', withdrawn=True)
        self.batch.run()
        self.assertEqual(self.store.preferences(), {'theme': 'blue', 'units': 'custom'})
        self.assertEqual(self.store.trace('units'), [])
        self.assertEqual(self.store.trace('theme'), before)

    def test_ineligible_source_retires_all_its_existing_automatic_keys(self):
        # Public low-level host-attested intake may associate several keys
        # with one original, so retirement must cover the whole source turn.
        turn = turn_key('alpha', 'one')
        self.store.observe('spacing', 'wide', turn_id=turn, project_id='alpha',
                           original=self.source.text, verified=True, explicit=True,
                           cross_project=True, source_version='v1')
        self.assertEqual(self.store.preferences(), {'spacing': 'wide'})
        self.on_infer = lambda: self.update_source(version='v2', withdrawn=True)
        self.batch.run()
        self.assert_retired('units')
        self.assert_retired('spacing')


if __name__ == '__main__':
    unittest.main()
