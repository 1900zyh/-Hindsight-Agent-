"""Offline acceptance scenarios. All evidence and external calls are synthetic."""
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from memory_guard.tasks import TaskStore


class TaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'tasks.sqlite3'
        self.store = self.open()

    def open(self, client='codex', project='p'):
        return TaskStore(self.path, client, project)

    def create(self, task='a', **fields):
        return self.store.checkpoint(task, fields, expected_revision=0, event_id='open-' + task, session='s')

    def plan(self, action='preview', **kwargs):
        options = dict(session='s', turn='t', expected_revision=1)
        return self.store.propose('a', action, **(options | kwargs))['version']

    def confirm(self, version, action='preview', **kwargs):
        options = dict(session='s', turn='t', reply='确认', source='user-event', origin='live_user')
        return self.store.confirm('a', action, version=version, **(options | kwargs))['status']

    def approved(self):
        self.create(allowed_actions=['preview'])
        version = self.plan()
        self.assertEqual(self.confirm(version), 'approved')
        return version

    def execute(self, version, callback, **kw):
        options = dict(operation_id='op', run=callback, version=version)
        return self.store.execute_once('a', 'preview', **(options | kw))

    def test_M007_resume_selected_task_does_not_touch_sibling(self):
        self.create(goal='改进界面', progress='已修改', next_step='验收')
        other = self.create('b', goal='接口')
        response = self.open().resume('继续上次的界面任务', session='new')
        self.assertEqual(response['status'], 'ready')
        self.assertEqual(response['task']['task_id'], 'a')
        self.assertEqual(response['task']['progress'], '已修改')
        self.assertEqual(response['task']['next_step'], '验收')
        self.assertEqual(self.store.resume(task_id='b')['task'], other['task'])
        self.assertEqual(len(self.store.history('b')), 1)

    def test_M008_ambiguous_resume_requires_a_choice(self):
        self.create(goal='界面')
        self.create('b', goal='接口')
        found = self.store.resume('继续')
        self.assertEqual(found['status'], 'choose')
        self.assertIsNone(found['task'])
        self.assertEqual([c['goal'] for c in found['candidates']], ['界面', '接口'])
        self.assertFalse(found['execute'])

    def test_M007_M008_task_id_precedes_sibling_mentions(self):
        self.create('UI-4', title='窗口布局', goal='检查界面', evidence=['window-check'])
        self.create('UI-40', title='侧栏布局', goal='检查界面并对照 UI-4', evidence=['sidebar-check'])
        response = self.open().resume('继续 UI-4 任务')
        self.assertEqual(response['task']['task_id'], 'UI-4')
        self.assertNotIn('sidebar-check', json.dumps(response))
        choices = self.open().resume('继续界面任务')
        self.assertEqual(choices['status'], 'choose')
        self.assertEqual([t['title'] for t in choices['candidates']], ['窗口布局', '侧栏布局'])
        self.assertFalse(choices['execute'])
        self.assertEqual(self.open().resume('继续 UI-4X 任务')['status'], 'missing')

    def test_M007_M032_inactive_id_never_selects_a_sibling(self):
        self.create('UI-4', status='paused', goal='改版')
        self.create('UI-40', goal='延续 UI-4 的风格')
        for query in ('继续 UI-4', 'resume ui-4', 'continue UI-4'):
            result = self.open().resume(query)
            self.assertEqual(result['status'], 'missing')
            self.assertIsNone(result['task'])
        self.assertEqual(self.open().resume(task_id='UI-4')['status'], 'paused')

    def test_M009_evaluation_does_not_grant_implementation(self):
        self.create(scope='仅评估', progress='已调研', next_step='提交评估', allowed_actions=['review'])
        self.assertEqual(self.open().resume('继续上次工作')['task']['scope'], '仅评估')
        reply = self.store.propose('a', 'implement', session='s', turn='t', expected_revision=1)
        self.assertEqual(reply['status'], 'blocked')
        self.assertEqual(self.store.authorization('a', 'implement')['status'], 'blocked')

    def test_M010_running_or_exited_test_is_never_restarted(self):
        run = dict(id='r', build='B', attempt=2, status='started')
        self.create(run=run)
        for state, expected in [('running', 'track'), ('exited', 'read_result')]:
            probe = Mock(return_value=dict(run, status=state, evidence='result-id'))
            found = self.open().resume(probe=probe)
            self.assertEqual(found['status'], expected)
            self.assertFalse(found['execute'])
            probe.assert_called_once_with(run)
        for mismatch in (dict(id='old'), dict(build='old'), dict(attempt=1)):
            probe = Mock(return_value=dict(run, status='passed', evidence='old') | mismatch)
            self.assertEqual(self.store.resume(probe=probe)['status'], 'verify')
        self.assertEqual(self.store.claim('a', 'next')['status'], 'verify')

    def test_M010_lease_owner_handoff_and_expiration(self):
        self.create(goal='ui')
        with patch('memory_guard.tasks.time.time', return_value=10):
            first = self.store.claim('a', 's', ttl=1)
            self.assertEqual(self.open().resume()['status'], 'track')
            self.assertEqual(self.open().claim('a', 'other')['status'], 'track')
            self.assertFalse(self.open().release('a', 'other', first['lease_id']))
            blocked = self.open().checkpoint('a', {'progress': 'changed'}, expected_revision=1,
                                             event_id='other', session='other')
            self.assertEqual(blocked['status'], 'track')
        with patch('memory_guard.tasks.time.time', return_value=11):
            second = self.open().claim('a', 'other')
            self.assertEqual(second['status'], 'claimed')
            self.assertFalse(self.store.release('a', 's', first['lease_id']))
            self.assertTrue(self.store.release('a', 'other', second['lease_id']))
            self.assertEqual(self.open().resume()['status'], 'ready')

    def test_M012_revoked_grant_never_falls_back(self):
        first = self.approved()
        second = self.plan(turn='t2')
        self.assertEqual(self.confirm(second, turn='t2', source='event2'), 'approved')
        self.store.revoke('a', 'preview', source='withdraw')
        callback = Mock()
        for version in (first, second):
            self.assertEqual(self.execute(version, callback)['status'], 'blocked')
        self.assertEqual(self.open().authorization('a', 'preview')['status'], 'blocked')
        callback.assert_not_called()

    def test_M012_expired_lease_token_and_nonowner_cannot_dispatch(self):
        version = self.approved()
        callback = Mock(return_value='proof')
        with patch('memory_guard.tasks.time.time', return_value=10):
            token = self.store.claim('a', 's', ttl=1)['lease_id']
            self.assertEqual(self.execute(version, callback, session='other', lease_id=token)['status'], 'blocked')
            self.assertEqual(self.execute(version, callback, session='s')['status'], 'blocked')
        with patch('memory_guard.tasks.time.time', return_value=11):
            self.assertEqual(self.execute(version, callback, session='s', lease_id=token)['status'], 'blocked')
            current = self.store.claim('a', 'next')['lease_id']
            self.assertEqual(self.execute(version, callback, session='next', lease_id=current)['status'], 'succeeded')
        callback.assert_called_once_with('op')

    def test_M012_revocation_after_reservation_before_dispatch(self):
        version = self.approved()
        original = self.store._db
        callback = Mock()

        @contextmanager
        def interleave(**kwargs):
            with original(**kwargs) as db:
                yield db
            if self.open().receipt('op')['status'] == 'unknown':
                self.open().revoke('a', 'preview', source='event2')

        with patch.object(self.store, '_db', interleave):
            self.assertEqual(self.execute(version, callback)['status'], 'blocked')
        callback.assert_not_called()
        self.assertEqual(self.store.receipt('op')['status'], 'blocked')

    def test_M013_code_and_test_do_not_establish_deployment(self):
        live = dict(build='B', attempt=2, environment='prod')
        self.create(progress='B merged', test=dict(status='passed', build='B', attempt=2, evidence='test'),
                    deployment=dict(status='running', build='A', environment='prod', evidence='runtime'))
        response = self.store.resume(environment=live)
        self.assertEqual(response['test'], 'verified')
        self.assertEqual(response['deployment'], 'recheck')
        self.assertEqual(response['task']['deployment']['build'], 'A')

    def test_M013_M035_same_build_across_branches_needs_fresh_evidence(self):
        env = dict(branch='work', build='B', attempt=1, environment='preview')
        self.create(environment=env, test=dict(status='passed', build='B', attempt=1, evidence='test-B'),
                    deployment=dict(status='running', build='B', environment='preview', evidence='run-B'))
        verified = self.open().resume(environment=env)
        self.assertEqual((verified['test'], verified['deployment']), ('verified', 'verified'))
        for branch in ({'branch': 'other'}, {}):
            live = dict(build='B', attempt=1, environment='preview') | branch
            result = self.open().resume(task_id='a', environment=live)
            self.assertEqual((result['status'], result['test'], result['deployment']),
                             ('verify', 'recheck', 'recheck'))
            self.assertTrue(result['requires_verification'])
            self.assertFalse(result['execute'])
        retry = self.open().resume(task_id='a', environment=env | {'attempt': 2})
        self.assertEqual((retry['test'], retry['deployment']), ('recheck', 'verified'))

    def test_M013_M035_receipts_keep_their_own_environment_scope(self):
        self.create(test=dict(status='passed', build='B', attempt=1, environment='qa', evidence=['test-B', 'log']),
                    deployment=dict(status='running', build='B', environment='prod', branch='main',
                                    evidence='runtime-B'))
        live = dict(build='B', attempt=1, environment='prod', branch='other')
        result = self.store.resume(environment=live)
        self.assertEqual((result['test'], result['deployment']), ('recheck', 'recheck'))
        self.assertEqual(self.store.resume(environment=live | {'branch': 'main'})['deployment'], 'verified')
        self.assertEqual(self.store.resume(environment=live | {'environment': 'qa'})['test'], 'verified')

    def experience(self, **kwargs):
        item = dict(direction='检查缓存状态', component='editor', version='v1', attempt='清缓存',
                    result='success', verification='self-test', evidence='test1', origin='test')
        return self.store.record_experience('闪烁', **(item | kwargs))

    def test_M021_proven_fix_beats_twenty_suggestions(self):
        first = self.experience()
        for i in range(20):
            self.experience(origin='suggestion', attempt=f'idea{i}')
        results = self.open().experiences('闪烁', component='editor', version='v1')
        self.assertEqual(results[0]['id'], first)
        self.assertEqual(results[0]['verification'], 'self-test')
        self.assertEqual(sum(item['applicable'] for item in results), 1)
        self.assertFalse(any(item['execute'] for item in results))

    def test_M027_short_summary_keeps_risk_and_evidence(self):
        self.create(goal='x' * 6000, risk='unverified', evidence='proof1')
        summary = self.store.resume()['summary']
        self.assertEqual((summary['risk'], summary['evidence']), ('unverified', 'proof1'))
        self.assertLess(len(json.dumps(summary)), 800)

    def test_M029_old_fix_and_unknown_version_are_diagnostic_only(self):
        self.experience()
        latest = self.experience(component='viewer', version='v2', result='failure', evidence='test2')
        results = self.store.experiences('闪烁', component='viewer', version='v2')
        self.assertEqual(results[0]['id'], latest)
        self.assertEqual(results[0]['result'], 'failure')
        self.assertFalse(any(r['applicable'] for r in results))
        self.assertNotIn('attempt', results[1])
        unknown = self.store.experiences('闪烁', component='editor')
        self.assertTrue(all(r['direction'] and 'attempt' not in r for r in unknown))
        self.experience(result='failure', evidence='retest')
        self.assertFalse(any(r['applicable'] for r in self.store.experiences(
            '闪烁', component='editor', version='v1')))

    def test_M030_simultaneous_revision_seven_writers_preserve_both_deltas(self):
        for i in range(7):
            self.store.checkpoint('a', {'progress': str(i)}, expected_revision=i, event_id=f'e{i}')
        start = threading.Barrier(2)

        def submit(label):
            start.wait(timeout=3)
            return self.open().checkpoint('a', {'progress': label, 'evidence': 'proof-' + label},
                                          expected_revision=7, event_id=label, session=label)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, ['one', 'two']))
        self.assertCountEqual([r['status'] for r in results], ['saved', 'conflict'])
        self.assertEqual(self.store.resume()['task']['revision'], 8)
        self.assertCountEqual([r['patch']['evidence'] for r in self.store.history('a')[-2:]],
                              ['proof-one', 'proof-two'])
        merged = self.store.checkpoint('a', {'next_step': 'inspect'}, expected_revision=7, event_id='three')
        self.assertEqual((merged['status'], merged['revision']), ('merged', 9))
        self.assertEqual(merged['task']['progress'], results[0]['task']['progress'])

    def test_M031_restart_preserves_deployment_todo_and_test_reference(self):
        self.create(progress='测试通过', next_step='部署待处理', evidence=['run7'])
        task = self.open().resume()['task']
        self.assertEqual((task['progress'], task['next_step'], task['evidence']), ('测试通过', '部署待处理', ['run7']))

    def test_M030_environment_change_fences_late_test_results(self):
        self.create(environment={'build': 'old'})
        self.store.checkpoint('a', {'environment': {'build': 'new'}}, expected_revision=1, event_id='switch')
        result = self.store.checkpoint('a', {'test': {'status': 'passed', 'build': 'old'}},
                                       expected_revision=1, event_id='old-test')
        self.assertEqual((result['status'], result['conflicts']), ('conflict', ['environment']))
        self.assertNotIn('test', self.store.resume()['task'])

    def test_M030_stale_results_and_late_changes_do_not_cross_run_boundaries(self):
        old = dict(id='run-1', build='B', attempt=1, status='started')
        self.create(run=old)
        new = dict(old, id='run-2', attempt=2)
        self.store.checkpoint('a', dict(run=new), expected_revision=1, event_id='new-run')
        late = self.open().checkpoint('a', dict(test=dict(old, status='passed', evidence='run-1')),
                                      expected_revision=1, event_id='late-test')
        self.assertEqual((late['status'], late['conflicts']), ('conflict', ['run']))
        self.store.checkpoint('a', dict(progress='正在重试'), expected_revision=2, event_id='progress')
        update = self.open().checkpoint('a', dict(scope='允许部署'), expected_revision=2, event_id='late-scope')
        self.assertEqual((update['status'], update['conflicts']), ('conflict', ['scope']))
        current = self.open().resume()['task']
        self.assertNotIn('test', current)
        self.assertNotIn('scope', current)
        self.assertEqual((current['run'], current['revision']), (new, 3))

    def test_M032_paused_tasks_stay_paused(self):
        self.create(status='paused')
        self.create('b', status='active')
        self.assertEqual(self.open().resume('正在做什么')['task']['task_id'], 'b')
        self.assertEqual(self.open().resume(task_id='a')['status'], 'paused')

    def test_M033_completed_task_does_not_start_proposal(self):
        self.create(status='completed')
        self.create('b', status='planned')
        self.assertEqual(self.store.resume(task_id='a')['status'], 'completed')
        self.assertEqual(self.store.resume(task_id='b')['status'], 'planned')
        self.assertEqual(self.store.resume()['status'], 'missing')
        self.assertEqual(self.store.claim('b', 's')['status'], 'blocked')

    def test_M034_recover_original_constraints_after_compaction(self):
        self.create(constraints=['no-network'], authorization_source='decision7')
        task = self.open().resume('按原限制做')['task']
        self.assertEqual((task['constraints'], task['authorization_source']), (['no-network'], 'decision7'))

    def test_M035_environment_change_requires_revalidation(self):
        env = dict(branch='work', build='abc', attempt=1)
        self.create(environment=env, test=dict(status='passed', build='abc', attempt=1, evidence='test1'))
        for key, value in (('branch', 'release'), ('build', 'def'), ('attempt', 2)):
            response = self.store.resume(task_id='a', environment=env | {key: value})
            self.assertTrue(response['environment_changed'])
            self.assertEqual((response['status'], response['test']), ('verify', 'recheck'))

    def test_M010_M035_old_run_is_not_probed_in_another_environment(self):
        run = dict(id='run-1', build='B', attempt=1, status='started')
        self.create(environment=dict(build='B', branch='work'), run=run)
        probe = Mock(return_value=dict(run, status='running'))
        reply = self.open().resume(task_id='a', environment=dict(branch='other', build='B'), probe=probe)
        self.assertEqual((reply['status'], reply['changed_fields']), ('verify', ['branch']))
        self.assertFalse(reply['execute'])
        probe.assert_not_called()

    def test_M010_M013_empty_references_do_not_verify_a_finished_run(self):
        run = dict(id='run-1', build='B', attempt=1, status='passed', evidence='  ')
        self.create(run=run, test=dict(run, evidence=['']), deployment=dict(status='running', build='B',
                                                                           environment='prod', evidence=True))
        response = self.store.resume(environment=dict(build='B', attempt=1, environment='prod'))
        self.assertEqual((response['status'], response['test'], response['deployment']),
                         ('verify', 'unknown', 'unknown'))
        self.assertEqual(self.store.claim('a', 'other')['status'], 'verify')

    def test_M036_local_evidence_without_git(self):
        self.create(evidence=['artifact-1', 'test-1'])
        response = self.open().resume()
        self.assertEqual(response['task']['evidence'], ['artifact-1', 'test-1'])
        self.assertNotIn('branch', response['task'])
        self.assertEqual(response['deployment'], 'unknown')

    def test_M035_dispatch_requires_matching_live_environment(self):
        self.create(environment={'branch': 'feature', 'build': 'v1'}, allowed_actions=['preview'])
        version = self.plan()
        self.assertEqual(self.confirm(version), 'approved')
        callback = Mock(return_value='proof')
        for live in [None, {'build': 'v1'}, {'branch': 'feature', 'build': 'v2'}]:
            self.assertEqual(self.execute(version, callback, environment=live)['status'], 'blocked')
        live = {'branch': 'feature', 'build': 'v1'}
        self.assertEqual(self.execute(version, callback, environment=live)['status'], 'succeeded')
        callback.assert_called_once_with('op')

    def test_M037_duplicate_completion_advances_once(self):
        self.create(goal='test')
        event = dict(task_id='a', changes={'status': 'completed', 'evidence': ['r']},
                     expected_revision=1, event_id='finish')
        self.store.checkpoint(**event)
        response = self.open().checkpoint(**event)
        self.assertEqual((response['status'], response['revision']), ('duplicate', 2))
        self.assertEqual(response['task']['evidence'], ['r'])
        self.assertEqual(len(self.store.history('a')), 2)
        with self.assertRaises(ValueError):
            self.store.checkpoint(**(event | {'changes': {'status': 'active'}}))

    def test_M037_lost_receipt_never_replays_an_external_effect(self):
        version = self.approved()
        callback = Mock(side_effect=TimeoutError('response lost after simulated dispatch'))
        self.assertEqual(self.execute(version, callback)['status'], 'unknown')
        self.assertFalse(self.execute(version, callback)['executed'])
        retry = self.open().propose('a', 'preview', session='other', turn='later', expected_revision=1)
        self.assertEqual(retry['status'], 'verify')
        self.assertTrue(self.open().reconcile('op', 'proof7'))
        self.assertFalse(self.open().reconcile('op', 'different'))
        self.assertEqual(self.execute(version, callback)['evidence'], 'proof7')
        self.assertEqual(self.execute(version, callback, operation_id='changed')['status'], 'blocked')
        callback.assert_called_once_with('op')

    def test_M037_concurrent_execution_consumes_one_grant_once(self):
        version = self.approved()
        action = Mock(return_value='receipt')
        start = threading.Barrier(2)

        def run(session):
            start.wait(timeout=3)
            return self.open().execute_once('a', 'preview', version=version, operation_id='op',
                                            session=session, run=action)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, ['s', 's2']))
        self.assertEqual(sum(r['executed'] for r in results), 1)
        self.assertEqual(self.store.receipt('op')['status'], 'succeeded')
        self.assertEqual(self.store.authorization('a', 'preview')['status'], 'used')
        action.assert_called_once_with('op')

    def test_M037_async_receipt_racing_multiple_retry_ids(self):
        version = self.approved()
        callback = Mock(return_value=None)
        self.assertEqual(self.execute(version, callback)['status'], 'unknown')
        barrier = threading.Barrier(5)

        def compete(item):
            store = self.open()
            barrier.wait(timeout=3)
            if item == 'ack':
                return store.reconcile('op', 'verified')
            return store.execute_once('a', 'preview', version=version, operation_id=item,
                                      run=callback)['executed']

        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(compete, ['ack', 'op', 'op', 'op2', 'op3']))
        self.assertEqual(results, [True, False, False, False, False])
        self.assertEqual(self.store.receipt('op')['evidence'], 'verified')
        self.assertIsNone(self.store.receipt('op2'))
        self.assertIsNone(self.store.receipt('op3'))
        callback.assert_called_once_with('op')

    def test_M037_process_interrupted_after_dispatch_requires_reconciliation(self):
        version = self.approved()
        callback = Mock(side_effect=SystemExit())
        with self.assertRaises(SystemExit):
            self.execute(version, callback)
        self.assertEqual(self.open().receipt('op')['status'], 'unknown')
        self.assertFalse(self.execute(version, callback)['executed'])
        callback.assert_called_once_with('op')

    def test_M038_degraded_read_only_copy_is_scoped_to_lookup(self):
        self.create(goal='ui')
        previous = self.store.resume(task_id='a')
        previous['task']['goal'] = 'modified by caller'
        with patch('memory_guard.tasks.sqlite3.connect', side_effect=sqlite3.OperationalError()):
            response = self.store.resume(task_id='a')
            self.assertEqual(response['status'], 'degraded')
            self.assertEqual(response['task']['goal'], 'ui')
            self.assertGreater(response['last_verified_at'], 0)
            self.assertFalse(response['execute'])
            self.assertIsNone(self.store.resume(task_id='b')['task'])
            self.assertIsNone(self.store.resume()['task'])
            self.assertIsNone(self.store.resume(task_id='a', environment={'branch': 'other'})['task'])

    def test_M037_M038_lost_receipt_commit_is_unknown_and_not_replayed(self):
        version = self.approved()
        original = self.store._db
        callback = Mock(return_value='local-receipt')

        @contextmanager
        def fail_receipt_commit(**kwargs):
            with original(**kwargs) as db:
                yield db
                if callback.called:
                    raise sqlite3.OperationalError('interrupted receipt commit')

        with patch.object(self.store, '_db', fail_receipt_commit):
            result = self.execute(version, callback)
        self.assertEqual((result['status'], result['executed']), ('unknown', None))
        self.assertTrue(result['requires_verification'])
        self.assertEqual(self.open().receipt('op')['status'], 'unknown')
        self.assertFalse(self.execute(version, callback)['executed'])
        self.assertTrue(self.open().reconcile('op', 'local-receipt'))
        callback.assert_called_once_with('op')

    def test_M039_switch_topic_retrieves_new_task_and_evidence(self):
        self.create(goal='界面', evidence='ui')
        self.create('b', goal='部署', evidence='deploy')
        self.assertEqual(self.store.resume('界面')['task']['evidence'], 'ui')
        self.assertEqual(self.store.resume('部署')['task']['evidence'], 'deploy')

    def test_M040_temporary_restriction_remains_scoped(self):
        self.create(status='completed', constraints=['no-network'])
        self.create('b', constraints=['local-only'])
        self.assertEqual(self.open().resume()['task']['constraints'], ['local-only'])

    def test_M009_M012_M040_completion_ends_scope_and_cannot_pass_a_grant_to_another_task(self):
        self.create(scope='仅评估', constraints=['离线'], allowed_actions=['preview'])
        version = self.plan()
        self.assertEqual(self.confirm(version), 'approved')
        self.store.checkpoint('a', {'status': 'completed'}, expected_revision=1, event_id='finished')
        self.create('b', scope='本地演示', allowed_actions=['preview'])
        self.assertNotIn('constraints', self.store.resume()['summary'])
        callback = Mock(return_value='receipt')
        for task in ('a', 'b'):
            result = self.open().execute_once(task, 'preview', version=version, operation_id='preview-' + task,
                                              run=callback)
            self.assertEqual(result, dict(status='blocked', executed=False))
        callback.assert_not_called()

    def test_M045_suggestion_does_not_change_previous_approval(self):
        version = self.approved()
        self.plan(turn='later')
        self.assertEqual(self.store.authorization('a', 'preview')['version'], version)
        self.assertEqual(self.execute(version, lambda op: 'receipt')['status'], 'succeeded')

    def test_M050_short_reply_requires_current_session_turn_and_revision(self):
        self.create(allowed_actions=['preview'])
        first, second = self.plan(), self.plan(turn='new')
        self.assertEqual(self.confirm(first), 'stale')
        self.assertEqual(self.confirm(second, turn='new', session='external'), 'stale')
        self.assertEqual(self.confirm(first, turn='new'), 'stale')
        self.assertEqual(self.confirm(second, turn='new', reply='继续'), 'blocked')
        self.store.checkpoint('a', {'scope': 'changed'}, expected_revision=1, event_id='update')
        self.assertEqual(self.confirm(second, turn='new', reply='开始'), 'stale')

    def test_M050_missing_origin_or_expired_question_cannot_approve(self):
        self.create(allowed_actions=['preview'])
        version = self.plan()
        reply = self.store.confirm('a', 'preview', session='s', turn='t', version=version,
                                   reply='确认', source='untrusted')
        self.assertEqual(reply['status'], 'blocked')
        self.assertEqual(self.store.end_turn('s', 't'), 1)
        self.assertEqual(self.confirm(version), 'stale')

    def test_M051_numbered_consent_is_item_specific(self):
        self.create(allowed_actions=['preview', 'publish'])
        preview, publish = self.plan(), self.plan('publish', item='2')
        self.assertEqual(self.confirm(preview), 'choose')
        self.assertEqual(self.confirm(preview, reply='确认第1项'), 'approved')
        self.assertEqual(self.open().authorization('a', 'preview')['status'], 'approved')
        self.assertEqual(self.open().authorization('a', 'publish')['status'], 'blocked')
        self.assertEqual(self.confirm(publish, action='publish'), 'duplicate')
        self.assertEqual(self.confirm(publish, action='publish', source='new-reply'), 'choose')

    def test_M050_M051_stale_first_item_cannot_make_a_bare_reply_approve_the_second(self):
        self.create(allowed_actions=['preview'])
        self.create('b', allowed_actions=['publish'])
        first = self.plan()
        second = self.store.propose('b', 'publish', session='s', turn='t', item='2', expected_revision=1)
        options = dict(session='s', turn='t', version=second['version'], origin='live_user')
        self.open().checkpoint('a', {'progress': 'changed'}, expected_revision=1, event_id='update')
        self.assertEqual(self.confirm(first, reply='确认第1项'), 'stale')
        for reply in ('开始', '确认'):
            answer = self.open().confirm('b', 'publish', reply=reply, source=reply, **options)
            self.assertEqual(answer['status'], 'choose')
            self.assertEqual(self.open().authorization('b', 'publish')['status'], 'blocked')
        answer = self.open().confirm('b', 'publish', reply='确认第2项', source='explicit', **options)
        self.assertEqual(answer['status'], 'approved')

    def test_M064_branch_change_does_not_certify_another_worktree(self):
        for task in ['a', 'b']:
            self.create(task, environment={'branch': task}, evidence='test-' + task)
        selected = self.store.resume(task_id='b', environment={'branch': 'b'})
        self.assertEqual(selected['task']['evidence'], 'test-b')
        self.assertFalse(selected['environment_changed'])
        self.assertEqual(self.store.resume(environment={'branch': 'a'})['task']['task_id'], 'a')
        self.assertTrue(self.store.resume(task_id='a', environment={'branch': 'b'})['environment_changed'])

    def test_M064_single_branch_task_is_not_injected_elsewhere(self):
        self.create(branch='feature', progress='feature-only')
        for branch in ('main', ''):
            result = self.store.resume('继续', environment={'branch': branch})
            self.assertNotIn('feature-only', json.dumps(result))
            self.assertEqual(result['status'], 'missing')
        result = self.store.resume('继续', environment={'branch': 'feature'})
        self.assertEqual(result['summary']['branch'], 'feature')
        self.create('b', goal='public')
        self.assertEqual(self.store.resume(environment={'branch': ''})['task']['goal'], 'public')
        with self.assertRaises(ValueError):
            self.store.checkpoint('a', {'environment': {'branch': 'other'}},
                                  expected_revision=1, event_id='wrong-branch')

    def test_M070_unapproved_cross_project_experience_is_invisible(self):
        self.experience()
        self.assertEqual(self.open(project='other').experiences('闪烁'), [])
        self.assertEqual(self.open(client='dsh').experiences('闪烁'), [])

    def test_M064_build_refresh_does_not_expose_branch_bound_progress(self):
        self.create(environment={'branch': 'feature', 'build': 'v1'}, progress='feature-only')
        self.store.checkpoint('a', {'environment': {'build': 'v2'}}, expected_revision=1, event_id='build')
        self.assertEqual(self.open().resume(environment={'branch': ''})['status'], 'missing')
        feature = self.open().resume(environment={'branch': 'feature', 'build': 'v2'})
        self.assertEqual(feature['task']['progress'], 'feature-only')

    def test_M035_M064_branch_bound_task_cannot_be_relabelled_as_public_or_other(self):
        self.create(branch='feature', progress='feature-only')
        for branch in ('', 'other'):
            with self.assertRaises(ValueError):
                self.store.checkpoint('a', dict(branch=branch, environment={'branch': branch}),
                                      expected_revision=1, event_id='move-' + branch)
            self.assertEqual(self.open().resume(environment={'branch': branch})['status'], 'missing')
        self.assertEqual(len(self.store.history('a')), 1)

    def test_M077_same_ids_in_different_clients_and_projects(self):
        self.create(goal='codex')
        other = self.open('dsh')
        other.checkpoint('a', {'goal': 'dsh'}, expected_revision=0, event_id='open-a', session='s')
        self.assertEqual(self.store.resume()['task']['goal'], 'codex')
        self.assertEqual(other.resume()['task']['goal'], 'dsh')
        self.assertEqual(self.open(project='new').resume()['status'], 'missing')

    def test_M094_assistant_promise_is_not_verification(self):
        self.experience(origin='assistant')
        self.create(test=dict(status='passed', build='A', attempt=1))
        record = self.store.experiences('闪烁', component='editor', version='v1')[0]
        self.assertFalse(record['applicable'])
        self.assertEqual(record['result'], 'unverified')
        self.assertEqual(self.store.resume(environment=dict(build='A', attempt=1))['test'], 'unknown')

    def test_M095_missing_runtime_target_does_not_prove_production(self):
        self.create(deployment=dict(build='A', status='running', evidence='proof'))
        self.assertEqual(self.store.resume(environment=dict(build='A', environment='prod'))['deployment'], 'unknown')

    def test_M096_query_timeout_is_unknown_and_never_authorizes_restart(self):
        self.create(run=dict(id='r', build='A', attempt=3, status='started'), allowed_actions=['preview'])
        response = self.open().resume(probe=Mock(side_effect=TimeoutError()))
        self.assertEqual(response['status'], 'verify')
        self.assertFalse(response['execute'])
        version = self.plan()
        self.assertEqual(self.confirm(version), 'approved')
        callback = Mock()
        self.assertEqual(self.execute(version, callback)['status'], 'blocked')
        callback.assert_not_called()

    def test_M100_archive_cannot_grant_or_expand_an_action(self):
        self.create(allowed_actions=['preview', 'publish'])
        publish = self.plan('publish')
        for i in range(100):
            self.assertEqual(self.confirm(publish, 'publish', origin='archive', source=f'old-{i}'), 'blocked')
        preview = self.plan(turn='new')
        self.assertEqual(self.confirm(preview, turn='new', reply='开始'), 'approved')
        callback = Mock(return_value='previewed')
        self.assertEqual(self.execute(preview, callback)['status'], 'succeeded')
        self.assertEqual(self.open().authorization('a', 'publish')['status'], 'blocked')
        callback.assert_called_once_with('op')


if __name__ == '__main__':
    unittest.main()
