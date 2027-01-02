"""Explicit isolated local-user intent composition. Import performs no I/O."""


async def create_worker(runtime):
    import importlib.util
    import json
    from pathlib import Path
    from . import Claim,Ledger,Scope
    from .ledger import fingerprint,identifier,REQUIRED
    from .original_outbox import _permitted
    from .hindsight import HindsightSources
    from .dsh_storage import DshHostStorage
    from .dsh_reads import DshHostReads
    from .host_reader import VerifiedHostReader
    from .correction_intent import CorrectionIntentReviewer
    from memory_guard_worker import WorkerBindings

    def need(ok,message):
        if not ok:raise ValueError(message)
    def file(value):
        need(type(value) is str and Path(value).is_absolute(),'explicit absolute startup file required')
        path=Path(value).resolve(strict=True)
        need(path.is_file(),'startup file required')
        return path
    def load(path,name):
        spec=importlib.util.spec_from_file_location(name,path)
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    options=json.loads(json.dumps(runtime.options,allow_nan=False))
    fields={'root','gateway_home','engine_factory','engine_options','intent_factory','intent_options',
            'claim','reviewer_version','rules_version','branch'}
    need(type(options) is dict and set(options) in (fields,fields|{'progress_query'},fields|{'task_factory','task_options'},fields|{'progress_query','task_factory','task_options'}),'fixed intent factory options required')
    progress_query=options.get('progress_query')
    if 'progress_query'in options:
        identifier(progress_query)
        need(type(progress_query)is str and len(progress_query)<=256,'bounded fixed progress query required')
    binding=json.loads(json.dumps(runtime.binding,allow_nan=False))
    need(type(binding) is dict and set(binding)=={'client','project','bank','scope_identity'} and binding['client']=='dsh',
         'fixed DSH host binding required')
    for key,value in binding.items():identifier(value)
    need(type(options['claim']) is dict,'fixed user Claim required')
    claim=Claim(**options['claim'])
    need(claim.attribute not in REQUIRED,'special evidence cannot be a local user Claim')
    reviewer_version=identifier(options['reviewer_version']);rules_version=identifier(options['rules_version'])
    branch=options['branch']
    need(type(branch) is str and branch==claim.branch,'fixed Claim reader branch required')
    if branch:identifier(branch)
    root,home=(Path(options[n]).resolve(strict=True) for n in ('root','gateway_home'))
    need(all(type(options[n])is str and Path(options[n]).is_absolute()for n in ('root','gateway_home')) and root.is_dir()and home.is_dir(),
         'explicit existing isolated directories required')
    engine_path,intent_path=file(options['engine_factory']),file(options['intent_factory'])
    engine_raw,intent_raw=engine_path.read_bytes(),intent_path.read_bytes()
    task_path=file(options['task_factory'])if 'task_factory'in options else None
    task_raw=task_path.read_bytes()if task_path is not None else None
    permissions=runtime.permissions
    admission,read=permissions.admission_current,permissions.read_current
    need(callable(admission)and callable(read)and permissions.active is True,'current parent permission required')
    closed=False
    def current():
        try:
            return (not closed and runtime.permissions is permissions and permissions.active is True and
                permissions.admission_current==admission and permissions.read_current==read and runtime.binding==binding and
                engine_path.read_bytes()==engine_raw and intent_path.read_bytes()==intent_raw and
                (task_path is None or task_path.read_bytes()==task_raw))
        except Exception:return False
    need(current(),'startup permission changed')
    identity=dict(format='isolated-dsh-intent-factory-v1',binding=binding,root=str(root),gateway_home=str(home),claim=options['claim'],branch=branch,
        reviewer_version=reviewer_version,rules_version=rules_version,
        engine_factory=str(engine_path),engine_digest=fingerprint(engine_raw.hex()),engine_options_digest=fingerprint(options['engine_options']),
        intent_factory=str(intent_path),intent_digest=fingerprint(intent_raw.hex()),intent_options_digest=fingerprint(options['intent_options']))
    if progress_query is not None:identity['progress_query']=progress_query
    if task_path is not None:
        identity.update(task_factory=str(task_path),task_digest=fingerprint(task_raw.hex()),
            task_options_digest=fingerprint(options['task_options']))
    pin=root/'intent-factory-binding.json'
    if pin.exists():need(json.loads(pin.read_bytes())==identity,'restart intent binding changed')
    else:
        with pin.open('x',encoding='utf8')as stream:json.dump(identity,stream,ensure_ascii=False)
    scope=Scope('dsh',binding['project'])
    ledger=Ledger(root/'guard',scope,create=True)
    engine=await load(engine_path,'_owned_intent_engine_factory').create_engine(options['engine_options'])
    reviewer=None
    engine_close=engine.close
    reviewer_close=None
    tasks=None
    task_close=None
    try:
        need(current(),'parent disconnected during engine startup')
        from hindsight_api.models import RequestContext
        sources=HindsightSources(engine,RequestContext(internal=True),scope,binding['bank'])
        reviewer=await load(intent_path,'_owned_intent_reviewer_factory').create_reviewer(ledger,claim,options['intent_options'],
            reviewer_version=reviewer_version,rules_version=rules_version,is_authorized=current)
        need(type(reviewer)is CorrectionIntentReviewer and reviewer.ledger is ledger and reviewer.claim is claim and
            reviewer.reviewer_version==reviewer_version and reviewer.rules_version==rules_version,
            'reviewer must preserve exact fixed ledger Claim and versions')
        reviewer_check,reviewer_close=reviewer.check_current,reviewer.close
        def review_binding():
            return (id(reviewer.ledger),id(reviewer.claim),fingerprint(reviewer.claim.__dict__),id(reviewer.model),
                reviewer.reviewer_version,reviewer.rules_version,id(reviewer.is_authorized),reviewer.timeout,
                reviewer.closed,reviewer.check_current,reviewer._binding,reviewer.close,reviewer._pins)
        review_pin=review_binding()
        def review_current():
            try:
                return (current() and review_binding()==review_pin and reviewer_check()is True and
                    review_binding()==review_pin and current())
            except Exception:return False
        def allowed(admission_value):
            return current() and admission(admission_value)is True and current()
        storage=DshHostStorage(ledger,sources,bank_id=binding['bank'],scope_identity=binding['scope_identity'],
            is_authorized=allowed,review_correction_async=reviewer)
        if task_path is not None:
            from .task_worker_permissions import TaskWorkerBindings,task_request_current
            from .task_selection import TaskSelectionHost
            from .task_card_selection import TaskCardSelectionHost
            task_permission=(permissions.current,permissions.recheck_parent)
            need(all(callable(f)for f in task_permission),'existing worker task permissions required')
            task_pin=None
            def task_identity():
                host=tasks.host
                return (id(tasks),id(host),id(host.store),host.store.path.resolve(),host.store.client,host.store.project,
                    host.session,host.closed,tuple(id(getattr(host,n))for n in
                        ('is_current','environment','action_for','create_execution','execution_for','probe')),
                    tuple(getattr(host,n)for n in ('receive','view','propose_selected','request','close')),
                    getattr(host,'approve_card',None),tasks.current,tasks._store,tasks._path,tasks._scope,
                    tasks._session,tasks._callbacks)
            def task_authorized(event=None):
                try:
                    return (task_pin is not None and current() and
                        (permissions.current,permissions.recheck_parent)==task_permission and task_identity()==task_pin and
                        task_request_current()is True and task_identity()==task_pin and
                        (permissions.current,permissions.recheck_parent)==task_permission and current())
                except Exception:return False
            tasks=await load(task_path,'_owned_intent_task_factory').create_tasks(storage,options['task_options'],
                is_authorized=task_authorized)
            need(type(tasks)is TaskWorkerBindings and type(tasks.host)in(TaskSelectionHost,TaskCardSelectionHost),
                'expected exact existing task worker bindings')
            task_close=tasks.host.close
            need((tasks.host.store.client,tasks.host.store.project)==(scope.client,scope.project) and
                tasks.host.is_current is task_authorized and tasks.current()is True,
                'task host must preserve fixed project and supplied current policy')
            task_pin=task_identity()
            need(current() and task_identity()==task_pin and
                (permissions.current,permissions.recheck_parent)==task_permission,'parent changed during task startup')
        def read_current():
            return (review_current() and _permitted(read) and review_current())
        def correction_lookup(query):
            if progress_query is None or query!=progress_query:return None
            from .host_reader import CorrectionProgressRequest
            need(read_current(),'latest correction permission changed')
            # Select the latest barrier before examining eligibility. Excluded,
            # held or withdrawn heads must never reveal an earlier correction.
            with ledger.connect()as db:
                latest=db.execute("SELECT id,action FROM events WHERE claim=? AND action IN ('correct','withdraw') ORDER BY rev DESC LIMIT 1",(claim.key,)).fetchone()
                event_id=latest['id']if latest is not None else None
                if event_id is None:
                    # A private, checked absent identifier routes to the existing
                    # unknown renderer without falling through to ordinary recall.
                    event_id='unavailable-progress-'+fingerprint([binding,claim.key])
                    need(db.execute('SELECT 1 FROM events WHERE id=?',(event_id,)).fetchone()is None,
                        'unavailable progress identity collision')
            need(read_current(),'latest correction permission changed')
            return CorrectionProgressRequest(scope=scope,branch=branch,event_id=event_id)
        def create_reads(channel):
            return DshHostReads(ledger,sources,home=home,branch=branch,is_authorized=read_current,
                reader_factory=lambda:VerifiedHostReader(ledger,sources,[],branch=branch,
                    **({'correction_lookup':correction_lookup}if progress_query is not None else{})))
        async def close():
            nonlocal closed
            if closed:return
            closed=True
            try:
                try:
                    if task_close is not None:task_close()
                finally:
                    try:reviewer_close()
                    finally:await engine_close()
            finally:
                with (root/'intent-factory-close.json').open('w',encoding='utf8')as stream:
                    json.dump(dict(closed=True,binding=binding,binding_digest=fingerprint(identity),
                        revision=ledger.revision,production_installed=False),stream,ensure_ascii=False)
        need(review_current(),'parent disconnected during intent startup')
        return WorkerBindings(storage,create_reads=create_reads,close=close,tasks=tasks)
    except BaseException:
        closed=True
        try:
            try:
                if task_close is not None:task_close()
            finally:
                if reviewer_close is not None:reviewer_close()
                elif type(reviewer)is CorrectionIntentReviewer:reviewer.close()
        finally:await engine_close()
        raise
