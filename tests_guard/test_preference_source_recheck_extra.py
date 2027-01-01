"""Independent regression coverage for host source checks at batch completion."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from memory_guard.preference_batch import PreferenceBatch
from memory_guard.privacy import PrivacyStore
from memory_guard.turns import HostTurn, PreferenceCandidate, turn_key


class SyntheticHost:
    def __init__(self, store):
        self.store = store
        self.sources, self.proposals, self.sequences = {}, {}, {}
        self.errors, self.requests, self.lookups = {}, [], []
        self.on_infer = None
        self.offer('one', 'units', 'metric')
        self.batch = PreferenceBatch(store, self.history, self.lookup, self.infer,
                                     'synthetic-project', 8)

    def offer(self, turn, key, value):
        source = HostTurn('codex', 'codex', 'alpha', turn, 'user',
                          f'Always use {value} {key}.', version='v1')
        self.sources[turn] = source
        self.proposals[turn] = PreferenceCandidate('alpha', turn, key, value, source.text)
        self.sequences[turn] = max(self.sequences.values(), default=0) + 1

    def update(self, turn, **changes):
        self.sources[turn] = replace(self.sources[turn], **changes)
        self.sequences[turn] = max(self.sequences.values()) + 1
        old = self.proposals[turn]
        self.proposals[turn] = replace(old, quote=self.sources[turn].text,
                                       context=self.sources[turn].context)

    def history(self, client, after):
        assert client == 'codex'
        return sorted((seq, self.proposals[turn]) for turn, seq in self.sequences.items() if seq > after)

    def lookup(self, client, project, turn):
        assert (client, project) == ('codex', 'alpha')
        self.lookups.append(turn)
        if turn in self.errors:
            raise self.errors[turn]
        return self.sources.get(turn)

    def infer(self, route, payload):
        self.requests.append((route, payload))
        if self.on_infer is not None:
            result = self.on_infer(payload)
            if result is not None:
                return result
        return {'accepted': True, 'total_tokens': 1}


class PreferenceSourceRecheckExtraTests(unittest.TestCase):
    def new_host(self):
        home = Path(self.enterContext(TemporaryDirectory(prefix='preference-source-extra-')))
        store = self.enterContext(PrivacyStore(home / 'privacy.sqlite3', 'codex'))
        store.configure(model='synthetic-preference', rules='synthetic-rules')
        return SyntheticHost(store), home / 'privacy.sqlite3'

    def assert_source_retired(self, host, key='units'):
        self.assertNotIn(key, host.store.preferences())
        self.assertEqual(host.store.trace(key), [])

    def test_batch_completion_rechecks_earlier_reused_source(self):
        host, _ = self.new_host()
        self.assertEqual(host.batch.run()['outcomes'], ['active'])
        host.offer('two', 'theme', 'blue')
        def change_earlier(payload):
            self.assertEqual(payload['key'], 'theme')
            host.update('one', version='v2', withdrawn=True)
        host.on_infer = change_earlier
        report = host.batch.run(mode='full')
        self.assert_source_retired(host)
        self.assertNotIn(report['outcomes'][0], ('reused', 'active'))
        self.assertEqual(report['reused'], 0)
        self.assertEqual(report['processed'], 1)
        self.assertEqual(report['calls'], 1)
        self.assertEqual(report['cursor'], 1)
        self.assertEqual(host.store.preferences(), {'theme': 'blue'})

    def test_batch_completion_rechecks_earlier_newly_active_source(self):
        host, _ = self.new_host()
        host.offer('two', 'theme', 'blue')
        def change_earlier(payload):
            if payload['key'] == 'theme':
                host.update('one', version='v2', withdrawn=True)
        host.on_infer = change_earlier
        report = host.batch.run()
        self.assert_source_retired(host)
        self.assertNotIn(report['outcomes'][0], ('reused', 'active'))
        self.assertEqual(report['processed'], 1)
        self.assertEqual(report['calls'], 2)
        self.assertEqual(report['cursor'], 0)
        self.assertEqual(host.store.preferences(), {'theme': 'blue'})

    def test_changed_source_is_retired_even_when_inference_raises_or_exceeds_cap(self):
        for failure in ('exception', 'over_budget'):
            with self.subTest(failure=failure):
                host, _ = self.new_host()
                self.assertEqual(host.batch.run()['outcomes'], ['active'])
                def mutate_and_fail(payload):
                    host.update('one', version='v2', withdrawn=True)
                    if failure == 'exception':
                        raise OSError('synthetic inference failure')
                    return {'accepted': True, 'total_tokens': 9}
                host.on_infer = mutate_and_fail
                report = host.batch.run(mode='reanalyze')
                self.assert_source_retired(host)
                self.assertNotIn('active', report['outcomes'])
                self.assertEqual(report['processed'], 0)
                self.assertEqual(report['cursor'], 1)
                self.assertEqual(report['calls'], 1)

    def test_transient_post_inference_lookup_failure_can_retry_same_version(self):
        host, _ = self.new_host()
        def fail_lookup(payload):
            host.errors['one'] = OSError('synthetic temporary lookup failure')
        host.on_infer = fail_lookup
        first = host.batch.run()
        self.assert_source_retired(host)
        self.assertEqual(first['outcomes'], ['lookup_failed'])
        self.assertEqual(first['cursor'], 0)
        host.errors.clear()
        host.on_infer = None
        retry = host.batch.run()
        self.assertEqual(retry['outcomes'], ['active'])
        self.assertEqual(retry['cursor'], 1)
        self.assertEqual(host.store.preferences(), {'units': 'metric'})
        self.assertEqual(host.store.trace('units')[0]['source_version'], 'v1')

    def test_dry_run_with_readonly_store_writes_nothing_and_never_infers(self):
        host, path = self.new_host()
        self.assertEqual(host.batch.run()['outcomes'], ['active'])
        host.update('one', version='v2')
        before, calls = path.read_bytes(), len(host.requests)
        def forbidden_model(payload):
            self.fail('A preview must never call inference')
        host.on_infer = forbidden_model
        with PrivacyStore(path, 'codex', readonly=True) as view:
            report = replace(host.batch, store=view).run(mode='reanalyze', dry_run=True)
            self.assertEqual(view.preferences(), {'units': 'metric'})
            self.assertEqual(view.trace('units')[0]['source_version'], 'v1')
        self.assertEqual(report['calls'], 0)
        self.assertEqual(report['estimated'], 1)
        self.assertEqual(report['cursor'], 1)
        self.assertEqual(len(host.requests), calls)
        self.assertEqual(path.read_bytes(), before)

    def test_scope_missing_original_and_parent_changes_reject_old_judgment(self):
        for change in ('scope', 'missing', 'parents'):
            with self.subTest(change=change):
                host, _ = self.new_host()
                def mutate(payload):
                    if change == 'scope':
                        host.update('one', version='v2', context='activity:chart')
                    elif change == 'parents':
                        host.update('one', version='v2', sources=('parent',))
                    else:
                        host.sources.pop('one')
                        host.sequences['one'] += 1
                host.on_infer = mutate
                report = host.batch.run()
                self.assert_source_retired(host)
                self.assertEqual(host.store.preferences(activity='chart'), {})
                self.assertNotIn('active', report['outcomes'])
                self.assertEqual(report['cursor'], 0)
                if change != 'missing':
                    host.on_infer = None
                    retry = host.batch.run()
                    self.assertEqual(retry['outcomes'], ['active'])
                    if change == 'scope':
                        self.assertEqual(host.store.preferences(), {})
                        self.assertEqual(host.store.preferences(activity='chart'), {'units': 'metric'})
                    else:
                        self.assertEqual(host.store.preferences(), {'units': 'metric'})
                        host.store.block(turn_key('alpha', 'parent'))
                        self.assert_source_retired(host)


if __name__ == '__main__':
    unittest.main()
