"""Authored protocol receipts, no captured SDK identity or local path."""
from copy import deepcopy
import json
import unittest
from tests_guard.task_worker_sdk import validate_receipt,validate_scenario


def receipt_fixture():
    details=dict(task_id='UI-4',action='compute',version=1,revision=1)
    base=dict(task_id='UI-4',revision=1,progress='待运行',phase='准备',next_step='计算',
        constraints=['不得发布'],allowed_actions=['compute'],environment=dict(build='A',attempt=1),status='active')
    other=dict(base,task_id='API-8')
    operation=dict(operation='owned-UI-4',task='UI-4',action='compute',version=1,status='unknown',evidence=None)
    binding=dict(operation_id='owned-UI-4',task_id='UI-4',action='compute',version=1,session='session')
    def row(mode):
        allowed=mode=='allowed'
        final=dict(pid=11,parentPid=10,otherTask=deepcopy(other),selectedTask=deepcopy(base),executionBinding=deepcopy(binding),
            operationReceipt=deepcopy(operation),processStarts=int(allowed),startedOperations=['owned-UI-4']if allowed else[],
            processExit=0 if allowed else None,permissionQueries=[dict(allowed=allowed,finalBoundary=True)])
        if allowed:
            final['selectedTask'].update(revision=3,progress='通过',phase='复核',next_step='读取报告',evidence=['result.json'])
            final['operationReceipt'].update(status='succeeded',evidence='result.json')
        card=dict(cardId='card',details=deepcopy(details))
        source=dict(role='assistant',id='card',content=[dict(type='text',text='Synthetic action-card')])
        result=dict(status='passed',mode=mode,actualGateway=True,actualCardProjection=True,actualControllerOwnerAdmission=True,
            actualProjectWorker=True,synchronousParentPermissionQueries=True,syntheticProvider=True,syntheticPeerScope=True,
            parentPolicyIsSynthetic=True,testBarrierIsSynthetic=True,actualHumanConsentCollected=False,formalDesktopLoaded=False,
            liveRemoteLoginTested=False,atomicRemoteRevocationEstablished=False,safeAutomaticRetryEstablished=False,
            workerExit=dict(code=0,signal=None),nodeProcessExit=0,workerDiagnostic='',nodeStderr='',errors=[],networkAttempts=0,
            realModelCalls=0,workerPid=10,final=final,actualWorkerFinalState=deepcopy(final),publicCard=card,cardId='card',assistantEvents=[source],
            approved=dict(status='settled',decision=dict(cardId='card',action='memory-task',phase='approved')),
            approvals=[dict(status='approved',version=1,revision=1)],cardCalls=[dict(id='action-'+str(i),card_id='card',session='session')for i in range(2)],
            unknown=dict(status='refused',reason='unknown'),duplicate=dict(status='refused',reason='task-card-unconfirmed'),nonOwnerDenied=True,
            userEvents=[dict(id='user-'+str(i),source=dict(kind='user',rpcId=phase))for i,phase in enumerate(('select-task','execute-task'))],
            before=dict(processStarts=0),policyChecks=[dict(operation='task',taskOperation='start',allowed=allowed,finalBoundary=True)],
            productTaskOperation=True,statusTaskShadow=False,realOwnedSubprocess=allowed)
        card.update(turn=1,action='memory-task',title='确认 UI-4 计算',brief='核验界面结果，保留接口任务原状')
        source['content']=[dict(type='text',text='确认方案\n'+chr(96)*3+'action-card\n'+json.dumps({k:card[k]for k in('action','title','brief','details')})+'\n'+chr(96)*3)]
        result['proposal']=dict(details,status='pending',execute=False)
        for user,text in zip(result['userEvents'],['继续 UI-4 任务','继续'],strict=True):user.update(role='user',content=[dict(type='text',text=text)])
        users=deepcopy(result['userEvents'])
        notice=dict(id='notice',role='user',source=dict(kind='action-cards',form='notice'),content=[dict(type='text',text='Status\n'+json.dumps([dict(action='memory-task',title=card['title'],phase='approved')]))])
        result['userEvents'].append(notice)
        result['admissions']=[dict(admission=dict(session_id='session',message_id=u['id'],request_id=u['source']['rpcId'],owner=True,primary_session=True,scope_identity='a'*64),input=dict(session='session',turn=u['source']['rpcId'],source=u['id'],text=u['content'][0]['text']),result=dict(status='ready',execute=False))for u in users]
        call=dict(id='model-tool',role='assistant',content=[dict(type='tool-call',id='approved-task-2',name='task_run',arguments='{}')])
        tool_result=dict(status='unknown',executed=None)
        output=dict(id='tool-result',role='tool',source=dict(kind='tool',callId='approved-task-2'),toolCallId='approved-task-2',isError=not allowed,content=[dict(type='text',text=json.dumps(tool_result)if allowed else'Error: 当前任务步骤暂不可执行，请重新核验任务、环境和当前授权。')])
        result['inputs']=[[deepcopy(users[0])],[deepcopy(users[0]),deepcopy(source),deepcopy(users[1]),deepcopy(notice)]]
        result['inputs'].append(deepcopy(result['inputs'][1])+[call,output])
        result['toolResults']=[dict(operation='start',result=tool_result)]if allowed else[]
        if allowed:
            result.update(initialUnknown=dict(operationReceipt=deepcopy(operation)),observed=dict(status='track',executed=False))
        else:
            result.update(blocked=dict(processStarts=0,operationReceipt=deepcopy(operation)),afterRegrant=dict(executed=False))
        return result
    return dict(status='passed',synthetic=True,formalDeployment=False,realModelCalls=0,networkAttempts=0,sourceUnchanged=True,
        scenarios=[row(mode)for mode in('revoke-final','invalidate-final','allowed')],
        boundaries=dict(status='passed',realModelCalls=0,networkAttempts=0,syntheticStartup=True,scenarios=[
            dict(disabled=disabled,rejected=count,processStarts=0,workerExit=dict(code=0,signal=None),pendingStorageUnaffected=True)
            for disabled,count in((True,1),(False,9))]))


class WorkerSDKReceiptTests(unittest.TestCase):
    def test_complete_authored_three_scenario_collection(self):
        self.assertTrue(validate_receipt(receipt_fixture()))

    def test_collection_and_negative_protocol_prerequisites_are_required(self):
        changes=[lambda v:v['scenarios'].pop(),lambda v:v['scenarios'].reverse(),lambda v:v.update(synthetic=1),
            lambda v:v.update(formalDeployment=True),lambda v:v.update(sourceUnchanged=False),
            lambda v:v['boundaries']['scenarios'][0].update(rejected=0),lambda v:v['boundaries']['scenarios'][1].update(rejected=8),
            lambda v:v['boundaries']['scenarios'][0].update(disabled=1),lambda v:v['boundaries']['scenarios'][1].update(processStarts=1)]
        for change in changes:
            value=receipt_fixture();change(value)
            with self.subTest(change=change),self.assertRaises(ValueError):validate_receipt(value)
        for value in(None,{},[],dict(status='passed')):
            with self.subTest(value=value),self.assertRaises(ValueError):validate_receipt(value)

    def test_scope_denial_unknown_no_retry_and_actual_product_route_are_required(self):
        changes=[lambda r:r.update(actualHumanConsentCollected=True),lambda r:r.update(safeAutomaticRetryEstablished=True),
            lambda r:r.update(realModelCalls=False),lambda r:r.update(productTaskOperation=False),lambda r:r.update(statusTaskShadow=True),
            lambda r:r['final'].update(processStarts=1),lambda r:r['actualWorkerFinalState']['permissionQueries'][0].update(allowed=True),
            lambda r:r['final']['operationReceipt'].update(status='succeeded'),lambda r:r['afterRegrant'].update(executed=True),
            lambda r:r['final']['otherTask'].update(revision=2),lambda r:r['cardCalls'][0].update(card_id='old'),
            lambda r:r['policyChecks'][0].update(operation='status'),lambda r:r['workerExit'].update(code=1)]
        for change in changes:
            value=receipt_fixture()['scenarios'][0];change(value)
            with self.subTest(change=change),self.assertRaises(ValueError):validate_scenario(value,'revoke-final')

    def test_allowed_control_requires_one_original_process_and_terminal_evidence(self):
        for change in(lambda r:r['final'].update(processStarts=2),lambda r:r['observed'].update(executed=True),
                      lambda r:r['final']['selectedTask'].update(revision=1),lambda r:r['final']['operationReceipt'].update(evidence=None)):
            value=receipt_fixture()['scenarios'][2];change(value)
            with self.subTest(change=change),self.assertRaises(ValueError):validate_scenario(value,'allowed')

    def test_independent_saved_task_binding_and_process_outcome_must_match(self):
        for mode in ('revoke-final','invalidate-final','allowed'):
            for key,value in (('selectedTask',{}),('otherTask',{}),('executionBinding',{}),
                              ('processStarts',99),('startedOperations',['different']),('processExit',91)):
                row=receipt_fixture()['scenarios'][('revoke-final','invalidate-final','allowed').index(mode)]
                row['actualWorkerFinalState'][key]=value
                with self.subTest(mode=mode,key=key),self.assertRaises(ValueError):validate_scenario(row,mode)

    def test_provider_history_admission_and_tool_error_receipts_are_correlated(self):
        changes=[lambda r:r['inputs'].pop(),lambda r:r['inputs'][1][0]['content'][0].update(text='stale'),
            lambda r:r['admissions'][0]['admission'].update(owner=1),lambda r:r['admissions'][1]['input'].update(source='foreign'),
            lambda r:r['inputs'][2][-1].update(isError=False),lambda r:r['inputs'][2][-2]['content'][0].update(id='wrong-tool'),
            lambda r:r['userEvents'][-1]['content'][0].update(text='Wrong status'),lambda r:r['proposal'].update(version=2)]
        for change in changes:
            receipt=receipt_fixture();change(receipt['scenarios'][0])
            with self.subTest(change=change),self.assertRaises(ValueError):validate_receipt(receipt)


if __name__=='__main__':unittest.main(verbosity=2)
