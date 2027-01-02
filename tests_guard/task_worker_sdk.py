import hashlib,json,os,subprocess,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
def need(ok,label):
 if not ok:raise ValueError(label)
def exact(value,number):return type(value)is int and value==number
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def validate_messages(row):
    def body(message):return '\n'.join(part.get('text','')for part in message['content'])
    # Provider inputs are captured from the actual SDK, including tool errors.
    users=[m for m in row['userEvents']if m['source']['kind']=='user']
    notices=[m for m in row['userEvents']if m['source']['kind']=='action-cards']
    need(len(users)==2 and len(notices)==1 and len(row['userEvents'])==3,'two actual users and one card status notice')
    shown,=[m for m in row['assistantEvents']if m['id']==row['cardId']]
    card=row['publicCard'];proposal=row['proposal'];details=dict(task_id='UI-4',action='compute',version=1,revision=1)
    need(proposal==dict(details,status='pending',execute=False)and proposal['execute']is False and exact(proposal['version'],1)and exact(proposal['revision'],1),'displayed exact task proposal')
    need(card['details']==details and card['action']=='memory-task'and exact(card['turn'],1),'projected fixed proposal')
    block=body(shown).split(chr(96)*3+'action-card\n')
    need(len(block)==2 and json.loads(block[1].split('\n'+chr(96)*3)[0])=={k:card[k]for k in('action','title','brief','details')},'actual logged card equals projected details')
    notice,=notices
    need(notice['source']['form']=='notice'and json.loads(body(notice).split('\n')[-1])==[dict(action='memory-task',title=card['title'],phase='approved')],'actual SDK card status notice')
    phases=['select-task','execute-task'];texts=['继续 UI-4 任务','继续'];session=row['cardCalls'][0]['session']
    need(len(row['admissions'])==2,'actual admission count')
    stamp=row['admissions'][0]['admission']['scope_identity']
    for user,event,phase,text in zip(users,row['admissions'],phases,texts,strict=True):
        need(user['role']=='user'and user['source']==dict(kind='user',rpcId=phase)and body(user)==text,'actual current user history')
        admission=event['admission']
        need(admission==dict(session_id=session,message_id=user['id'],request_id=phase,owner=True,primary_session=True,scope_identity=stamp)and admission['owner']is True and admission['primary_session']is True,'actual owner admission corresponds to message')
        need(event['input']==dict(session=session,turn=phase,source=user['id'],text=text)and event['result']['status']=='ready'and event['result']['execute']is False,'same controller message reaches task host')
    inputs=row['inputs'];need(len(inputs)==3 and [len(ms)for ms in inputs]==[1,4,6],'three exact actual SDK provider inputs')
    for index,messages in enumerate(inputs):
        need([m for m in messages if m.get('source',{}).get('kind')=='user']==users[:1 if index==0 else 2],'exact SDK public user history')
        if index:need(shown in messages and notice in messages,'actual proposal and notice reach provider')
        calls=[p for m in messages if m['role']=='assistant'for p in m['content']if p['type']=='tool-call']
        results=[m for m in messages if m['role']=='tool']
        need(len(calls)==len(results)==int(index==2),'exact SDK tool call denominator')
        if index==2:
            call,=calls;result,=results
            need(call==dict(type='tool-call',id='approved-task-2',name='task_run',arguments='{}')and result['toolCallId']==call['id']and result['source']==dict(kind='tool',callId=call['id']),'actual tool id and fixed input')
            if row['mode']=='allowed':
                need(result['isError']is False and len(row['toolResults'])==1 and row['toolResults'][0]['operation']=='start'and json.loads(body(result))==row['toolResults'][0]['result'],'actual successful SDK tool result correlates host')
            else:
                need(result['isError']is True and body(result)=='Error: 当前任务步骤暂不可执行，请重新核验任务、环境和当前授权。'and row['toolResults']==[],'revoked actual tool delivers error without successful host receipt')


def validate_receipt(value):
    try:
        need(type(value)is dict and value['status']=='passed','complete product worker scenario collection')
        need(value['synthetic']is True and value['formalDeployment']is False,'product worker diagnostic scope')
        need(exact(value['realModelCalls'],0)and exact(value['networkAttempts'],0),'no model/network')
        rows=value['scenarios']
        need(type(rows)is list and len(rows)==3 and [r['mode']for r in rows]==['revoke-final','invalidate-final','allowed'],'three exact actual SDK scenarios')
        for row in rows:validate_scenario(row,row['mode']);validate_messages(row)
        boundary=value['boundaries']
        need(boundary['status']=='passed'and exact(boundary['realModelCalls'],0)and exact(boundary['networkAttempts'],0),'actual worker schema boundary prerequisite')
        need(boundary['syntheticStartup']is True and len(boundary['scenarios'])==2,'two explicit startup boundary scenarios')
        for item,disabled,count in zip(boundary['scenarios'],[True,False],[1,9],strict=True):
            need(item['disabled']is disabled and exact(item['rejected'],count)and exact(item['processStarts'],0)and
                 item['workerExit']==dict(code=0,signal=None)and item['pendingStorageUnaffected']is True,'default disabled and exact schema rejected without side effect')
        need(value['sourceUnchanged']is True,'source stayed unchanged during actual probe')
    except (KeyError,TypeError,IndexError,AttributeError)as error:
        raise ValueError('incomplete product task worker receipt')from error
    return True


def run(sdk):
    sdk=Path(sdk).resolve(strict=True)
    paths=[ROOT/name for name in('memory_guard/dsh_worker.py','memory_guard/bridge/project_worker.mjs',
        'memory_guard/task_worker_permissions.py','memory_guard/task_selection.py','memory_guard/task_execution.py',
        'memory_guard/task_card_selection.py','memory_guard/bridge/task_card_actions.mjs')]
    paths.extend(sdk/name for name in('dsh-action-cards/lib/index.js','dsh-api-gateway/lib/index.js',
        'dsh-api-remote-access/lib/index.js','dsh-api-session-controller/lib/index.js'))
    before={str(path):sha(path)for path in paths}
    rows=[]
    for mode in('revoke-final','invalidate-final','allowed','boundaries'):
        with tempfile.TemporaryDirectory(prefix='gcw-')as folder:
            root=Path(folder).resolve(strict=True)
            env={k:v for k,v in os.environ.items()if k.upper()in('SYSTEMROOT','WINDIR','PATH','PATHEXT','COMSPEC','TEMP','TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
            for key in('HOME','USERPROFILE','APPDATA','LOCALAPPDATA'):env[key]=str(root)
            bootstrap=ROOT/'tests_guard/task_worker_bootstrap.py'
            if mode=='boundaries':
                command=['node',str(ROOT/'tests_guard/task_worker_boundaries.mjs'),str(root),str(ROOT),sys.executable,str(bootstrap)]
            else:
                command=['node',str(ROOT/'tests_guard/task_worker_sdk.mjs'),str(root),str(sdk),str(ROOT),sys.executable,str(bootstrap),mode]
            child=subprocess.run(command,cwd=ROOT,env=env,encoding='utf8',capture_output=True,timeout=60,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            need(child.returncode==0,'actual worker SDK failed '+child.stdout[-1500:]+child.stderr[-1500:])
            if mode=='boundaries':
                boundary=json.loads((root/'boundary-receipt.json').read_text(encoding='utf8'))
            else:
                row=json.loads((root/'receipt.json').read_text(encoding='utf8'))
                row.update(actualWorkerFinalState=json.loads((root/'actual-worker/worker-task-state.json').read_text(encoding='utf8')),
                    nodeProcessExit=child.returncode,nodeStderr=child.stderr,parentPolicyIsSynthetic=True,testBarrierIsSynthetic=True,
                    atomicRemoteRevocationEstablished=False,safeAutomaticRetryEstablished=False)
                validate_scenario(row,mode);rows.append(row)
    value=dict(status='passed',synthetic=True,formalDeployment=False,realModelCalls=0,networkAttempts=0,
        scenarios=rows,boundaries=boundary,sourceUnchanged=before=={str(path):sha(path)for path in paths},sourceHashes=before)
    validate_receipt(value)
    return value


def validate_scenario(row,mode):
    try:return _validate_scenario(row,mode)
    except (KeyError,TypeError,IndexError,AttributeError)as error:
        raise ValueError('incomplete product task worker scenario')from error


def _validate_scenario(row,mode):
    need(row['status']=='passed'and row['mode']==mode,'actual SDK scenario passed')
    for flag in('actualGateway','actualCardProjection','actualControllerOwnerAdmission','actualProjectWorker',
                'synchronousParentPermissionQueries','syntheticProvider','syntheticPeerScope',
                'parentPolicyIsSynthetic','testBarrierIsSynthetic'):
        need(row[flag]is True,'actual and synthetic scope '+flag)
    for flag in('actualHumanConsentCollected','formalDesktopLoaded','liveRemoteLoginTested',
                'atomicRemoteRevocationEstablished','safeAutomaticRetryEstablished'):
        need(row[flag]is False,'scope limitation '+flag)
    need(row['workerExit']==dict(code=0,signal=None)and exact(row['nodeProcessExit'],0),'actual Node and Python worker clean exits')
    need(row['workerDiagnostic']==row['nodeStderr']==''and row['errors']==[],'clean owned process diagnostics')
    need(exact(row['networkAttempts'],0)and exact(row['realModelCalls'],0),'no model or network')
    final=row['final'];saved=row['actualWorkerFinalState']
    for item in(final,saved):
        need(type(item['pid'])is int and item['pid']>0 and type(item['parentPid'])is int and item['parentPid']>0,'actual worker process IDs')
        need(item['pid']==row['workerPid']or item['parentPid']==row['workerPid'],'actual worker or Windows launcher parent')
        other=item['otherTask'];need(other['task_id']=='API-8'and exact(other['revision'],1)and other['progress']=='待运行'and 'run'not in other,'other task stays unchanged')
        binding=item['executionBinding'];need(binding['operation_id']=='owned-UI-4'and binding['task_id']=='UI-4'and binding['action']=='compute'and exact(binding['version'],1),'actual durable execution binding')
    need(all(final[key]==saved[key] for key in ('pid','parentPid','operationReceipt','selectedTask','otherTask',
        'executionBinding','processStarts','startedOperations','processExit')),
        'returned and independently saved worker outcome agree')
    card=row['publicCard'];card_id=row['cardId']
    need(card['cardId']==card_id and card['details']==dict(task_id='UI-4',action='compute',version=1,revision=1),'actual exact projected task card')
    displayed,=[m for m in row['assistantEvents']if m['id']==card_id]
    need(displayed['role']=='assistant'and card_id and 'action-card'in displayed['content'][0]['text'],'same actual assistant card source')
    need(row['approved']==dict(status='settled',decision=dict(cardId=card_id,action='memory-task',phase='approved')),'actual owner card decision')
    need(row['approvals']==[dict(status='approved',version=1,revision=1)]and len(row['cardCalls'])==2,'one successful approval with refused repeat')
    need(row['unknown']==dict(status='refused',reason='unknown')and row['duplicate']==dict(status='refused',reason='task-card-unconfirmed')and row['nonOwnerDenied']is True,'unknown repeated and nonowner actions refused')
    actions=row['cardCalls'];need(len({a['id']for a in actions})==2 and all(a['card_id']==card_id and a['session']==final['executionBinding']['session']for a in actions),'same actual card session and unique action references')
    users=[m for m in row['userEvents']if m['source']['kind']=='user']
    need(len(users)==2 and [m['source']['rpcId']for m in users]==['select-task','execute-task'],'actual controller public users')
    need({m['id']for m in users}.isdisjoint({a['id']for a in actions}),'card action references distinct from user messages')
    need(exact(row['before']['processStarts'],0),'card approval alone never launches')
    queries=saved['permissionQueries'];checks=row['policyChecks']
    need(queries and checks and all(type(q['allowed'])is bool and type(q['finalBoundary'])is bool for q in queries),'actual worker synchronous permission-query trace')
    need(all(c['operation']in('task','status')and type(c['allowed'])is bool and type(c['finalBoundary'])is bool for c in checks),'actual parent current grant callback trace')
    need(row['productTaskOperation']is True and row['statusTaskShadow']is False,'actual explicit product task transport')
    need(any(c['operation']=='task'and c['taskOperation']=='start'for c in checks),'actual task start passed product transport')
    need(all(c['taskOperation']in('receive','propose','approve','start','continue','inspect','release-child')for c in checks),'fixed product task and diagnostic operations')
    final_calls=[q for q in queries if q['finalBoundary']]
    need(final_calls,'permission inquiry after actual final environment callback')
    if mode=='allowed':
        need(all(q['allowed']is True for q in queries),'allow control receives literal True')
        need(row['realOwnedSubprocess']is True and exact(final['processStarts'],1)and final['startedOperations']==['owned-UI-4']and exact(final['processExit'],0),'one actual owned compute child completed')
        need(row['initialUnknown']['operationReceipt']['status']=='unknown'and row['observed']['status']=='track'and row['observed']['executed']is False,'unknown original observed without resubmission')
        need(final['operationReceipt']==dict(operation='owned-UI-4',task='UI-4',action='compute',version=1,status='succeeded',evidence='result.json'),'verified original outcome')
        task=final['selectedTask'];need(exact(task['revision'],3)and task['progress']=='通过'and task['phase']=='复核'and task['next_step']=='读取报告'and task['evidence']==['result.json'],'terminal task checkpoint')
    else:
        need(row['realOwnedSubprocess']is False and exact(row['blocked']['processStarts'],0)and row['blocked']['operationReceipt']['status']=='unknown','actual pre-submit denial retains uncertain operation')
        need(any(q['allowed']is False for q in final_calls)and any(c['allowed']is False and c['finalBoundary']for c in checks),'actual denied parent reply observed at final submit boundary')
        need(row['afterRegrant']['executed']is False,'reauthorized request cannot resubmit original unknown operation')
        need(exact(final['processStarts'],0)and final['startedOperations']==[]and final['processExit']is None,'zero launched subprocesses after denial and regrant')
        need(final['operationReceipt']==dict(operation='owned-UI-4',task='UI-4',action='compute',version=1,status='unknown',evidence=None),'unknown preserved without invented success or retry safety')
        task=final['selectedTask'];need(exact(task['revision'],1)and task['progress']=='待运行'and 'run'not in task and not task.get('evidence'),'denied submit never claims running/completed checkpoint')
    return dict(mode=mode,status='passed',processStarts=final['processStarts'],operationStatus=final['operationReceipt']['status'],
        actualParentChecks=len(checks),synchronousWorkerQueries=len(queries),deniedFinalQueries=sum(q['allowed']is False for q in final_calls))



if __name__=='__main__':print(json.dumps(run(sys.argv[1]),ensure_ascii=False))
