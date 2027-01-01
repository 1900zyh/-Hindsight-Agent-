"""Synthetic project extraction source changes, with no model or transport."""
from dataclasses import replace
import unittest
from unittest.mock import Mock, call

from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, turn_key


class ProjectSourceRecheckTests(unittest.TestCase):
    def extract(self, change=lambda source: source, *, recheck_error=None, parents=(), during=None):
        with PrivacyStore(':memory:', 'codex') as store:
            store.manual('units', 'imperial')
            current = HostTurn('codex', 'codex', 'sample', 'release', 'user',
                               'Build = synthetic-revision-7', version='1', sources=parents)

            def read_current(*_):
                if lookup.call_count > 1 and recheck_error is not None:
                    raise recheck_error
                return current

            lookup = Mock(side_effect=read_current)

            def infer(route, payload):
                nonlocal current
                self.assertEqual(route, 'project')
                self.assertEqual(payload['original'], 'Build = synthetic-revision-7')
                current = change(current)
                if during is not None:
                    during(store)
                return dict(fragment='synthetic-revision-7', total_tokens=1)

            batch = PreferenceBatch(
                store, lambda *_: (), lookup, infer, 'synthetic-project-model', 16)
            fragment = batch.extract_project('sample', 'release')
            self.assertEqual(store.preferences(), {'units': 'imperial'})
            self.assertEqual(store.trace('units'), [])
            self.assertTrue(all(args == call('codex', 'sample', 'release')
                                for args in lookup.call_args_list))
            return fragment, lookup.call_args_list

    def test_unchanged_source_returns_fragment_and_preserves_manual_preference(self):
        fragment, lookups = self.extract()
        self.assertEqual(fragment, 'synthetic-revision-7')
        self.assertEqual(lookups, [call('codex', 'sample', 'release')] * 2)

    def test_equal_source_reloaded_as_new_object_still_returns_fragment(self):
        fragment, lookups = self.extract(lambda source: replace(source))
        self.assertEqual(fragment, 'synthetic-revision-7')
        self.assertEqual(len(lookups), 2)

    def test_source_withdrawn_during_infer_discards_old_fragment(self):
        fragment, _ = self.extract(lambda source: replace(source, withdrawn=True, version='2'))
        self.assertIsNone(fragment)

    def test_source_version_changed_during_infer_discards_old_fragment(self):
        fragment, _ = self.extract(lambda source: replace(source, version='2'))
        self.assertIsNone(fragment)

    def test_post_infer_lookup_failure_discards_fragment(self):
        for error in (OSError('synthetic-unavailable'), LookupError('synthetic-missing'),
                      RuntimeError('synthetic-host-failure'), ValueError('synthetic-invalid')):
            with self.subTest(error=type(error).__name__):
                fragment, lookups = self.extract(recheck_error=error)
                self.assertIsNone(fragment)
                self.assertEqual(len(lookups), 2)

    def test_post_infer_missing_or_invalid_source_discards_fragment(self):
        for invalid in (None, {'text': 'Build = synthetic-revision-7'}):
            with self.subTest(source=invalid):
                fragment, _ = self.extract(lambda source: invalid)
                self.assertIsNone(fragment)

    def test_post_infer_wrong_client_project_or_turn_discards_fragment(self):
        for field, value in (('source_client', 'dsh'), ('session_client', 'dsh'),
                             ('project', 'other-project'), ('turn_id', 'other-turn')):
            with self.subTest(field=field):
                fragment, _ = self.extract(lambda source: replace(source, **{field: value}))
                self.assertIsNone(fragment)

    def test_all_privacy_flags_changed_during_infer_discard_fragment(self):
        for field, value in (('record', False), ('withdrawn', True), ('temporary', True),
                             ('project_only', True), ('quoted', True), ('subagent', True),
                             ('chunked', True)):
            with self.subTest(field=field):
                fragment, _ = self.extract(lambda source: replace(source, **{field: value}))
                self.assertIsNone(fragment)

    def test_source_metadata_changed_during_infer_discards_fragment(self):
        for field, value in (('role', 'assistant'), ('origin', 'imported'),
                             ('context', 'other-scope'), ('key', 'reviewed-build'),
                             ('sources', ('new-parent',)),
                             ('sensitive', ('synthetic-revision-7',))):
            with self.subTest(field=field):
                fragment, _ = self.extract(lambda source: replace(source, **{field: value}))
                self.assertIsNone(fragment)

    def test_parent_blocked_during_infer_discards_fragment(self):
        fragment, _ = self.extract(
            parents=('parent',),
            during=lambda store: store.block(turn_key('sample', 'parent')))
        self.assertIsNone(fragment)

    def test_source_edited_during_infer_discards_old_fragment(self):
        fragment, _ = self.extract(lambda source: replace(
            source, text='Build = synthetic-revision-8', version='2'))
        self.assertIsNone(fragment)


if __name__ == '__main__':
    unittest.main()
