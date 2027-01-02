"""Current-session task selection around the existing TaskStore action guards.

Input identity and reply_to come from the trusted live SDK ingress. Text does
not choose a command, grant origin, proposal version or operation identifier.
The startup action policy and execution factory remain trusted host callbacks.
"""
from dataclasses import dataclass
from functools import wraps
from threading import Lock
import inspect

from .ledger import Scope
from .tasks import TaskStore, _check, _selector, _excluded
from .ledger import encode, fingerprint
from .task_resume import TaskResumeRequest, _resume, _project
from .task_execution import TaskExecutionHost, clone


@dataclass(frozen=True, kw_only=True)
class TaskUserInput:
    session: str
    turn: str
    source: str
    text: str
    reply_to: str = ''
    origin: str = 'live_user'


def synchronous(callback):
    result = callback()
    if inspect.isawaitable(result):
        if inspect.iscoroutine(result):
            result.close()
        raise TypeError('expected a synchronous current-session policy')
    return result


def one_session_call(method):
    @wraps(method)
    def invoke(self,*args,**kwargs):
        if not self._flight.acquire(blocking=False):
            raise RuntimeError('task selection session already processing an input or tool')
        try:
            return method(self,*args,**kwargs)
        finally:
            self._flight.release()
    return invoke


class TaskSelectionHost:
    """One live session's selection and proposal, using durable existing guards.

    receive is a read/confirmation ingress, never execution. propose_selected
    registers the exact action which the host must display with this question.
    A later SDK tool calls request('start'/'continue') with its live recheck.
    A fresh exact approval can submit once through TaskExecutionHost. Existing
    runs and unknown receipts only observe their already owned execution host.
    """
    def __init__(self, store, *, session, is_current, environment, action_for,
                 create_execution, execution_for=lambda task_id: None, probe=None):
        if type(store) is not TaskStore:
            raise TypeError('expected a real project task store')
        _check(session)
        if not all(callable(f) for f in (is_current,environment,action_for,create_execution,execution_for)) or probe is not None and not callable(probe):
            raise TypeError('expected trusted session policies and execution registry')
        self.store,self.session=store,session
        self.is_current,self.environment,self.action_for=is_current,environment,action_for
        self.create_execution,self.execution_for,self.probe=create_execution,execution_for,probe
        self._flight=Lock()
        self.selected=None
        self.pending=None
        self.closed=False
        self.last_input=None
        self.executions={}
        self.approved={}

    def _live(self,event=None):
        if self.closed or synchronous(lambda:self.is_current(event)) is not True or self.closed:
            raise PermissionError('current task session unavailable')
        live=synchronous(self.environment)
        if type(live) is not dict:
            raise TypeError('expected live task environment')
        snapshot=clone(live)
        # Environment and policy are trusted callbacks but may synchronously
        # dispose their owning session. This bounded second check is not a loop.
        if self.closed or synchronous(lambda:self.is_current(event)) is not True or self.closed:
            raise PermissionError('task session changed during environment lookup')
        return snapshot

    def _event(self,event):
        if type(event) is not TaskUserInput or event.session!=self.session or event.origin!='live_user':
            raise PermissionError('expected independently attested live user input')
        _check(event.turn,event.source)
        if not isinstance(event.text,str) or not event.text.strip() or len(event.text)>4000:
            raise ValueError('expected bounded current user text')
        if not isinstance(event.reply_to,str):
            raise ValueError('expected current host reply-to identity')
        return self._live(event)

    def _view(self,query,live,*,task_id=None):
        request=TaskResumeRequest(scope=Scope(self.store.client,self.store.project),task_id=task_id,
            session=self.session,environment=live,probe=self.probe)
        observations=[]
        result=_resume(self.store,query,request,live,None,observations)
        return result,_project(result,live)

    def _view_state(self):
        # Read all scoped heads. Updating a sibling need not change max revision.
        if not self.store.path.is_file():
            return fingerprint(['missing', self.store.scope])
        with self.store._db(timeout=.3) as db:
            heads=[]
            for row in db.execute('SELECT * FROM task_events WHERE scope=? AND rowid IN '
                    '(SELECT MAX(rowid) FROM task_events WHERE scope=? GROUP BY task) ORDER BY task',
                    (self.store.scope,self.store.scope)):
                task=row['task']
                current=db.execute('SELECT event,revision,snapshot,recorded FROM task_events '
                    'WHERE scope=? AND task=? AND revision IS NOT NULL ORDER BY revision DESC LIMIT 1',
                    (self.store.scope,task)).fetchone()
                refs=[tuple(r)for r in db.execute('SELECT event,ref,excluded(ref) FROM task_origins '
                    'WHERE scope=? AND task=? ORDER BY event,ref',(self.store.scope,task))]
                heads.append([dict(row),dict(current)if current is not None else None,
                    bool(_excluded(db,self.store.scope,task)),refs])
            leases=[dict(row)for row in db.execute('SELECT * FROM task_leases WHERE scope=? ORDER BY task',
                (self.store.scope,))]
        return fingerprint([self.store.scope,heads,leases])

    @one_session_call
    def view(self):
        """Project the attested input without receiving or executing anything.

        The opaque revision binds scoped event heads, privacy, environment,
        current input, selection, lease and observed run evidence.
        """
        event=self.last_input
        if type(event)is not TaskUserInput:
            raise PermissionError('no attested task input for this session')
        event_snapshot=encode(event.__dict__)
        selected=self.selected
        live=self._event(event)
        before=self._view_state()
        observations=[]
        request=TaskResumeRequest(scope=Scope(self.store.client,self.store.project),task_id=selected,
            session=self.session,environment=live,probe=self.probe)
        result=_resume(self.store,event.text,request,live,None,observations)
        row=_project(result,live)
        from .task_runtime_view import runtime_view
        observation=runtime_view(result,live,observations)
        if observation is not None:
            row['运行观察']=observation
        projection_snapshot=encode([live,result,observations,row])
        # Complete the final trusted environment/policy callbacks before
        # re-reading store state and plain local selection/input identities.
        final_live=self._event(event)
        after=self._view_state()
        if (before!=after or self.last_input is not event or encode(event.__dict__)!=event_snapshot or
                self.selected!=selected or encode(final_live)!=encode(live) or
                encode([live,result,observations,row])!=projection_snapshot):
            raise PermissionError('task projection changed during read')
        if len(encode(row).encode())>1800:
            raise ValueError('task projection exceeds bounded context')
        identity=dict(session=event.session,turn=event.turn,source=event.source)
        revision=fingerprint([after,selected,event_snapshot,final_live,result.get('lease'),observations,row])
        return clone(dict(status=result['status'],execute=False,view=row,revision=revision,input=identity))

    @one_session_call
    def receive(self,event):
        return self._receive(event)

    def _receive(self,event):
        live=self._event(event)
        if self.pending is not None and event.reply_to:
            plan=self.pending
            result=self.store.confirm(plan['task_id'],plan['action'],session=self.session,
                turn=event.reply_to,version=plan['version'],reply=event.text,source=event.source,origin='live_user')
            self._event(event)
            if result['status']=='approved':
                self.selected=plan['task_id']
                self.approved[self.selected]=clone(plan)
                self.pending=None
            self.last_input=event
            return dict(status=result['status'],execute=False,confirmation=result,task_id=self.selected)
        # An ordinary new question expires the earlier question through the
        # store's existing proposal lifecycle. No text guesses reply_to.
        if self.pending is not None:
            self.store.end_turn(self.session,self.pending['turn'])
            self.pending=None
        # Existing selector grammar distinguishes anonymous continuation from a
        # newly named target. A named request is resolved across current tasks.
        prior=self.selected if not _selector(event.text) else None
        result,view=self._view(event.text,live,task_id=prior)
        self._event(event)
        task=result.get('task')
        self.selected=task['task_id'] if task is not None else None
        self.last_input=event
        return dict(status=result['status'],execute=False,view=view,task_id=self.selected)

    @one_session_call
    def select(self,event):
        """Use existing selector grammar afresh, including ambiguous choices."""
        self._event(event)
        if self.pending is not None:
            self.store.end_turn(self.session,self.pending['turn'])
            self.pending=None
        self.selected=None
        self.approved.clear()
        return self._receive(event)

    @one_session_call
    def propose_selected(self,question_turn):
        _check(question_turn)
        live=self._live(self.last_input)
        if self.selected is None:
            return dict(status='choose',execute=False)
        selected=self.selected
        result,_view=self._view('',live,task_id=selected)
        self._live(self.last_input)
        task=result.get('task')
        if result['status']!='ready' or task is None:
            return dict(status=result['status'],execute=False)
        action=synchronous(lambda:self.action_for(clone(task)))
        _check(action)
        self._live(self.last_input)
        if self.selected!=selected:
            raise PermissionError('task selection changed before proposal')
        plan=self.store.propose(selected,action,session=self.session,turn=question_turn,
            expected_revision=task['revision'])
        if plan['status']=='pending':
            self.pending=dict(task_id=self.selected,action=action,version=plan['version'],
                revision=task['revision'],turn=question_turn)
        return dict(plan,execute=False,task_id=self.selected,action=action)

    @one_session_call
    def request(self,operation,*,recheck):
        if operation not in ('start','continue') or not callable(recheck):
            raise ValueError('expected a fixed SDK task operation')
        def current():
            self._live(self.last_input)
            if synchronous(recheck) is not True:
                raise PermissionError('SDK task execution binding unavailable')
            self._live(self.last_input)
            return True
        current()
        selected=self.selected
        if selected is None:
            return dict(status='choose',executed=False)
        live=self._live(self.last_input)
        result,_view=self._view('',live,task_id=selected)
        current()
        task=result.get('task')
        if task is None:
            return dict(status=result['status'],executed=False)
        existing=self.executions.get(selected)
        if existing is None:
            existing=synchronous(lambda:self.execution_for(selected))
        if existing is not None and (type(existing) is not TaskExecutionHost or existing.store.path!=self.store.path or
                (existing.store.client,existing.store.project,existing.binding.task_id)!=(self.store.client,self.store.project,selected)):
            raise PermissionError('owned execution registry mismatch')
        if operation=='continue':
            current()
            return existing.continue_task(recheck=current) if existing is not None else dict(status=result['status'],executed=False)
        action=synchronous(lambda:self.action_for(clone(task)))
        current()
        _check(action)
        grant=self.store.authorization(selected,action)
        confirmed=self.approved.get(selected)
        if (grant['status']!='approved' or confirmed is None or
                (confirmed['version'],confirmed['revision'],confirmed['action'])!=
                (grant.get('version'),task['revision'],action)):
            current()
            return existing.continue_task(recheck=current) if existing is not None else dict(status=result['status'],executed=False)
        if result['status']!='ready':
            return dict(status=result['status'],executed=False)
        current()
        execution=synchronous(lambda:self.create_execution(clone(task),clone(grant),self.session))
        if (type(execution) is not TaskExecutionHost or execution.store.path!=self.store.path or
                (execution.store.client,execution.store.project)!=(self.store.client,self.store.project) or
                (execution.binding.task_id,execution.binding.action,execution.binding.version,
                 execution.binding.revision,execution.binding.session)!=(selected,action,grant['version'],task['revision'],self.session)):
            raise PermissionError('selected execution factory changed fixed action')
        current()
        if self.selected!=selected:
            raise PermissionError('task selection changed before SDK dispatch')
        self.executions[selected]=execution
        return execution.start(recheck=current)

    def close(self):
        if self.closed:return
        self.closed=True
        if self.pending is not None:
            self.store.end_turn(self.session,self.pending['turn'])
        self.pending=None
        self.selected=None
        self.approved.clear()
