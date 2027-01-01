"""Order only eligible local page work using the host's current task mapping."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from memory_guard import Claim, Ledger, Scope
from memory_guard.maintenance import Maintenance
from memory_guard.pages import Pages
from memory_guard.trial import _TargetPages


class MaintenancePriority(TestCase):
    def setUp(self):
        self.now = 10
        self.db = Ledger(self.enterContext(TemporaryDirectory()), Scope('codex', 'shipping'),
                         create=True, clock=lambda: self.now)
        self.pages = Pages(self.db)
        self.claims = {}
        self.active = ('active',)
        self.lookup = Mock(side_effect=lambda: self.active)
        self.writes = []
        self.add('ordinary')
        self.add('active')
        self.amend('active')

    def add(self, page):
        claim = self.claims[page] = Claim(page, 'version')
        self.pages.register(page, [claim])
        self.db.record(claim, event_id=page, source=page, kind='world', value='6')

    def amend(self, page, action='correct', value='7', **options):
        self.now += 1
        key = page + '-' + str(self.db.revision)
        self.db.record(self.claims[page], event_id=key, source=key, kind='user' if value is None else 'world',
                       action=action, value=value, expected=self.db.revision, **options)

    def worker(self, **options):
        return Maintenance(self.db, daily_limit=100, per_refresh=10, active_pages=self.lookup, **options)

    def commit(self, candidate, key):
        self.writes.append(candidate.page)
        written = replace(candidate, refreshed=str(self.now))
        return written, replace(written)

    def step(self, worker):
        return worker.step(prepare=lambda draft, cap, key: (draft, 2), commit=self.commit)

    def test_M017_M084_active_correction_precedes_older_ordinary_work(self):
        self.assertEqual([j['page'] for j in self.pages.pending()], ['ordinary', 'active'])
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['active'])
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['active', 'ordinary'])
        self.assertTrue(all(not c.args and not c.kwargs for c in self.lookup.call_args_list))

    def test_M084_no_mapping_or_no_active_task_preserves_fifo(self):
        self.active = ()
        for worker in (self.worker(), Maintenance(self.db, daily_limit=100, per_refresh=10)):
            self.assertEqual([j['page'] for j in worker._ordered(self.pages.pending())], ['ordinary', 'active'])

    def test_M017_M084_superseded_correction_has_no_priority(self):
        self.amend('active', action='change', value='8')
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['ordinary'])

    def test_M084_delay_scope_and_budget_cannot_be_overridden(self):
        worker = self.worker()
        worker.pages = _TargetPages(self.db, {'ordinary'})
        self.assertEqual(self.step(worker), 'verified')
        self.assertEqual(self.writes, ['ordinary'])
        with self.db.connect(write=True) as db:
            db.execute("UPDATE jobs SET due=? WHERE page='active'", (self.now + 10,))
        self.assertEqual(self.step(self.worker()), 'idle')
        self.now += 10
        limited = Maintenance(self.db, daily_limit=5, per_refresh=10, active_pages=self.lookup)
        self.assertEqual(self.step(limited), 'deferred')
        self.assertEqual(limited.usage()['requests'], 1)  # only the first successful job
        self.assertEqual(self.writes, ['ordinary'])

    def test_M084_missing_or_withdrawn_page_keeps_reads_guarded_and_does_not_block_other_work(self):
        self.amend('active', action='withdraw', value=None)
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['ordinary'])
        self.assertEqual(self.step(self.worker()), 'missing_evidence')

    def test_M084_new_activity_lookup_changes_next_selection_without_adding_jobs(self):
        self.add('next')
        self.amend('next')
        self.active = ('next', 'not-registered')
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['next'])
        self.active = ('active',)
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['next', 'active'])

    def test_invalid_activity_falls_back_to_existing_due_order(self):
        for result in (None, ['active'], ('',), ('active', 1)):
            self.lookup.side_effect = None
            self.lookup.return_value = result
            worker = self.worker()
            self.assertEqual([j['page'] for j in worker._ordered(self.pages.pending())], ['ordinary', 'active'])
        self.lookup.side_effect = OSError('private task details')
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['ordinary'])

    def test_M084_correction_during_preparation_still_cancels_the_write(self):
        def prepare(draft, cap, key):
            self.assertEqual(draft.page, 'active')
            self.amend('active', value='9')
            return draft, 2
        self.assertEqual(self.worker().step(prepare=prepare, commit=self.commit), 'superseded')
        self.assertFalse(self.writes)

    def test_M084_ties_keep_due_revision_order(self):
        self.amend('ordinary')
        self.active = ('ordinary', 'active')
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['active'])

    def test_M015_M084_other_client_mapping_cannot_add_its_page_to_this_queue(self):
        other = Ledger(self.db.directory.parent.parent, Scope('dsh', 'shipping'), create=True,
                       clock=lambda: self.now)
        pages = Pages(other)
        claim = Claim('other', 'version')
        pages.register('other', [claim])
        other.record(claim, event_id='initial', source='initial', kind='world', value='5')
        other.record(claim, event_id='fixed', source='fixed', kind='world', action='correct',
                     value='7', expected=1)
        self.active = ('other',)
        self.assertEqual(self.step(self.worker()), 'verified')
        self.assertEqual(self.writes, ['ordinary'])
        self.assertEqual(pages.pending()[0]['page'], 'other')

    def test_idle_and_paused_worker_do_not_consult_task_activity(self):
        worker = self.worker()
        worker._stop('manual')
        self.assertEqual(self.step(worker), 'paused')
        self.lookup.assert_not_called()
        fresh = Ledger(self.enterContext(TemporaryDirectory()), self.db.scope, create=True)
        idle = Maintenance(fresh, daily_limit=100, per_refresh=10, active_pages=self.lookup)
        self.assertEqual(self.step(idle), 'idle')
        self.lookup.assert_not_called()

    def test_M084_trial_constructor_keeps_activity_hint_inside_target_scope(self):
        from memory_guard.privacy import PrivacyStore
        from memory_guard.trial import SingleBankTrial
        config = Path(self.enterContext(TemporaryDirectory())) / 'fixture.json'
        config.write_text('{}', encoding='utf8')
        with PrivacyStore(self.db.directory.parent / 'privacy.sqlite3', 'codex'):
            pass
        trial = SingleBankTrial(self.db, bank_id='synthetic', config=config, baseline=None,
                                authorization=None, pages=['ordinary'], active_pages=self.lookup)
        self.lookup.assert_not_called()
        jobs = trial._worker.pages.pending(due_only=True)
        self.assertEqual([row['page'] for row in trial._worker._ordered(jobs)], ['ordinary'])
        self.assertEqual(self.worker().usage()['requests'], 0)
