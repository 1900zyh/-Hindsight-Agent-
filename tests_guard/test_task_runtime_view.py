import unittest
from memory_guard.task_runtime_view import runtime_view
from tests_guard.test_task_selection import SelectionTests


class RuntimeViewTests(unittest.TestCase):
    def setUp(self):
        self.live=dict(build='A',attempt=1)
        self.run=dict(id='owned-run',build='A',attempt=1,status='running')
        self.result=dict(status='track',task=dict(run=self.run))
        self.observation=dict(self.run,evidence='private/result.json')

    def test_current_owned_running_observation_is_redacted(self):
        self.assertEqual(runtime_view(self.result,self.live,[self.observation]),
            dict(status='running',source='current_host_probe',new_execution=False))

    def test_lease_alone_never_means_process_running(self):
        self.result['lease']=dict(mine=True,expires=123)
        self.assertEqual(runtime_view(self.result,self.live,[self.observation]),
            dict(status='unknown',new_execution=False))

    def test_missing_duplicate_or_mismatched_observation_stays_unknown(self):
        for observations in ([],[self.observation,self.observation],[dict(self.observation,id='other')],
                [dict(self.observation,attempt=2)],[dict(self.observation,status='unknown')]):
            with self.subTest(observations=observations):
                self.assertEqual(runtime_view(self.result,self.live,observations),
                    dict(status='unknown',new_execution=False))

    def test_changed_unchecked_or_hidden_task_has_no_runtime_disclosure(self):
        for result in (dict(self.result,changed_fields=['branch']),dict(self.result,unchecked_fields=['build']),
                dict(self.result,status='choose'),dict(self.result,status='missing'),dict(self.result,task=None)):
            with self.subTest(result=result):self.assertIsNone(runtime_view(result,self.live,[self.observation]))

    def test_observed_result_does_not_upgrade_test_or_deployment(self):
        self.result['status']='read_result'
        self.observation['status']='passed'
        self.assertEqual(runtime_view(self.result,self.live,[self.observation]),
            dict(status='result_available',source='current_host_probe',new_execution=False))


class RuntimeHostTests(SelectionTests):
    def test_view_observes_owned_running_process_and_new_host_without_restarting(self):
        self.approve();self.request('start')
        before=self.store.path.read_bytes();other=self.store.resume(task_id='API-8')['task']
        for host in (self.host,self.make_host()):
            host.receive(self.event('继续 UI-4 任务'))
            row=host.view()
            self.assertEqual(row['view']['运行观察'],
                dict(status='running',source='current_host_probe',new_execution=False))
            self.assertFalse(row['execute']);self.assertFalse(row['view']['允许执行'])
        self.assertEqual(len(self.calls),1)
        self.assertEqual(before,self.store.path.read_bytes())
        self.assertEqual(other,self.store.resume(task_id='API-8')['task'])

    def test_view_revises_when_actual_observation_changes(self):
        self.approve();self.request('start');self.host.receive(self.event('继续'))
        first=self.host.view();self.states[self.calls[0][1]]='lost';second=self.host.view()
        self.assertEqual(first['view']['运行观察']['status'],'running')
        self.assertEqual(second['view']['运行观察']['status'],'unknown')
        self.assertNotEqual(first['revision'],second['revision']);self.assertEqual(len(self.calls),1)

    def test_final_environment_callback_cannot_mutate_nested_observed_evidence(self):
        self.approve();self.request('start');self.host.receive(self.event('继续'))
        evidence=['original-result']
        self.host.probe=lambda run:dict(run,status='running',evidence=evidence)
        calls=[]
        def environment():
            calls.append(1)
            if len(calls)==2:evidence.append('late-result')
            return dict(self.live)
        self.host.environment=environment
        with self.assertRaises(PermissionError):self.host.view()


def load_tests(loader,tests,pattern):
    return unittest.TestSuite(cls(name) for cls in (RuntimeViewTests,RuntimeHostTests)
        for name in vars(cls) if name.startswith('test_'))
