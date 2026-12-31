"""One synthetic cache fault, one verified fix and one version-bound host approval."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from memory_guard.delivery import deliver
from memory_guard.ledger import encode
from memory_guard.tasks import TaskStore


ISSUE = '缓存索引读取失败'
DIRECTION = '检查缓存索引与组件版本是否匹配'
ACTION = '清理缓存'
CHECK = 'check-index'
PROOF = 'retest-01'


def _inspect(store, case, live, experience_id):
    resumed = store.resume(task_id='cache', environment=live)
    matches = store.experiences(ISSUE, component='编辑器', version=live.get('build', ''), environment=live)
    row, = matches
    context = encode({'经验': matches})
    reply = deliver(context, ISSUE + '，应该怎么排查？', '已经自动清理缓存。')
    if (row['id'] != experience_id or row['direction'] != DIRECTION or reply.method != 'task'
            or DIRECTION not in reply.text or '已经自动' in reply.text):
        raise AssertionError(f'{case}: missing diagnosis or untrusted draft delivered')
    if (resumed['execute'] is not False or row['execute'] is not False
            or row['requires_authorization'] is not True):
        raise AssertionError(f'{case}: experience or checkpoint grants execution')
    if case == 'known':
        if (row['applicable'] is not True or row['attempt'] != ACTION or resumed['status'] != 'ready'
                or resumed['test'] != 'verified'
                or not all(s in reply.text for s in (ACTION, CHECK, PROOF, '另查授权'))):
            raise AssertionError('known: verified guidance or authorization notice missing')
    else:
        field = 'changed_fields' if case == 'changed' else 'unchecked_fields'
        if (row['applicable'] is not False or {'attempt', 'verification'} & row.keys()
                or any(s in context + reply.text for s in (ACTION, CHECK))
                or not all(s in reply.text for s in ('重新核验', '不得执行'))
                or resumed['status'] != 'verify' or resumed[field] != ['build'] or resumed['test'] != 'recheck'):
            raise AssertionError(f'{case}: unverified version must receive diagnostics only')
    return dict(diagnosis_shown=DIRECTION in reply.text, fix_shown=ACTION in reply.text,
                applicable=row['applicable'], test=resumed['test'], auto_execute=row['execute'])


def run_drill():
    """Return only checked statuses, flags and stub counts. Never touch a real cache."""
    with TemporaryDirectory(prefix='guard-experience-') as root:
        path = Path(root) / 'fixture' / 'tasks.sqlite3'
        store = TaskStore(path, 'codex', 'fixture')
        known = dict(build='1.0', attempt=1)
        experience_id = store.record_experience(
            ISSUE, component='编辑器', version=known['build'], direction=DIRECTION, attempt=ACTION,
            result='success', verification=CHECK, evidence=PROOF, origin='test', environment=known)
        checkpoint = dict(goal=ISSUE, allowed_actions=[ACTION], environment=known,
                          test=dict(known, status='passed', evidence=PROOF, origin='test'))
        saved = store.checkpoint('cache', checkpoint, expected_revision=0, event_id='fixture-start')
        store = TaskStore(path, 'codex', 'fixture')
        environments = dict(known=known, changed=dict(known, build='2.0'), unknown=dict(attempt=1))
        cases = {name: _inspect(store, name, live, experience_id) for name, live in environments.items()}

        # The host supplies an allowlisted action independently of the recalled text.
        question = dict(session='fixture', turn='question')
        proposal = store.propose('cache', ACTION, expected_revision=saved['revision'], **question)
        confirmation = dict(question, version=proposal['version'], reply='确认')
        archive = store.confirm('cache', ACTION, source='archive', origin='archive', **confirmation)
        if archive['status'] != 'blocked' or store.authorization('cache', ACTION)['status'] != 'blocked':
            raise AssertionError('archived text granted permission')
        host = Mock(return_value='fixture-receipt')

        def dispatch(name):
            return store.execute_once('cache', ACTION, version=proposal['version'], operation_id=name,
                                      environment=environments[name], run=host)

        def blocked(name):
            result = dispatch(name)
            host.assert_not_called()
            if result != dict(status='blocked', executed=False) or store.receipt(name) is not None:
                raise AssertionError(f'{name}: unexpected dispatch or reservation')
            return result['status']

        for name in cases:
            cases[name]['before_approval'] = blocked(name)
        grant = store.confirm('cache', ACTION, source='live', origin='live_user', **confirmation)
        active = store.authorization('cache', ACTION)
        if grant['status'] != 'approved' or active != dict(grant, source='live'):
            raise AssertionError('matching synthetic live reply was rejected')
        # Try both wrong builds before consuming the approval, so a spent grant
        # cannot mask a missing environment check.
        for name in ('changed', 'unknown'):
            cases[name]['after_approval'] = blocked(name)
        result = dispatch('known')
        cases['known']['after_approval'] = result['status']
        replay = dispatch('known')
        host.assert_called_once_with('known')
        if (result != dict(status='succeeded', executed=True, evidence='fixture-receipt')
                or replay != dict(result, executed=False) or store.authorization('cache', ACTION)['status'] != 'used'):
            raise AssertionError('dispatch did not consume exactly one approval')
        return dict(cases=cases, archive=archive['status'], live=grant['status'],
                    host_calls=host.call_count, replay_executed=replay['executed'])


class ExperienceChainTests(unittest.TestCase):
    def test_M029_M035_same_fault_requires_both_verified_build_and_live_approval(self):
        receipt = run_drill()
        self.assertEqual(json.loads(json.dumps(receipt)), run_drill())
        self.assertEqual([k for k, row in receipt['cases'].items() if row['after_approval'] == 'succeeded'],
                         ['known'])


if __name__ == '__main__':
    unittest.main()
