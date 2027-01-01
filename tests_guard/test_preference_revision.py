"""Original-turn revision tests with local synthetic decisions and no provider."""
from dataclasses import replace
from itertools import chain, repeat
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, scan_turns, turn_key


class PreferenceRevisionTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'privacy.sqlite3'
        self.store = self.enterContext(PrivacyStore(self.path, 'codex'))
        self.old = HostTurn('codex', 'codex', 'project', 'one', 'user', '以后配色用蓝色。', version='v1')
        self.chart = replace(self.old, text='以后只在绘图时配色用绿色。', context='activity:chart', version='v2')
        self.source, self.seq = self.old, 1
        self.infer = Mock(return_value={'accepted': True, 'total_tokens': 3})
        self.batch = PreferenceBatch(self.store, self.history, self.lookup, self.infer, 'synthetic', 10)

    def candidate(self, source):
        value = '蓝色' if '蓝色' in source.text else '绿色'
        return PreferenceCandidate(source.project, source.turn_id, '配色', value, source.text, source.context)

    def history(self, client, after):
        return [(self.seq, self.candidate(self.source))] if after < self.seq else []

    def lookup(self, client, project, turn):
        self.assertEqual((client, project, turn), ('codex', self.old.project, self.old.turn_id))
        return self.source

    def change(self):
        self.assertEqual(self.batch.run()['outcomes'], ['active'])
        self.assertEqual(self.store.preferences(), {'配色': '蓝色'})
        self.source, self.seq = self.chart, 2

    def test_M058_scope_narrowing_retires_the_prior_global_automatic_record(self):
        self.change()
        self.assertEqual(self.batch.run()['outcomes'], ['active'])
        self.assertEqual(self.store.preferences(), {})
        self.assertEqual(self.store.trace('配色'), [])
        self.assertEqual(self.store.preferences(activity='chart'), {'配色': '绿色'})
        with PrivacyStore(self.path, 'codex') as opened:
            stale = scan_turns(opened, [self.candidate(self.old)], lambda *_: self.old,
                               mode='reanalyze', analyze=self.fail)
            self.assertEqual(stale['outcomes'], ['stale'])
            self.assertEqual(opened.preferences(), {})
            self.assertEqual(opened.preferences(activity='chart'), {'配色': '绿色'})

    def test_M059_budget_defers_only_the_replacement_and_preview_writes_nothing(self):
        self.change()
        before = self.path.read_bytes()
        with PrivacyStore(self.path, 'codex', readonly=True) as view:
            preview = replace(self.batch, store=view).run(dry_run=True, budget=0)
            self.assertEqual((preview['estimated'], preview['calls'], preview['cursor']), (1, 0, 1))
            self.assertEqual(view.preferences(), {'配色': '蓝色'})
        self.assertEqual(self.path.read_bytes(), before)
        paused = self.batch.run(token_budget=9)
        self.assertEqual((paused['reason'], paused['calls'], paused['cursor']), ('budget', 0, 1))
        self.assertEqual(self.store.preferences(activity='chart'), {})
        self.assertEqual(self.batch.run(token_budget=10)['outcomes'], ['active'])
        self.assertEqual(self.store.preferences(activity='chart'), {'配色': '绿色'})
        self.assertEqual(self.infer.call_count, 2)

    def test_M060_failed_analysis_cannot_keep_an_obsolete_decision_active(self):
        self.change()
        self.source = replace(self.chart, text='以后配色用绿色。', context='')
        self.infer.return_value = {'accepted': True, 'total_tokens': 11}
        report = self.batch.run()
        self.assertEqual((report['reason'], report['outcomes'], report['cursor']), ('over_budget', ['analysis_failed'], 1))
        self.assertEqual(self.store.preferences(), {})
        self.infer.return_value = {'accepted': True, 'total_tokens': 3}
        self.assertEqual(self.batch.run()['outcomes'], ['active'])
        self.assertEqual(self.store.preferences(), {'配色': '绿色'})

    def test_M057_manual_and_independent_turns_survive_scope_changes(self):
        self.change()
        self.store.manual('配色', '灰色')
        separate = replace(self.old, turn_id='two', text='以后单位用公制。')
        item = PreferenceCandidate('project', 'two', '单位', '公制', separate.text)
        scan_turns(self.store, [item], lambda *_: separate)
        self.assertEqual(self.batch.run()['outcomes'], ['active'])
        self.assertEqual(self.store.preferences(), {'单位': '公制', '配色': '灰色'})
        self.assertEqual(self.store.preferences(activity='chart'), {'单位': '公制', '配色': '绿色'})
        self.assertEqual(self.store.reviews(), [])

    def test_M059_partial_same_revision_and_model_switch_preserve_siblings(self):
        # Both topics are independently host-confirmed for one original.
        a = replace(self.old, key='主题', text='以后用蓝色。')
        b = replace(a, key='背景')
        first, second = [replace(self.candidate(row), key=row.key) for row in (a, b)]
        original = Mock(side_effect=chain([a, b], repeat(a)))
        result = scan_turns(self.store, [first, second], original)
        self.assertEqual(result['outcomes'], ['active', 'active'])
        self.store.configure(model='changed', rules='2')
        partial = scan_turns(self.store, [first], lambda *_: a, analyze=self.fail)
        self.assertEqual(partial['outcomes'], ['reused'])
        paused = scan_turns(self.store, [first], lambda *_: a, mode='reanalyze', budget=0, analyze=self.fail)
        self.assertTrue(paused['paused'])
        self.assertEqual(self.store.preferences(), {'主题': '蓝色', '背景': '蓝色'})
        changed = replace(a, version='v2', text='以后用绿色。')
        current = replace(self.candidate(changed), key=changed.key)
        self.assertEqual(scan_turns(self.store, [current], lambda *_: changed)['outcomes'], ['active'])
        self.assertEqual(self.store.preferences(), {'主题': '绿色'})

    def test_M059_disagreeing_lookups_do_not_publish_either_scope(self):
        self.change()
        result = scan_turns(self.store, [self.candidate(x) for x in [self.old, self.chart]],
                            Mock(side_effect=[self.old, self.chart]), analyze=self.fail)
        self.assertEqual(result['outcomes'], ['conflict', 'conflict'])
        self.assertEqual(self.store.preferences(activity='chart'), {})
        self.assertEqual(self.batch.run()['outcomes'], ['active'])

    def test_M059_same_version_with_conflicting_text_requires_a_fresh_revision(self):
        self.change()
        self.source = replace(self.chart, version=self.old.version)
        self.assertEqual(self.batch.run()['outcomes'], ['conflict'])
        self.assertEqual(self.store.preferences(activity='chart'), {})
        self.source = self.old
        self.assertEqual(self.batch.run()['outcomes'], ['conflict'])
        self.source = self.chart
        self.assertEqual(self.batch.run()['outcomes'], ['active'])
        self.assertEqual(self.infer.call_count, 2)

    def test_M059_inflight_judgment_or_slow_lookup_cannot_restore_an_older_scope(self):
        def publish_new(*_):
            with PrivacyStore(self.path, 'codex') as other:
                result = scan_turns(other, [self.candidate(self.chart)], lambda *_: self.chart)
                self.assertEqual(result['outcomes'], ['active'])
            return True

        report = scan_turns(self.store, [self.candidate(self.old)], self.lookup, analyze=publish_new)
        self.assertEqual(report['outcomes'], ['stale'])
        self.assertEqual(self.store.preferences(), {})
        self.assertEqual(self.store.preferences(activity='chart'), {'配色': '绿色'})

        def late_lookup(*_):
            newer = replace(self.chart, version='v4')
            scan_turns(self.store, [self.candidate(newer)], lambda *_: newer)
            return replace(self.old, version='v3')

        delayed = scan_turns(self.store, [self.candidate(self.old)], late_lookup, analyze=self.fail)
        self.assertEqual(delayed['outcomes'], ['stale'])
        self.assertEqual(self.store.preferences(), {})

    def test_M059_upgrade_preserves_older_files_and_replay_barrier(self):
        self.change()
        self.store._db.execute('DROP TABLE preference_revisions')
        with PrivacyStore(self.path, 'codex', readonly=True) as preview:
            self.assertEqual(replace(self.batch, store=preview).run(dry_run=True)['calls'], 0)
        with PrivacyStore(self.path, 'codex') as migrated:
            self.assertEqual(replace(self.batch, store=migrated).run()['outcomes'], ['active'])
            self.assertEqual(migrated.preferences(), {})
            result = scan_turns(migrated, [self.candidate(self.old)], self.lookup_old, analyze=self.fail)
            self.assertEqual(result['outcomes'], ['stale'])
            migrated.block(turn_key(self.old.project, self.old.turn_id))
            self.assertFalse(migrated._db.execute('SELECT 1 FROM preference_revisions').fetchone())

    def test_M059_upgrade_does_not_accept_conflicting_legacy_use_of_same_version(self):
        self.change()
        self.store._db.execute('DROP TABLE preference_revisions')
        with PrivacyStore(self.path, 'codex') as migrated:
            batch = replace(self.batch, store=migrated)
            self.source = replace(self.chart, version=self.old.version)
            preview = batch.run(dry_run=True)
            self.assertEqual(preview['outcomes'], ['conflict'])
            self.assertEqual(migrated.preferences(), {'配色': '蓝色'})
            self.assertEqual(batch.run()['outcomes'], ['conflict'])
            self.assertEqual(migrated.preferences(activity='chart'), {})
            self.source = self.old
            self.assertEqual(batch.run()['outcomes'], ['conflict'])
            self.source = self.chart
            self.assertEqual(batch.run()['outcomes'], ['active'])
            self.assertEqual(migrated.preferences(activity='chart'), {'配色': '绿色'})

    def test_M059_upgrade_keeps_unmentioned_evidence_of_the_same_verified_original(self):
        a = replace(self.old, key='主题', text='以后用蓝色。')
        b = replace(a, key='背景')
        first, second = [replace(self.candidate(row), key=row.key) for row in (a, b)]
        scan_turns(self.store, [first, second], Mock(side_effect=chain([a, b], repeat(a))))
        self.store._db.execute('DROP TABLE preference_revisions')
        with PrivacyStore(self.path, 'codex') as migrated:
            self.assertEqual(scan_turns(migrated, [first], lambda *_: a)['outcomes'], ['reused'])
            self.assertEqual(migrated.preferences(), {'主题': '蓝色', '背景': '蓝色'})

    def lookup_old(self, *_):
        return self.old
