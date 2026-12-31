"""Check the limits of host-confirmed experience with synthetic records."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memory_guard.tasks import TaskStore


ISSUE = '缓存索引读取失败'
CONDITION = '索引格式已升级'
CURRENT = dict(build='B17', attempt=2, branch='work')


class ExperienceValidityTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix='experience-validity-')))
        self.path = self.root / 'tasks.sqlite3'
        self.store = TaskStore(self.path, 'codex', 'fixture')

    def save(self, issue=ISSUE, **changes):
        item = dict(component='编辑器', version='B17', environment=CURRENT, direction='核对组件与索引格式',
                    attempt='清理缓存', result='success', verification='synthetic-check-index',
                    evidence='synthetic-receipt', origin='test', invalid_when=CONDITION)
        return self.store.record_experience(issue, **(item | changes))

    def read(self, *, issue=ISSUE, **changes):
        scope = dict(component='编辑器', version='B17', environment=CURRENT, valid_conditions=())
        return self.store.experiences(issue, **(scope | changes))

    def assert_diagnostic_only(self, row):
        self.assertFalse(row['applicable'])
        self.assertFalse(row['execute'])
        self.assertTrue(row['requires_authorization'])
        self.assertEqual(row['direction'], '核对组件与索引格式')
        self.assertFalse({'attempt', 'verification', 'invalid_when', '复测结果'} & row.keys())

    def test_M029_only_current_confirmation_of_the_exact_condition_enables_guidance(self):
        key = self.save()
        other = self.save('另一故障')
        for conditions in ((), ((other, CONDITION),), ((key, CONDITION + ' '),), ((key, '旧格式未改变'),)):
            with self.subTest(conditions=conditions):
                row, = self.read(valid_conditions=conditions)
                self.assert_diagnostic_only(row)
        row, = self.read(valid_conditions=((key, CONDITION),))
        self.assertTrue(row['applicable'])
        self.assertFalse(row['execute'])
        self.assertTrue(row['requires_authorization'])
        self.assertEqual((row['attempt'], row['verification'], row['invalid_when'], row['复测结果']),
                         ('清理缓存', 'synthetic-check-index', CONDITION, '成功'))
        self.assert_diagnostic_only(self.read()[0])  # Confirmation is not persisted.

    def test_implicit_historical_view_preserves_saved_result_fields(self):
        key = self.save()
        historical, = self.store.experiences(ISSUE, component='编辑器', version='B17', environment=CURRENT)
        self.assertEqual(historical, self.read(valid_conditions=((key, CONDITION),))[0])
        self.assert_diagnostic_only(self.read()[0])

    def test_M035_a_checked_condition_does_not_verify_environment_or_build(self):
        key = self.save()
        for changed in (dict(version='B18'), dict(version='未知'), dict(component='预览器'),
                        dict(environment=None), dict(environment=CURRENT | {'attempt': 3}),
                        dict(environment=CURRENT | {'branch': 'release'})):
            with self.subTest(changed=changed):
                self.assert_diagnostic_only(self.read(valid_conditions=((key, CONDITION),), **changed)[0])

    def test_M029_unknown_condition_on_latest_verified_retest_never_restores_an_old_success(self):
        old = self.save(invalid_when='')
        latest = self.save(result='failure', evidence='synthetic-new-failure')
        found = self.read()
        self.assertEqual([r['id'] for r in found], [latest, old])
        for row in found:
            self.assert_diagnostic_only(row)
        confirmed = self.read(valid_conditions=((latest, CONDITION),))
        self.assertEqual((confirmed[0]['复测结果'], confirmed[0]['evidence']), ('失败', 'synthetic-new-failure'))
        self.assertFalse(any(r['applicable'] or r['execute'] for r in confirmed))

    def test_M029_exact_latest_failure_ranks_before_old_methods_after_wording_changes(self):
        self.save(component='旧编辑器', version='B16', invalid_when='')
        old = self.save(invalid_when='')
        for i in range(5):
            self.save(attempt=f'只尝试过的想法 {i}', result='unknown', origin='suggestion')
        failure = self.save(attempt='清空缓存', result='failure', evidence='synthetic-current-failure', invalid_when='')
        first, = self.read(limit=1)
        self.assertEqual((first['id'], first['复测结果'], first['evidence']),
                         (failure, '失败', 'synthetic-current-failure'))
        self.assertFalse(first['applicable'])
        self.assertIn(old, [r['id'] for r in self.read()])

    def test_M029_invalid_host_confirmations_are_rejected_without_a_store(self):
        for bad in (None, [], ((1, CONDITION), (1, CONDITION)), ((False, CONDITION),), ((0, CONDITION),),
                    ((-1, CONDITION),), ((2**63, CONDITION),), (('1', CONDITION),), ((1,),),
                    (((1, CONDITION), CONDITION),), ([1, CONDITION],), ((1, ''),), ((1, '  '),), ((1, 2),)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.read(valid_conditions=bad)
        self.assertFalse(self.path.exists())

    def test_M029_confirmation_cannot_hide_missing_proof(self):
        key = self.save(origin='assistant')
        row, = self.read(valid_conditions=((key, CONDITION),))
        self.assert_diagnostic_only(row)
        self.assertEqual((row['result'], row['evidence']), ('unverified', ''))
