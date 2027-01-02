"""PID reuse is legal, while execution identity and handle reuse are rejected."""
from copy import deepcopy
import unittest
from uuid import uuid4

from tests_guard.lifecycle_process import execution, executions


class LifecycleProcessTests(unittest.TestCase):
    def identity(self, *, pid=240, parent=120):
        return dict(launchNonce=str(uuid4()),bootNonce=str(uuid4()),pid=pid,parentPid=parent)

    def observe(self, identity, **changes):
        options=dict(launch_nonce=identity['launchNonce'],launcher_pid=240,returncode=0,
            expected_exit=0,parent_pid=120)
        options.update(changes)
        return execution(identity,**options)

    def test_eight_independent_node_launches_allow_the_same_reused_pid(self):
        rows=[self.observe(self.identity()) for _ in range(8)]
        self.assertEqual(len({row['launcherPid'] for row in rows}),1)
        self.assertEqual(len(executions(rows,8)),8)

    def test_five_host_launches_allow_reused_venv_redirector_and_host_pids(self):
        rows=[self.observe(self.identity(pid=360,parent=240),allow_redirector=True) for _ in range(5)]
        self.assertEqual(len({row['identity']['pid'] for row in rows}),1)
        self.assertEqual(len(executions(rows,5)),5)
        direct=self.observe(self.identity(),allow_redirector=True)
        self.assertEqual(executions([direct],1),[direct])

    def test_cross_launch_replay_or_swapped_parent_nonce_is_rejected(self):
        first,second=self.identity(),self.identity()
        for identity,expected in ((first,second['launchNonce']),(second,first['launchNonce'])):
            with self.subTest(expected=expected),self.assertRaises(ValueError):
                self.observe(identity,launch_nonce=expected)
        modified=dict(first,launchNonce=str(uuid4()))
        with self.assertRaises(ValueError):
            self.observe(modified,launch_nonce=first['launchNonce'])

    def test_duplicate_parent_launch_or_child_boot_nonce_is_rejected(self):
        first=self.observe(self.identity())
        for field in ('launch','boot','whole'):
            second=self.observe(self.identity())
            if field=='launch':
                second['launchNonce']=first['launchNonce']
                second['identity']['launchNonce']=first['launchNonce']
            elif field=='boot':
                second['identity']['bootNonce']=first['identity']['bootNonce']
            else:
                second=deepcopy(first)
            with self.subTest(field=field),self.assertRaises(ValueError):
                executions([first,second],2)

    def test_wrong_handle_parent_or_same_process_is_rejected(self):
        for changes in (dict(pid=241),dict(parentPid=121),dict(pid=120),dict(pid=True)):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                self.observe(dict(self.identity(),**changes))
        with self.assertRaises(ValueError):
            self.observe(self.identity(),launcher_pid=120)
        with self.assertRaises(ValueError):
            self.observe(self.identity(pid=360,parent=121),allow_redirector=True)
        with self.assertRaises(ValueError):
            self.observe(self.identity(pid=360,parent=240))

    def test_actual_exit_is_required_and_checkpoint_codes_remain_exact(self):
        for code in (None,False,True,1,81,82):
            with self.subTest(code=code),self.assertRaises(ValueError):
                self.observe(self.identity(),returncode=code)
        for code in (81,82):
            row=self.observe(self.identity(),returncode=code,expected_exit=code)
            self.assertEqual(executions([row],1)[0]['returncode'],code)

    def test_inventory_count_schema_and_record_tampering_are_rejected(self):
        row=self.observe(self.identity())
        for rows,count in (([],1),([row],2),([row,row],1),([dict(row,extra=True)],1)):
            with self.subTest(count=count,rows=len(rows)),self.assertRaises(ValueError):
                executions(rows,count)
        changed=deepcopy(row)
        changed['launcherPid']=999
        with self.assertRaises(ValueError):
            executions([changed],1)

    def test_identity_is_copied_and_malformed_nonces_are_rejected(self):
        identity=self.identity()
        row=self.observe(identity)
        identity['pid']=999
        self.assertEqual(row['identity']['pid'],240)
        for field in ('launchNonce','bootNonce'):
            for value in ('',False,None,'not-a-uuid'):
                with self.subTest(field=field,value=value),self.assertRaises(ValueError):
                    self.observe(dict(self.identity(),**{field:value}))


if __name__=='__main__':
    unittest.main()
