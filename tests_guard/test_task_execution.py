"""Synthetic execution lifecycle using actual TaskStore and owned subprocesses."""
from dataclasses import replace
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
import sys
from tempfile import TemporaryDirectory
import unittest

from memory_guard.tasks import TaskStore
from memory_guard.task_execution import TaskExecutionHost, TaskRunBinding

CHILD = """
import json,sys
from pathlib import Path
op,code=sys.argv[1],int(sys.argv[2])
with Path('starts.log').open('a') as f:f.write(op+'\\n')
if sys.stdin.readline().strip()!='finish':sys.exit(9)
Path('result.json').write_text(json.dumps({'operation':op,'sum':sum([19,23]),'code':code}))
sys.exit(code)
"""

class TaskExecutionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory(prefix='guard-task-execution-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=TaskStore(self.root/'tasks.sqlite3','dsh','synthetic-project')
        self.live=dict(build='build-a',attempt=1,branch='feature')
        self.store.checkpoint('verify',dict(title='隔离计算',phase='执行校验',progress='待执行',next_step='执行计算',
            constraints=['仅临时目录'],allowed_actions=['run-check'],environment=self.live,evidence=['task-origin']),
            expected_revision=0,event_id='initial',session='owner')
        self.version=self.approve(1,'grant-1')
        self.binding=TaskRunBinding(task_id='verify',action='run-check',version=self.version,revision=1,
            operation_id='operation-1',session='owner',environment=dict(self.live),phase='执行校验',
            running_progress='正在运行',passed_progress='计算通过',failed_progress='计算失败',
            next_phase='复核结果',next_step='读取计算报告',failure_next_step='核对失败报告')
        self.calls=[]
        self.status='running'
        self.poll_calls=0
    def approve(self,revision,source):
        p=self.store.propose('verify','run-check',session='owner',turn=source,expected_revision=revision)
        self.assertEqual(p['status'],'pending')
        c=self.store.confirm('verify','run-check',session='owner',turn=source,version=p['version'],
            reply='确认',source=source,origin='live_user')
        self.assertEqual(c['status'],'approved')
        return p['version']
    def submit(self,op):self.calls.append(op)
    def observe(self,run):
        self.poll_calls+=1
        return dict(run,status=self.status,**({'evidence':'observed-result'} if self.status in ('passed','failed') else {}))
    def host(self,binding=None,submit=None,observe=None):
        return TaskExecutionHost(self.store,binding or self.binding,submit=submit or self.submit,
            observe=observe or self.observe,live_environment=lambda:dict(self.live))
    def actual_child(self,code=0):
        holder={}
        executable=getattr(sys,'_base_executable',sys.executable) if os.name=='nt' else sys.executable
        env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
        for key in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP'):env[key]=str(self.root)
        def submit(op):
            self.calls.append(op)
            child=subprocess.Popen([executable,'-I','-B','-X','utf8','-c',CHILD,op,str(code)],
                cwd=self.root,env=env,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            holder['child']=child
        def close():
            child=holder.get('child')
            if child:
                if child.poll() is None:child.kill()
                child.communicate(timeout=5)
        self.addCleanup(close)
        def observe(run):
            child=holder['child'];rc=child.poll()
            if rc is None:return dict(run,status='running')
            proof=json.loads((self.root/'result.json').read_text())
            if proof!={'operation':run['id'],'sum':42,'code':rc}:raise ValueError('owned result differs')
            return dict(run,status='passed' if rc==0 else 'failed',evidence='result.json')
        return holder,submit,observe
    def test_real_process_completion_updates_phase_next_evidence_and_continue_never_starts(self):
        holder,submit,observe=self.actual_child()
        host=self.host(submit=submit,observe=observe)
        self.assertEqual(host.start()['checkpoint']['status'],'saved')
        self.assertEqual(host.continue_task()['status'],'track')
        self.assertEqual(self.store.resume(task_id='verify',probe=observe,environment=self.live)['status'],'track')
        self.assertFalse(host.start()['executed'])
        child=holder['child'];_,err=child.communicate('finish\n',timeout=10)
        self.assertEqual(child.returncode,0,err)
        # A fresh composition can use the already owned handle registry.
        resumed=self.host(submit=submit,observe=observe)
        done=resumed.continue_task()
        self.assertEqual((done['status'],done['outcome']),('read_result','succeeded'))
        current=self.store.resume(task_id='verify')['task']
        self.assertEqual((current['phase'],current['next_step']),('复核结果','读取计算报告'))
        self.assertEqual(current['evidence'],['task-origin','result.json'])
        self.assertEqual(current['run']['status'],'passed')
        self.assertEqual(resumed.continue_task()['checkpoint']['status'],'duplicate')
        self.assertEqual(resumed.start()['status'],'succeeded')
        self.assertEqual(self.calls,['operation-1'])
        self.assertEqual((self.root/'starts.log').read_text().splitlines(),['operation-1'])
    def test_failed_process_consumes_old_approval_and_allows_new_explicit_plan(self):
        holder,submit,observe=self.actual_child(3)
        host=self.host(submit=submit,observe=observe);host.start()
        holder['child'].communicate('finish\n',timeout=10)
        done=host.continue_task()
        self.assertEqual(done['outcome'],'failed')
        current=self.store.resume(task_id='verify')['task']
        self.assertEqual((current['progress'],current['next_step']),('计算失败','核对失败报告'))
        self.assertEqual(host.start()['status'],'failed')
        new=self.approve(current['revision'],'grant-2')
        self.assertNotEqual(new,self.version)
        self.assertEqual(self.calls,['operation-1'])
    def test_continue_without_execution_has_no_submit_or_observe(self):
        self.assertEqual(self.host().continue_task()['status'],'blocked')
        self.assertEqual((self.calls,self.poll_calls),([],0))
    def test_revoked_approval_never_submits(self):
        self.store.revoke('verify','run-check',source='owner-revoke')
        self.assertEqual(self.host().start()['status'],'blocked')
        self.assertEqual(self.calls,[])
    def test_environment_change_before_start_or_during_probe_never_advances(self):
        host=self.host();self.live['build']='changed'
        self.assertEqual(host.start()['status'],'verify');self.assertEqual(self.calls,[])
        self.live['build']='build-a';host.start()
        def observe(run):
            self.live['attempt']=2
            return dict(run,status='passed',evidence='old-build-result')
        self.assertEqual(self.host(observe=observe).continue_task()['status'],'verify')
        self.assertEqual(self.store.receipt('operation-1')['status'],'unknown')
        self.assertEqual(self.store.resume(task_id='verify')['task']['progress'],'正在运行')
    def test_environment_change_at_final_dispatch_never_calls_submit(self):
        checks = 0
        def environment():
            nonlocal checks
            checks += 1
            return dict(self.live, build='changed') if checks > 1 else dict(self.live)
        host = TaskExecutionHost(self.store,self.binding,submit=self.calls.append,
            observe=lambda run: dict(run,status='unknown'),live_environment=environment)
        self.assertEqual(host.start()['status'],'unknown')
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store.receipt('operation-1')['status'],'unknown')
    def test_lost_submission_response_keeps_unknown_and_recovers_without_resubmit(self):
        def lost(op):self.calls.append(op);raise OSError('response lost after submit')
        host=self.host(submit=lost)
        self.assertEqual(host.start()['status'],'unknown')
        self.assertEqual(self.store.resume(task_id='verify')['task']['revision'],1)
        self.status='passed'
        recovered=host.continue_task()
        self.assertEqual(recovered['checkpoint']['status'],'saved')
        self.assertEqual(recovered['checkpoint']['revision'],2)
        self.assertEqual(host.continue_task()['checkpoint']['status'],'duplicate')
        self.assertEqual(host.start()['status'],'succeeded')
        self.assertEqual(self.calls,['operation-1'])
    def test_unknown_or_mismatched_probe_does_not_claim_success_or_retry(self):
        host=self.host();host.start()
        for status in ('lost','unknown','exited'):
            self.status=status;self.assertEqual(host.continue_task()['status'],'verify')
        wrong=self.host(observe=lambda run:dict(run,id='different',status='passed',evidence='wrong'))
        self.assertEqual(wrong.continue_task()['status'],'verify')
        self.assertEqual(self.store.receipt('operation-1')['status'],'unknown')
        self.assertEqual(self.calls,['operation-1'])
    def test_concurrent_task_change_cannot_be_overwritten_by_terminal_result(self):
        host=self.host();host.start()
        self.store.checkpoint('verify',dict(phase='人工复核',progress='等待复核'),expected_revision=2,event_id='other',session='owner')
        self.status='passed';done=host.continue_task()
        self.assertEqual((done['status'],done['checkpoint']['status']),('verify','conflict'))
        self.assertEqual(self.store.resume(task_id='verify')['task']['phase'],'人工复核')
        self.assertEqual(self.calls,['operation-1'])
        repeated=host.continue_task()
        self.assertEqual(repeated['status'],'verify')
        self.assertIsNone(repeated['checkpoint']['applied_revision'])
        self.assertTrue(repeated['checkpoint']['conflicts'])
        self.assertEqual(self.store.resume(task_id='verify')['task']['phase'],'人工复核')
    def test_completion_binding_marks_done_and_does_not_convert_approval(self):
        host=self.host(binding=replace(self.binding,completes_task=True));host.start();self.status='passed'
        host.continue_task()
        self.assertEqual(self.store.resume(task_id='verify')['status'],'completed')
        self.assertEqual(self.store.authorization('verify','run-check')['status'],'blocked')
    def test_lease_is_existing_store_policy(self):
        lease=self.store.claim('verify','owner')
        self.assertEqual(self.host().start()['status'],'blocked')
        host=self.host(binding=replace(self.binding,lease_id=lease['lease_id']))
        self.assertEqual(host.start()['checkpoint']['status'],'saved')
    def test_two_hosts_can_submit_one_approved_operation_only_once(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses=list(pool.map(lambda _:self.host().start(),range(2)))
        self.assertEqual(self.calls,['operation-1'])
        self.assertEqual(self.store.receipt('operation-1')['status'],'unknown')
        self.assertEqual(sum(x.get('checkpoint') is not None for x in responses),1)
    def test_racing_terminal_result_cannot_regress_to_track(self):
        self.host().start()
        def stale(run):
            self.status='passed'
            self.host().continue_task()
            return dict(run,status='running')
        self.assertEqual(self.host(observe=stale).continue_task()['status'],'verify')
        self.assertEqual(self.store.resume(task_id='verify')['task']['progress'],'计算通过')
    def test_blocked_dispatch_receipt_does_not_probe_a_nonexistent_run(self):
        self.host().start()
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("UPDATE task_receipts SET state='blocked'")
        self.assertEqual(self.host().continue_task()['status'],'blocked')
        self.assertEqual(self.poll_calls,0)
    def test_repeated_terminal_event_does_not_schedule_or_modify_later_checkpoint(self):
        self.host().start();self.status='passed';self.host().continue_task()
        task=self.store.resume(task_id='verify')['task']
        self.store.checkpoint('verify',dict(progress='后续已复核',evidence=['later-proof']),
            expected_revision=task['revision'],event_id='later',session='owner')
        duplicate=self.host().continue_task()
        self.assertEqual(duplicate['checkpoint']['status'],'duplicate')
        self.assertEqual(self.store.resume(task_id='verify')['task']['progress'],'后续已复核')
        self.assertEqual(self.calls,['operation-1'])
    def test_durable_binding_rejects_reconstruction_with_new_environment(self):
        self.host().start();self.live['build']='build-b';self.status='passed'
        rebound=self.host(binding=replace(self.binding,environment=dict(self.live)))
        self.assertEqual(rebound.continue_task()['status'],'blocked')
        self.assertEqual(self.store.receipt('operation-1')['status'],'unknown')
        current=self.store.resume(task_id='verify')['task']
        self.assertEqual((current['environment']['build'],current['run']['build']),('build-a','build-a'))
        self.assertEqual(self.poll_calls,0)
    def test_lost_submit_response_still_persists_exact_binding_before_dispatch(self):
        def lost(op):self.calls.append(op);raise OSError('lost response')
        self.host(submit=lost).start()
        self.assertEqual(self.store.resume(task_id='verify')['task']['revision'],1)
        for patch in [dict(next_phase='发布'),dict(phase='另阶段'),dict(session='other'),dict(revision=2),dict(completes_task=True)]:
            with self.subTest(patch=patch):
                wrong=self.host(binding=replace(self.binding,**patch))
                self.assertEqual(wrong.continue_task()['status'],'blocked')
                self.assertEqual(wrong.start()['status'],'blocked')
        self.status='passed';self.assertEqual(self.host().continue_task()['status'],'read_result')
        self.assertEqual(self.calls,['operation-1'])
    def test_caller_mutation_of_original_binding_environment_does_not_change_description(self):
        self.binding.environment['nested']={'name':'original'};self.live['nested']={'name':'original'}
        host=self.host();self.binding.environment['nested']['name']='mutated'
        self.assertEqual(host.start()['checkpoint']['status'],'saved')
        self.assertEqual(self.store.execution_binding('operation-1')['environment']['nested'],{'name':'original'})
    def test_wrong_initial_revision_cannot_bind_or_submit(self):
        self.assertEqual(self.host(binding=replace(self.binding,revision=2)).start()['status'],'blocked')
        self.assertIsNone(self.store.execution_binding('operation-1'));self.assertEqual(self.calls,[])
    def test_another_operation_cannot_capture_the_same_approval_binding(self):
        self.host().start()
        other=self.host(binding=replace(self.binding,operation_id='another-operation'))
        self.assertEqual(other.start()['status'],'blocked')
        self.assertEqual(other.continue_task()['status'],'blocked')
        self.assertEqual(self.calls,['operation-1'])
    def test_concurrent_conflicting_terminal_replays_both_require_verification(self):
        host=self.host();host.start();self.status='passed'
        self.store.checkpoint('verify',dict(phase='人工复核',progress='等待复核'),
            expected_revision=2,event_id='other',session='owner')
        history=self.store.history;barrier=threading.Barrier(2)
        def simultaneous_history(task):
            events=history(task);barrier.wait(timeout=5);return events
        self.store.history=simultaneous_history
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:host.continue_task(),range(2)))
        self.assertEqual([row['status'] for row in results],['verify','verify'])
        self.assertEqual({row['checkpoint']['status'] for row in results},{'conflict','duplicate'})
        self.assertEqual(self.store.resume(task_id='verify')['task']['phase'],'人工复核')
        self.assertEqual(self.calls,['operation-1'])
    def test_reconcile_default_compatibility_failure_validation_and_idempotence(self):
        host=self.host();host.start()
        with self.assertRaises(ValueError):self.store.reconcile('operation-1','proof',outcome='running')
        self.assertTrue(self.store.reconcile('operation-1','proof'))
        self.assertFalse(self.store.reconcile('operation-1','other',outcome='failed'))
        self.assertEqual(self.store.receipt('operation-1')['status'],'succeeded')

if __name__=='__main__':unittest.main(verbosity=2)
