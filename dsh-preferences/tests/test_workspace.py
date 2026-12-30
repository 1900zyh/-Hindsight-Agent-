"""Project routing against synthetic directories and config, without a Git process."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dsh_prefs import workspace


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        # Do not consult any installed Hindsight settings, including env overrides.
        self.env = self.enterContext(patch.object(os, 'environ', {}))
        self.config = self.home / '.hindsight' / 'coding-agent.json'
        self.config.parent.mkdir()
        self.main = self.home / 'main-project'
        self.source = self.main / 'component'
        self.branch = self.home / 'linked-worktree'
        self.plain = self.home / 'ordinary'
        admin = self.main / '.git' / 'worktrees' / 'branch'
        for path in (self.source, self.branch, self.plain, admin):
            path.mkdir(parents=True)
        (admin / 'commondir').write_text('../..\n', encoding='utf8')
        (self.branch / '.git').write_text('gitdir: ../main-project/.git/worktrees/branch\n', encoding='utf8')

    def configure(self, **options):
        self.config.write_text(json.dumps(options), encoding='utf8')

    def key(self, directory):
        return workspace.project_key(str(directory))

    def expect(self, directory, name):
        self.assertEqual(self.key(directory), workspace.digest_bank(name))

    def test_explicit_configuration_file_is_respected_or_skipped_if_invalid(self):
        custom = self.home / 'custom.json'
        self.env['HINDSIGHT_CONFIG'] = str(custom)
        self.assertIsNone(self.key(self.main))
        custom.write_text('{"bankId":"dsh-custom"}', encoding='utf8')
        self.expect(self.main, 'dsh-custom')
        self.env['HINDSIGHT_CONFIG'] = 'relative.json'
        self.assertIsNone(self.key(self.main))

    def test_git_project_default_and_plain_directory_fallback(self):
        for path in (self.main, self.source, self.branch):
            self.expect(path, 'coding-agent::main-project')
        self.expect(self.plain, 'coding-agent::ordinary')
        self.assertEqual(workspace.digest_bank('DSh::Cafe\u0301'), workspace.digest_bank('dsh::Café'))
        self.assertRegex(self.key(self.source), '^[0-9a-f]{64}$')

    def test_static_bank_id_cannot_grant_opt_in_or_bypass_git_requirement(self):
        self.configure(bankId='fixed', optInOnly=True, requireGitRepo=True)
        self.assertIsNone(self.key(self.source))
        self.assertIsNone(self.key(self.plain))
        self.configure(bankId='fixed', optInOnly=True, optInPaths=['~/main-project', '~/ordinary'],
                       requireGitRepo=True)
        self.expect(self.source, 'fixed')
        self.expect(self.branch, 'fixed')
        self.assertIsNone(self.key(self.plain))
        self.configure(bankId='fixed', requireGitRepo=True)
        self.assertIsNone(self.key(self.plain))

    def test_explicit_path_map_is_opt_in_and_nearest_mapping_wins(self):
        self.configure(bankId='fixed', requireGitRepo=True, optInOnly=True, mapPathToBank={
            '~/main-project': 'root', str(self.source): 'component', str(self.plain): 'manual'})
        self.expect(self.source, 'component')
        self.expect(self.main, 'root')
        self.expect(self.branch, 'root')
        self.expect(self.plain, 'manual')
        sibling = self.home / 'ordinary-copy'
        sibling.mkdir()
        self.assertIsNone(self.key(sibling))

    def test_malformed_opt_in_list_and_empty_map_value_do_not_grant_access(self):
        self.configure(optInOnly=True, optInPaths='/example')
        self.assertIsNone(self.key(self.source))
        self.configure(optInOnly=True, mapPathToBank={str(self.main): 'root', str(self.source): ''})
        self.assertIsNone(self.key(self.source))

    def test_linked_worktree_inherits_main_opt_in_mapping_and_disable(self):
        self.configure(optInOnly=True, optInPaths=[str(self.main)], bankIdTemplate='{harness}::{gitProject}')
        self.expect(self.branch, 'dsh::main-project')
        self.configure(paths={str(self.main): {'disabled': True}})
        self.assertIsNone(self.key(self.branch))
        self.configure(mapPathToBank={str(self.main): 'shared'}, banks={'shared': {'disabled': True}})
        self.assertIsNone(self.key(self.branch))
        self.configure(mapPathToBank={str(self.main): 'shared', str(self.branch): 'specific'})
        self.expect(self.branch, 'specific')

    def test_worktree_resolution_off_keeps_git_requirement_but_uses_cwd_name(self):
        self.configure(resolveWorktrees=False, requireGitRepo=True, paths={str(self.main): {'disabled': True}},
                       mapPathToBank={str(self.main): 'main'})
        self.expect(self.branch, 'coding-agent::linked-worktree')
        self.assertIsNone(self.key(self.plain))
        self.assertIsNone(self.key(self.source))
        self.configure(resolveWorktrees=False, optInOnly=True, optInPaths=[str(self.main)])
        self.assertIsNone(self.key(self.branch))
        self.expect(self.source, 'coding-agent::component')

    def test_dsh_specific_settings_merge_common_disabled_banks_and_paths(self):
        for section, common_key, other_key in (('banks', 'fixed', 'other'), ('paths', str(self.main), str(self.plain))):
            with self.subTest(section=section):
                common = {common_key: {'disabled': True}}
                self.configure(bankId='fixed', **{section: common}, harnesses={
                    'dsh': {section: {other_key: {}}}, 'codex': {section: {common_key: {'disabled': False}}}})
                self.assertIsNone(self.key(self.branch))
                self.configure(bankId='fixed', **{section: common}, harnesses={
                    'dsh': {section: {common_key: {'disabled': False}}}})
                self.expect(self.branch, 'fixed')
                self.configure(bankId='fixed', harnesses={'dsh': {section: common}})
                self.assertIsNone(self.key(self.branch))
        self.configure(harnesses={'dsh': {'disabled': True}})
        self.assertIsNone(self.key(self.main))

    def test_one_step_alias_redirect_deduplicates_projects(self):
        self.configure(mapPathToBank={str(self.source): 'frontend', str(self.plain): 'backend'},
                       banks={'frontend': {'bank': 'shared'}}, harnesses={
                           'dsh': {'banks': {'backend': {'bank': 'shared'}, 'shared': {'bank': 'another'}}}})
        self.expect(self.source, 'shared')
        self.expect(self.plain, 'shared')
        self.assertEqual(self.key(self.source), self.key(self.plain))

    def test_reserved_or_disabled_targets_are_rejected_before_hashing(self):
        for value in ('Codex', 'CODEX::other', 'codex-archive', 'personal-preferences', 'personal-preferences-dsh'):
            with self.subTest(value=value):
                self.configure(bankId='allowed', banks={'allowed': {'bank': value}})
                self.assertIsNone(self.key(self.source))
                self.configure(bankId=value, banks={value: {'bank': 'allowed'}})
                self.assertIsNone(self.key(self.source))
        self.configure(bankId='alias', banks={'alias': {'bank': 'off'}, 'off': {'disabled': True}})
        self.assertIsNone(self.key(self.source))

    def test_dynamic_mode_and_template_resolvers(self):
        template = '{harness}::{gitProject}::{project}'
        self.configure(bankId='fixed', bankIdTemplate=template)
        self.expect(self.source, 'fixed')
        self.configure(bankId='fixed', dynamicBankId=True, bankIdTemplate=template)
        self.expect(self.source, 'dsh::main-project::component')
        self.expect(self.branch, 'dsh::main-project::linked-worktree')
        self.configure(dynamicBankId=False, bankIdTemplate=template)
        self.expect(self.branch, 'coding')
        self.configure(bankIdTemplate='{repoUrl}')
        self.assertIsNone(self.key(self.source))

    def test_file_and_dsh_layer_override_environment_routing(self):
        self.env.update(HINDSIGHT_BANK_ID='from-env', HINDSIGHT_OPT_IN_ONLY='true',
                        HINDSIGHT_OPT_IN_PATHS=str(self.main))
        self.expect(self.branch, 'from-env')
        self.assertIsNone(self.key(self.plain))
        self.configure(bankId='file', optInOnly=False, harnesses={'codex': {'bankId': 'codex-elsewhere'}})
        self.expect(self.plain, 'file')
        self.configure(bankId='file', harnesses={'dsh': {'bankId': 'local', 'optInOnly': False}})
        self.expect(self.plain, 'local')

    def test_unsafe_or_unresolvable_locations_skip_without_a_fallback(self):
        for value in (None, '', 'relative', str(self.home / 'missing'), str(self.branch / '..' / self.plain.name)):
            self.assertIsNone(workspace.project_key(value))
        self.configure(mapPathToBank={str(self.main): 'a', '~/main-project': 'b'})
        self.assertIsNone(self.key(self.branch))
        self.config.write_text('{', encoding='utf8')
        self.assertIsNone(self.key(self.source))
        self.configure()
        (self.branch / '.git').write_text('gitdir: ../missing\n', encoding='utf8')
        self.assertIsNone(self.key(self.branch))
        check = workspace._link
        with patch.object(workspace, '_link', side_effect=lambda p: p == self.main or check(p)):
            self.assertIsNone(self.key(self.source))


if __name__ == '__main__':
    unittest.main()
