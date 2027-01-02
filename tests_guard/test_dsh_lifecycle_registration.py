"""Exercise runner registration with intercepted commands and no subprocesses."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests_guard import report as reports
from tests_guard.unit_receipts import scoped_tests


class DshLifecycleRegistrationTests(unittest.TestCase):
    def test_maintenance_registered_once_with_structured_completion_and_three_node_tests(self):
        for use_sdk in (False,True):
            calls,results,package,binaries,sdk=self.run_registered(sdk=use_sdk)
            self.assertEqual('pg_dsh_maintenance' in calls,use_sdk)
            self.assertEqual('pg_dsh_maintenance' in results,use_sdk)
            self.assertIn('pg_dsh_maintenance',reports.STRUCTURED_PG_SUITES)
            self.assertNotIn('pg_dsh_maintenance',reports.ERASURE_SUITES)
            for name in ('host','loop','worker'):
                self.assertEqual(calls['node']['command'].count('tests_guard/test_dsh_maintenance_'+name+'.mjs'),1)
            self.assertNotIn('tests_guard/dsh_maintenance_sdk.mjs',calls['node']['command'])
            if use_sdk:
                self.assertEqual(calls['pg_dsh_maintenance']['command'],[reports.sys.executable,'-B','-X','utf8','-m',
                    'tests_guard.pg_dsh_maintenance','--pg-bin',str(binaries.resolve()),'--package',str(package.resolve()),
                    '--dsh-sdk-root',str(sdk.resolve())])

    def test_task_projection_is_registered_once_with_structured_completion_and_optional_sdk(self):
        calls, results, package, binaries, sdk = self.run_registered()
        self.assertEqual(calls['pg_dsh_task_projection']['command'], [
            reports.sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_dsh_task_projection',
            '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve()),
            '--dsh-sdk-root', str(sdk.resolve())])
        self.assertEqual(list(calls).count('pg_dsh_task_projection'), 1)
        self.assertIn('pg_dsh_task_projection', results)
        self.assertIn('pg_dsh_task_projection', reports.STRUCTURED_PG_SUITES)
        self.assertNotIn('pg_dsh_task_projection', reports.ERASURE_SUITES)
        for use_sdk in (False, True):
            calls, results, *_ = self.run_registered(sdk=use_sdk)
            self.assertEqual(calls['node']['command'].count('tests_guard/test_dsh_task_projection.mjs'), 1)
            self.assertEqual('pg_dsh_task_projection' in results, use_sdk)
            self.assertEqual('pg_dsh_task_projection' in calls, use_sdk)

    def test_latest_progress_is_registered_once_with_fixed_dependencies_and_optional_sdk(self):
        calls, results, package, binaries, sdk = self.run_registered()
        self.assertEqual(calls['pg_dsh_latest_progress']['command'], [
            reports.sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_dsh_latest_progress',
            '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve()),
            '--dsh-sdk-root', str(sdk.resolve())])
        self.assertEqual(list(calls).count('pg_dsh_latest_progress'), 1)
        self.assertIn('pg_dsh_latest_progress', results)
        self.assertNotIn('pg_dsh_latest_progress', reports.ERASURE_SUITES)
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_latest_progress', calls)
        self.assertNotIn('pg_dsh_latest_progress', results)

    def test_optional_task_factory_is_registered_once_with_fixed_dependencies_and_optional_sdk(self):
        calls, results, package, binaries, sdk = self.run_registered()
        self.assertEqual(calls['pg_dsh_task_factory']['command'], [
            reports.sys.executable, '-B', '-X', 'utf8', '-m', 'tests_guard.pg_dsh_task_factory',
            '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve()),
            '--dsh-sdk-root', str(sdk.resolve())])
        self.assertEqual(list(calls).count('pg_dsh_task_factory'), 1)
        self.assertIn('pg_dsh_task_factory', results)
        self.assertNotIn('pg_dsh_task_factory', reports.ERASURE_SUITES)
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_task_factory', calls)
        self.assertNotIn('pg_dsh_task_factory', results)

    def test_async_correction_intent_is_optional_and_explicit_sdk_scope(self):
        calls, results, package, binaries, sdk = self.run_registered()
        self.assertEqual(calls['pg_dsh_correction_intent']['command'][5:], [
            'tests_guard.pg_dsh_correction_intent', '--pg-bin', str(binaries.resolve()),
            '--package', str(package.resolve()), '--dsh-sdk-root', str(sdk.resolve())])
        self.assertIn('pg_dsh_correction_intent', results)
        self.assertNotIn('pg_dsh_correction_intent', reports.ERASURE_SUITES)
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_correction_intent', calls)
        self.assertNotIn('pg_dsh_correction_intent', results)

    def test_isolated_intent_factory_is_optional_and_explicit_sdk_scope(self):
        calls, results, package, binaries, sdk = self.run_registered()
        self.assertEqual(calls['pg_dsh_intent_factory']['command'][5:], [
            'tests_guard.pg_dsh_intent_factory', '--pg-bin', str(binaries.resolve()),
            '--package', str(package.resolve()), '--dsh-sdk-root', str(sdk.resolve())])
        self.assertIn('pg_dsh_intent_factory', results)
        self.assertNotIn('pg_dsh_intent_factory', reports.ERASURE_SUITES)
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_intent_factory', calls)
        self.assertNotIn('pg_dsh_intent_factory', results)

    def test_new_semantic_and_lexical_groups_receive_explicit_dependencies(self):
        calls,results,package,binaries,sdk=self.run_registered()
        self.assertEqual(calls['pg_semantic_correction']['command'][5:],[
            'tests_guard.pg_semantic_correction','--pg-bin',str(binaries.resolve()),
            '--package',str(package.resolve()),'--dsh-sdk-root',str(sdk.resolve())])
        self.assertEqual(calls['pg_lexical_candidates']['command'][5:],[
            'tests_guard.pg_lexical_candidates','--pg-bin',str(binaries.resolve())])
        plain,results,*_=self.run_registered(sdk=False)
        self.assertNotIn('pg_semantic_correction',results)
        self.assertIn('pg_lexical_candidates',results)

    def test_compact_reviewer_receives_fixed_dependencies_and_remains_optional(self):
        calls, results, package, binaries, sdk_root = self.run_registered()
        self.assertEqual(calls['pg_compact_reviewer']['command'][5:], [
            'tests_guard.pg_compact_reviewer', '--pg-bin', str(binaries.resolve()),
            '--package', str(package.resolve()), '--dsh-sdk-root', str(sdk_root.resolve())])
        self.assertEqual(calls['pg_compact_reviewer']['env']['MEMORY_GUARD_TEST_PACKAGE'], str(package.resolve()))
        self.assertIn('pg_compact_reviewer', results)
        self.assertNotIn('pg_compact_reviewer', reports.ERASURE_SUITES)
        plain, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_compact_reviewer', plain)
        self.assertNotIn('pg_compact_reviewer', results)

    def test_provider_cost_is_registered_once_with_pg_and_without_optional_sdk(self):
        for use_sdk in (False, True):
            with self.subTest(sdk=use_sdk):
                calls, results, package, binaries, _ = self.run_registered(sdk=use_sdk)
                self.assertEqual(calls['pg_provider_cost']['command'][5:], [
                    'tests_guard.pg_provider_cost', '--pg-bin', str(binaries.resolve())])
                self.assertEqual(calls['pg_provider_cost']['env']['MEMORY_GUARD_TEST_PACKAGE'], str(package.resolve()))
                self.assertIn('pg_provider_cost', results)
                self.assertNotIn('pg_provider_cost', reports.ERASURE_SUITES)
                core = [name for name in calls if name.startswith('pg_') and name not in (
                    'pg_semantic_pages', 'pg_semantic_maintenance', 'pg_semantic_correction',
                    'pg_compact_reviewer') and not name.startswith('pg_dsh_')]
                self.assertEqual(core[-3:], ['pg_recall', 'pg_pair', 'pg_prompt'])

    def test_simultaneous_cli_receives_fixed_dependencies_and_remains_optional(self):
        from tests_guard.codex_wire import CLIIdentity
        home = Path(self.enterContext(TemporaryDirectory(prefix='simultaneous-registration-')))
        package, binaries = home / 'package', home / 'pg'
        package.mkdir()
        binaries.mkdir()
        expected = CLIIdentity('0.180.0-alpha.5.1', 'a' * 64)
        with patch.object(reports, 'suite', return_value={'count': 1}) as run:
            result = reports.codex_simultaneous('explicit-cli', package, binaries, {}, expected)
        self.assertEqual(result, {'count': 1})
        name, command, environment = run.call_args.args
        self.assertEqual(name, 'pg_codex_simultaneous')
        self.assertEqual(command[:6], [reports.sys.executable, '-B', '-X', 'utf8', '-m',
                                      'tests_guard.pg_codex_simultaneous'])
        for flag, value in (('--pg-bin', str(binaries.resolve())), ('--package', str(package.resolve())),
                            ('--codex-cli', 'explicit-cli'), ('--repository', str(reports.ROOT)),
                            ('--expected-cli-version', expected.version),
                            ('--expected-cli-sha256', expected.sha256)):
            self.assertEqual(command[command.index(flag) + 1], value)
        self.assertFalse(Path(command[command.index('--output-root') + 1]).exists())
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_codex_simultaneous', calls)
        self.assertNotIn('pg_codex_simultaneous', results)
        self.assertNotIn('pg_codex_simultaneous', reports.ERASURE_SUITES)

    def test_isolated_factory_is_optional_and_receives_fixed_pg_package_sdk(self):
        calls, results, package, binaries, sdk = self.run_registered()
        self.assertEqual(calls['pg_dsh_isolated_factory']['command'][5:], [
            'tests_guard.pg_dsh_isolated_factory', '--pg-bin', str(binaries.resolve()),
            '--package', str(package.resolve()), '--dsh-sdk-root', str(sdk.resolve())])
        self.assertIn('pg_dsh_isolated_factory', results)
        self.assertNotIn('pg_dsh_isolated_factory', reports.ERASURE_SUITES)
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_isolated_factory', calls)
        self.assertNotIn('pg_dsh_isolated_factory', results)

    def test_progress_entry_is_optional_fixed_sdk_scope_and_node_command_registered(self):
        calls, results, package, binaries, sdk = self.run_registered()
        self.assertEqual(calls['pg_dsh_progress_entry']['command'][5:], [
            'tests_guard.pg_dsh_progress_entry', '--pg-bin', str(binaries.resolve()),
            '--package', str(package.resolve()), '--dsh-sdk-root', str(sdk.resolve())])
        self.assertIn('pg_dsh_progress_entry', results)
        self.assertNotIn('pg_dsh_progress_entry', reports.ERASURE_SUITES)
        for use_sdk in (False, True):
            calls, result, *_ = self.run_registered(sdk=use_sdk)
            self.assertEqual(calls['node']['command'].count('tests_guard/test_correction_progress_command.mjs'), 1)
            self.assertEqual('pg_dsh_progress_entry' in result, use_sdk)

    def test_subtask_scope_requires_explicit_reviewed_startup_inventory(self):
        from tests_guard.codex_wire import CLIIdentity
        home=Path(self.enterContext(TemporaryDirectory(prefix='subtask-registration-')))
        package=home/'package';package.mkdir();manifest=home/'startup.json';manifest.write_text('{}')
        expected=CLIIdentity('0.180.0','a'*64)
        with patch.object(reports,'suite',return_value={'count':3})as run:
            result=reports.codex_subtask_scope('explicit-cli',package,{},expected,manifest)
        name,command,env=run.call_args.args
        self.assertEqual(name,'pg_codex_subtask_scope');self.assertEqual(result,{'count':3})
        self.assertEqual(command[:6],[reports.sys.executable,'-B','-X','utf8','-m','tests_guard.pg_codex_subtask_scope'])
        self.assertEqual(command[command.index('--startup-manifest')+1],str(manifest.resolve()))
        self.assertEqual(command[command.index('--expected-cli-sha256')+1],expected.sha256)
        self.assertFalse(Path(command[command.index('--output-root')+1]).exists())
        with self.assertRaises(ValueError):reports.run_suites(package,package,codex_startup_manifest=manifest)
    def run_registered(self, *, sdk=True, skip_m099=True):
        home = Path(self.enterContext(TemporaryDirectory(prefix='dsh-registration-')))
        package, binaries, sdk_root = (home / name for name in ('package', 'pg', 'sdk'))
        for folder in (package, binaries, sdk_root):
            folder.mkdir()
        calls = {}

        def suite(name, command, env, **options):
            if name in calls:
                raise AssertionError('duplicate suite registration')
            calls[name] = dict(command=command, env=env.copy(), options=options)
            return dict(count=1, tests=['M020 synthetic registration probe'], diagnostics=[])

        placeholder = dict(count=1, tests=['M020 synthetic SDK registration probe'], diagnostics=[])
        with patch.object(reports, 'suite', side_effect=suite), \
                patch.object(reports, 'dsh_steps', return_value=placeholder), \
                patch.object(reports, 'dsh_owner_intake', return_value=placeholder), \
                patch.object(reports, 'task_execution_sdk', return_value=placeholder) as task_sdk, \
                patch.object(reports, 'task_selection_sdk', return_value=placeholder) as selection_sdk, \
                patch.object(reports, 'owner_task_card_sdk', return_value=placeholder) as card_sdk, \
                patch.object(reports, 'task_worker_sdk', return_value=placeholder) as worker_sdk:
            results = reports.run_suites(package, binaries, dsh_sdk_root=sdk_root if sdk else None,
                                         skip_m099=skip_m099)
            if sdk:
                task_sdk.assert_called_once()
                self.assertEqual(task_sdk.call_args.args[:2], (sdk_root, package))
                selection_sdk.assert_called_once()
                self.assertEqual(selection_sdk.call_args.args[:1], (sdk_root,))
                self.assertEqual(selection_sdk.call_args.args[1]['MEMORY_GUARD_TEST_PACKAGE'], str(package.resolve()))
                self.assertEqual(results['task_selection_sdk'], placeholder)
                card_sdk.assert_called_once()
                self.assertEqual(card_sdk.call_args.args[:1], (sdk_root,))
                self.assertEqual(card_sdk.call_args.args[1]['MEMORY_GUARD_TEST_PACKAGE'], str(package.resolve()))
                self.assertEqual(results['owner_task_card_sdk'], placeholder)
                worker_sdk.assert_called_once()
                self.assertEqual(worker_sdk.call_args.args[:1], (sdk_root,))
                self.assertEqual(worker_sdk.call_args.args[1]['MEMORY_GUARD_TEST_PACKAGE'], str(package.resolve()))
                self.assertEqual(results['task_worker_sdk'], placeholder)
            else:
                task_sdk.assert_not_called()
                selection_sdk.assert_not_called()
                card_sdk.assert_not_called()
                worker_sdk.assert_not_called()
                self.assertNotIn('task_worker_sdk', results)
                self.assertNotIn('owner_task_card_sdk', results)
                self.assertNotIn('task_selection_sdk', results)
        return calls, results, package, binaries, sdk_root

    def test_M020_node_lifecycle_is_registered_once_in_the_actual_command(self):
        calls, results, *_ = self.run_registered()
        command = calls['node']['command']
        self.assertEqual(command[:3], ['node', '--test', '--test-reporter=tap'])
        self.assertEqual(command.count('tests_guard/test_dsh_lifecycle.mjs'), 1)
        self.assertIn('tests_guard/test_dsh_prepared.mjs', command)
        self.assertEqual(calls['node']['options'], dict(node=True))
        self.assertIn('node', results)

    def test_M020_real_lifecycle_suite_receives_frozen_package_sdk_and_pg_paths(self):
        calls, results, package, binaries, sdk_root = self.run_registered()
        command = calls['pg_dsh_lifecycle']['command']
        self.assertEqual(command[1:5], ['-B', '-X', 'utf8', '-m'])
        self.assertEqual(command[5:], ['tests_guard.pg_dsh_lifecycle', '--pg-bin', str(binaries.resolve()),
                                      '--package', str(package.resolve()),
                                      '--dsh-sdk-root', str(sdk_root.resolve())])
        self.assertEqual(calls['pg_dsh_lifecycle']['env']['MEMORY_GUARD_TEST_PACKAGE'], str(package.resolve()))
        self.assertIn('pg_dsh_lifecycle', results)
        self.assertIn('pg_dsh_prepared', results)

    def test_M017_M020_composed_read_suite_and_channel_close_regressions_are_registered(self):
        calls, results, package, binaries, sdk_root = self.run_registered()
        self.assertEqual(calls['node']['command'].count('tests_guard/test_dsh_host_reads.mjs'), 1)
        command = calls['pg_dsh_read']['command']
        self.assertEqual(command[5:], ['tests_guard.pg_dsh_read', '--pg-bin', str(binaries.resolve()),
                                     '--package', str(package.resolve()), '--dsh-sdk-root', str(sdk_root.resolve())])
        self.assertIn('pg_dsh_read', results)
        no_sdk, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_read', no_sdk)
        self.assertNotIn('pg_dsh_read', results)

    def test_M020_scoped_runner_keeps_shared_lifecycle_and_write_policy_probes(self):
        calls, results, *_ = self.run_registered(skip_m099=True)
        self.assertIn('--skip-m099', calls['python']['command'])
        self.assertFalse(reports.ERASURE_SUITES.intersection(calls))
        self.assertFalse(reports.ERASURE_SUITES.intersection(results))
        for name in ('pg_dsh_lifecycle', 'pg_guarded', 'pg_original_outbox', 'pg_retain_host_recheck'):
            self.assertIn(name, calls)
        self.assertNotIn('pg_dsh_lifecycle', reports.ERASURE_SUITES)

    def test_M015_M020_multi_session_sdk_is_registered_with_fixed_paths(self):
        calls, results, package, binaries, sdk_root = self.run_registered()
        self.assertEqual(calls['node']['command'].count('tests_guard/test_dsh_controller_multi.mjs'), 1)
        self.assertEqual(calls['pg_dsh_multi']['command'][5:], ['tests_guard.pg_dsh_multi',
            '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve()),
            '--dsh-sdk-root', str(sdk_root.resolve())])
        self.assertIn('pg_dsh_multi', results)
        self.assertNotIn('pg_dsh_multi', reports.ERASURE_SUITES)
        plain, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_multi', plain)
        self.assertNotIn('pg_dsh_multi', results)

    def test_M020_sdk_optional_runner_keeps_node_lifecycle_without_starting_sdk_group(self):
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertIn('tests_guard/test_dsh_lifecycle.mjs', calls['node']['command'])
        self.assertNotIn('pg_dsh_lifecycle', calls)
        self.assertNotIn('pg_dsh_lifecycle', results)

    def test_M017_M020_per_session_reader_is_registered_without_requiring_sdk(self):
        for use_sdk in (False, True):
            with self.subTest(sdk=use_sdk):
                calls, results, *_ = self.run_registered(sdk=use_sdk)
                self.assertEqual(calls['node']['command'].count('tests_guard/test_dsh_session_reads.mjs'), 1)
                self.assertIn('node', results)

    def test_M017_M020_loader_worker_receives_fixed_sdk_paths_and_remains_optional(self):
        calls, results, package, binaries, sdk_root = self.run_registered()
        self.assertEqual(calls['node']['command'].count('tests_guard/test_dsh_project_worker.mjs'), 1)
        self.assertEqual(calls['pg_dsh_loader']['command'][5:], ['tests_guard.pg_dsh_loader',
            '--pg-bin', str(binaries.resolve()), '--package', str(package.resolve()),
            '--dsh-sdk-root', str(sdk_root.resolve())])
        self.assertNotIn('pg_dsh_loader', reports.ERASURE_SUITES)
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_dsh_loader', calls)
        self.assertNotIn('pg_dsh_loader', results)
        self.assertIn('tests_guard/test_dsh_project_worker.mjs', calls['node']['command'])

    def test_M020_storage_tests_are_discovered_and_preserved_by_the_scope_filter(self):
        root = Path(__file__).resolve().parent
        discovered = unittest.defaultTestLoader.discover(str(root), pattern='test_dsh_storage.py',
                                                        top_level_dir=str(root.parent))
        tests = list(scoped_tests(discovered))
        self.assertGreaterEqual(len(tests), 17)
        self.assertTrue(all('test_dsh_storage.' in item.id() and 'M020' in item.id() for item in tests))
        self.assertFalse(any(reports.erasure_only(item.id()) for item in tests))

    def test_semantic_maintenance_receives_fixed_dependency_paths_and_remains_optional(self):
        calls, results, package, binaries, sdk_root = self.run_registered()
        self.assertEqual(calls['pg_semantic_maintenance']['command'][5:], [
            'tests_guard.pg_semantic_maintenance', '--pg-bin', str(binaries.resolve()),
            '--package', str(package.resolve()), '--dsh-sdk-root', str(sdk_root.resolve())])
        self.assertEqual(calls['pg_semantic_maintenance']['env']['MEMORY_GUARD_TEST_PACKAGE'], str(package.resolve()))
        self.assertIn('pg_semantic_maintenance', results)
        self.assertNotIn('pg_semantic_maintenance', reports.ERASURE_SUITES)
        plain, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_semantic_maintenance', plain)
        self.assertNotIn('pg_semantic_maintenance', results)

    def test_task_card_action_nodes_remain_registered_without_optional_sdk(self):
        for use_sdk in (False, True):
            with self.subTest(sdk=use_sdk):
                calls, _, *_ = self.run_registered(sdk=use_sdk)
                self.assertEqual(calls['node']['command'].count('tests_guard/test_task_card_actions.mjs'), 1)

    def test_M017_M020_native_cli_group_receives_reviewed_executable_identity(self):
        from tests_guard.codex_wire import CLIIdentity
        home = Path(self.enterContext(TemporaryDirectory(prefix='native-registration-')))
        package, binaries = home / 'package', home / 'pg'
        package.mkdir()
        binaries.mkdir()
        expected = CLIIdentity('0.180.0-alpha.5.1', 'a' * 64)
        with patch.object(reports, 'suite', return_value={'count': 2}) as exercise:
            result = reports.codex_original('explicit-cli', package, binaries, {}, expected)
        self.assertEqual(result, {'count': 2})
        name, command, environment = exercise.call_args.args
        self.assertEqual(name, 'pg_codex_original')
        self.assertIn('tests_guard.pg_codex_original', command)
        self.assertEqual(command[command.index('--codex-cli') + 1], 'explicit-cli')
        self.assertEqual(command[command.index('--expected-cli-version') + 1], expected.version)
        self.assertEqual(command[command.index('--expected-cli-sha256') + 1], expected.sha256)
        self.assertEqual(command[command.index('--package') + 1], str(package.resolve()))
        self.assertFalse(Path(command[command.index('--output-root') + 1]).exists())
        with patch.object(reports, 'suite', return_value={'count': 2}) as restart:
            reports.codex_original('explicit-cli', package, binaries, {}, expected, restart=True)
        group, command, _ = restart.call_args.args
        self.assertEqual(group, 'pg_codex_restart')
        self.assertIn('tests_guard.pg_codex_restart', command)
        self.assertEqual(command[command.index('--repository') + 1], str(reports.ROOT))
        for restart in (False,True):
            with self.subTest(restart=restart), patch.object(reports,'suite',return_value={'count':2}) as application:
                reports.codex_original('explicit-cli',package,binaries,{},expected,restart=restart,application=True)
            group,command,_=application.call_args.args
            self.assertEqual(group,'pg_codex_app_restart')
            self.assertIn('tests_guard.pg_codex_app_restart',command)
            self.assertEqual(command[command.index('--expected-cli-version')+1],expected.version)
            self.assertEqual(command[command.index('--expected-cli-sha256')+1],expected.sha256)
            self.assertEqual(command[command.index('--repository')+1],str(reports.ROOT))
            self.assertFalse(Path(command[command.index('--output-root')+1]).exists())
        for options,group,module,count in (
                (dict(abrupt=True),'pg_codex_app_abrupt','pg_codex_app_restart',2),
                (dict(interrupted=True),'pg_codex_interrupted','pg_codex_interrupted',1),
                (dict(server=True),'pg_codex_server_restart','pg_codex_server_restart',2),
                (dict(fork=True),'pg_codex_fork','pg_codex_fork',1),
                (dict(server=True,application=True,restart=True),'pg_codex_server_restart','pg_codex_server_restart',2)):
            with self.subTest(group=group),patch.object(reports,'suite',return_value={'count':count}) as exercise:
                result=reports.codex_original('explicit-cli',package,binaries,{},expected,**options)
            name,command,_=exercise.call_args.args
            self.assertEqual(name,group);self.assertEqual(result,{'count':count})
            self.assertIn('tests_guard.'+module,command)
            self.assertEqual('--abrupt-prepare' in command,options.get('abrupt',False))
            self.assertEqual(command[command.index('--expected-cli-sha256')+1],expected.sha256)
            self.assertEqual(command[command.index('--pg-bin')+1],str(binaries.resolve()))
            self.assertEqual(command[command.index('--package')+1],str(package.resolve()))
            self.assertEqual(command[command.index('--repository')+1],str(reports.ROOT))
            self.assertFalse(Path(command[command.index('--output-root')+1]).exists())

        with patch.object(reports,'suite') as exercise:
            for options in (dict(server=True,abrupt=True),dict(server=True,interrupted=True),dict(abrupt=True,interrupted=True),
                            dict(fork=True,server=True),dict(fork=True,abrupt=True),dict(fork=True,interrupted=True)):
                with self.subTest(options=options),self.assertRaises(ValueError):
                    reports.codex_original('explicit-cli',package,binaries,{},expected,**options)
            exercise.assert_not_called()

    def test_M017_M020_native_cli_group_is_optional_and_both_node_checks_are_registered(self):
        calls, results, *_ = self.run_registered(sdk=False)
        self.assertNotIn('pg_codex_original', results)
        self.assertNotIn('pg_codex_app_restart', results)
        self.assertNotIn('pg_codex_app_abrupt', results)
        self.assertNotIn('pg_codex_interrupted', results)
        self.assertNotIn('pg_codex_server_restart', results)
        self.assertNotIn('pg_codex_fork', results)
        self.assertNotIn('codex_native_cancel', results)
        self.assertIn('pg_service_integration', calls)
        self.assertIn('pg_async_maintenance', calls)
        self.assertIn('tests_guard/test_task_execution_tools.mjs', calls['node']['command'])
        self.assertIn('tests_guard/test_codex_restart.mjs', calls['node']['command'])
        self.assertIn('tests_guard/test_codex_original_host.mjs', calls['node']['command'])
        self.assertIn('tests_guard/test_codex_hook_ipc.mjs', calls['node']['command'])


if __name__ == '__main__':
    unittest.main()
