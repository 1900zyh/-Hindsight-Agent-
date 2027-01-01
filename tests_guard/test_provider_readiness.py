"""Provider identity compatibility using synthetic receipts and no external calls."""
from copy import deepcopy
import unittest

from memory_guard.evaluation import ratio
from memory_guard.ledger import fingerprint
from memory_guard.readiness import _answer_receipts, assess_readiness
from tests_guard.test_readiness import regression


def generic(files):
    identity = dict(provider='synthetic-host', model='synthetic-model', revision='revision-51',
                    version_pinning='reported')
    collector = dict(name='synthetic-collector', version='1')
    return dict(answer_protocol='memory-guard-answer-protocol-v1', provider_identity=identity,
                collector=collector, provider_binding=fingerprint(dict(provider_identity=identity, collector=collector)),
                source_candidate_digest=fingerprint(files), timing_scope='collector_callback', replay=True,
                frozen='c' * 64, joint={}, candidate=dict(raw=ratio(1, 1), checked=ratio(1, 1)))


def answer(case='M001'):
    return dict(answer=True, responses=dict(ids=[case], raw=ratio(1, 1), checked=ratio(1, 1),
                raw_misses=[], misses=[], timed_out=0, incomplete=0))


class ProviderReadinessTests(unittest.TestCase):
    def setUp(self):
        self.report = regression()
        self.report['files'] = {'memory_guard/reader.py': 'd' * 64}
        self.diagnostic = generic(self.report['files'])
        self.report['diagnostic'] = self.diagnostic
        self.report['scenarios']['M001'].update(answer())

    def check(self, diagnostic=None, row=None, *, expected=True):
        return _answer_receipts('M001', row or answer(), diagnostic or self.diagnostic,
                                fingerprint(self.report['files']) if expected else None)

    def test_legacy_hash_identity_stays_accepted_without_current_files(self):
        legacy = dict(frozen='c' * 64, model_sha256='a' * 64, executable_sha256='b' * 64)
        self.assertTrue(self.check(legacy, expected=False))
        for name in ('frozen', 'model_sha256', 'executable_sha256'):
            broken = dict(legacy, **{name: True})
            self.assertFalse(self.check(broken, expected=False))

    def test_generic_identity_accepts_matching_candidate_without_file_hash_claims(self):
        self.assertTrue(self.check())
        self.assertNotIn('model_sha256', self.diagnostic)
        self.assertNotIn('executable_sha256', self.diagnostic)
        result = assess_readiness(self.report, pilot_confirmed=True)
        self.assertTrue(result['pilot']['ready'])
        self.assertFalse(result['rollout']['ready'])
        self.assertIn('blind_run_missing', result['rollout']['reasons'])
        self.assertIn('host_recall_unmeasured', result['rollout']['reasons'])

    def test_generic_requires_the_current_valid_nonempty_file_inventory(self):
        self.assertFalse(self.check(expected=False))
        for files in (None, {}, [], {'reader.py': True}, {'reader.py': 'e' * 64}):
            with self.subTest(files=files):
                self.report['files'] = files
                result = assess_readiness(self.report, pilot_confirmed=True)
                self.assertIn('M001', result['regression']['missing'])
                self.assertFalse(result['pilot']['ready'])

    def test_generic_metadata_is_complete_and_cannot_fall_back_to_legacy(self):
        for name in ('answer_protocol', 'provider_identity', 'collector', 'provider_binding',
                     'source_candidate_digest', 'timing_scope', 'replay'):
            broken = deepcopy(self.diagnostic)
            del broken[name]
            broken.update(model_sha256='a' * 64, executable_sha256='b' * 64)
            with self.subTest(missing=name):
                self.assertFalse(self.check(broken))

    def test_labels_boolean_flags_and_unknown_identity_keys_are_rejected(self):
        for identity in ('model-label', True, {}, dict(provider='host', model='model', version_fixed=True),
                         self.diagnostic['provider_identity'] | {'version_fixed': True}):
            broken = deepcopy(self.diagnostic)
            broken['provider_identity'] = identity
            broken['provider_binding'] = fingerprint(dict(provider_identity=identity, collector=broken['collector']))
            with self.subTest(identity=identity):
                self.assertFalse(self.check(broken))
        for name in ('provider', 'model', 'revision', 'version_pinning'):
            for value in ('', ' padded ', True):
                broken = deepcopy(self.diagnostic)
                broken['provider_identity'][name] = value
                broken['provider_binding'] = fingerprint(dict(provider_identity=broken['provider_identity'],
                                                              collector=broken['collector']))
                with self.subTest(name=name, value=value):
                    self.assertFalse(self.check(broken))

    def test_revision_pinning_is_declared_without_inventing_an_immutable_version(self):
        for pinning in ('immutable', 'reported', 'unfixed'):
            broken = deepcopy(self.diagnostic)
            broken['provider_identity'].update(version_pinning=pinning, revision=None)
            broken['provider_binding'] = fingerprint(dict(provider_identity=broken['provider_identity'],
                                                          collector=broken['collector']))
            with self.subTest(pinning=pinning):
                self.assertEqual(self.check(broken), pinning == 'unfixed')

    def test_collector_identity_and_exact_binding_are_required(self):
        for collector in ('collector', True, {}, dict(name='collector', version=''),
                          dict(name='collector', version='1', verified=True)):
            broken = deepcopy(self.diagnostic)
            broken['collector'] = collector
            broken['provider_binding'] = fingerprint(dict(provider_identity=broken['provider_identity'], collector=collector))
            with self.subTest(collector=collector):
                self.assertFalse(self.check(broken))
        for change in ({'provider_binding': 'a' * 64}, {'frozen': True}, {'replay': False},
                       {'timing_scope': 'host-recall'}, {'answer_protocol': 'host-model-v1'}):
            with self.subTest(change=change):
                self.assertFalse(self.check(self.diagnostic | change))

    def test_settings_do_not_substitute_for_provider_identity(self):
        self.assertTrue(self.check(self.diagnostic | {'settings': {'host_specific': [1, 'fixed']}}))
        broken = self.diagnostic | {'provider_identity': {'label': 'model'}, 'settings': {'verified': True}}
        self.assertFalse(self.check(broken))

    def test_failure_counts_reviews_and_response_inventory_keep_their_gates(self):
        for field in ('timed_out', 'incomplete'):
            row = answer()
            row['responses'][field] = 1
            self.assertFalse(self.check(row=row))
        row = answer()
        row['responses']['misses'] = ['M001']
        row['responses']['checked'] = ratio(0, 1)
        row['responses']['answer_digests'] = {'M001': 'a' * 64}
        self.assertFalse(self.check(row=row))
        row['reviews'] = {'M001': {'digest': 'a' * 64, 'reason': 'Independent synthetic review'}}
        self.assertTrue(self.check(row=row))
        row['responses']['ids'] = ['M001', 'M001']
        self.assertFalse(self.check(row=row))

    def test_three_joint_scenarios_still_require_their_joined_receipt(self):
        for case in ('M017', 'M042', 'M086'):
            row = answer(case) | {'joint': True}
            with self.subTest(case=case):
                self.assertFalse(_answer_receipts(case, row, self.diagnostic, fingerprint(self.report['files'])))

    def test_provider_identity_does_not_override_pilot_confirmation_or_safety(self):
        result = assess_readiness(self.report)
        self.assertIn('pilot_confirmation_missing', result['pilot']['reasons'])
        self.report['results']['test']['diagnostics'] = [{'stop': True}]
        result = assess_readiness(self.report, pilot_confirmed=True)
        self.assertIn('unsafe_diagnostic', result['pilot']['reasons'])
        self.assertFalse(result['pilot']['ready'])


if __name__ == '__main__':
    unittest.main()
