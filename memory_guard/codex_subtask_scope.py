"""Explicit host-owned technical subtask proposals and bounded return envelopes.

This optional API is called by an owned full Responses transport before it
forwards provider outputs into native tool execution. It does not install a
proxy, infer authorization from model text or erase native conversation data.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
from uuid import UUID,uuid4
from .codex_input import CodexThread
RETURN_UNAVAILABLE='Technical subtask return unavailable.'

def require(ok,message):
    if not ok:raise PermissionError(message)
def unique(pairs):
    result={}
    for key,value in pairs:
        require(key not in result,'duplicate subtask JSON member');result[key]=value
    return result
def parsed(value):
    require(type(value)is str,'subtask JSON text required')
    return json.loads(value,object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in()).throw(ValueError('nonfinite subtask JSON')))
def clone(value):return json.loads(json.dumps(value,ensure_ascii=False,allow_nan=False))
def digest(value):return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def uuid(value):
    try:return type(value)is str and str(UUID(value))==value
    except ValueError:return False

@dataclass(frozen=True)
class TechnicalSubtask:
    """Exact technical prompt and finite return object registered by the owner.

    result_json is the approved data envelope, never model-generated permission.
    The host still verifies truth of technical results using its own evidence.
    """
    task_id:str
    prompt:str
    result_json:str
    def __post_init__(self):
        require(type(self.task_id)is str and 0<len(self.task_id)<=100,'fixed technical task required')
        require(type(self.prompt)is str and 0<len(self.prompt.encode())<=8192,'bounded explicit task prompt required')
        result=parsed(self.result_json)
        require(type(result)is dict and result.get('task_id')==self.task_id and len(self.result_json.encode())<=4096,'fixed technical return object required')

@dataclass(frozen=True)
class TechnicalStartup:
    """Independent owner-reviewed startup content inventory and output model.

    Each digest covers type/role/content, excluding provider message IDs.
    The inventory must be reviewed before this channel is constructed.
    Native tool descriptions and opaque request metadata are never forwarded.
    """
    model:str
    message_digests:tuple[str,...]
    def __post_init__(self):
        require(type(self.model)is str and 0<len(self.model)<=128,'explicit output model required')
        require(type(self.message_digests)is tuple and len(self.message_digests)<=16 and all(type(v)is str and len(v)==64 and all(c in '0123456789abcdef'for c in v)for v in self.message_digests),'explicit reviewed startup message digests required')

class CodexSubtaskScope:
    """One active primary turn and one registered fresh subtask at a time.

    is_current is the trusted supervisor's live, synchronous scope decision.
    The native child remains read-free. Full inherited forks are refused here
    because this mode only authorizes the exact explicitly registered prompt.
    """
    def __init__(self,parent,task,*,startup,is_current):
        require(type(parent)is CodexThread and parent.thread is not None and parent._active is not None and parent._active[2]is not None,'verified active parent required')
        require(type(task)is TechnicalSubtask and type(startup)is TechnicalStartup and callable(is_current),'trusted technical task startup and policy required')
        self.parent,self._parent,self.task,self._task,self.policy=parent,parent,task,task,is_current
        self.startup=self._startup=startup
        self._response_id='resp_guard_'+uuid4().hex
        self._active,self._thread,self._binding=parent._active,parent.thread,parent._binding
        self.closed=False;self._denied=False;self.proposal=None;self.child=None;self.child_hook=None;self.result=None;self.wait_call=None;self.completed=False;self.return_blocked=False
        self._parent_items=set();self.check()
    def check(self):
        def same():return not self.closed and not self._denied and self.parent is self._parent and self.task is self._task and self.startup is self._startup and self.parent._active==self._active and self.parent.thread==self._thread and self.parent._binding==self._binding
        require(same(),'subtask parent no longer current')
        try:value=self.policy()
        except BaseException:
            self._denied=True
            raise
        if hasattr(value,'__await__'):
            self._denied=True
            if hasattr(value,'close'):value.close()
            raise PermissionError('synchronous subtask policy required')
        if value is not True:self._denied=True
        require(value is True and same(),'subtask current grant unavailable')
    def close(self):self.closed=True
    def parent_request(self,body):
        self.check();require(type(body)is dict and type(body.get('input'))is list,'full parent request required')
        for item in body['input']:
            if item.get('role')in('user','assistant')or item.get('type')in('function_call','function_call_output'):
                self._parent_items.add(digest(item))
            if item.get('type')=='function_call_output'and self.proposal and item.get('call_id')==self.proposal['call_id']:
                output=parsed(item['output']);agent=output.get('agent_id')
                require(uuid(agent),'actual native spawn result required')
                require(self.child in(None,agent),'spawn result and actual child differ');self.child=agent
            if item.get('type')=='function_call_output'and self.wait_call and item.get('call_id')==self.wait_call:
                output=parsed(item['output'])
                require(type(output)is dict and set(output)=={'status','timed_out'}and output['timed_out']is False and type(output['status'])is dict and set(output['status'])=={self.child},'native wait must belong to the exact terminal child')
                status=output['status'][self.child]
                if self.return_blocked:require(status==dict(errored=RETURN_UNAVAILABLE),'blocked child return must remain the owned transport failure')
                else:
                    require(self.result is not None and type(status)is dict and set(status)=={'completed'}and digest(parsed(status['completed']))==self.result,'native completed wait differs from approved technical return')
                self.completed=True
        self.check()
    def parent_response(self,response):
        self.check();value=clone(response);items=value.get('output')
        require(type(items)is list and len(items)==1,'one bounded subtask response item required')
        item=items[0]
        if item.get('type')!='function_call':
            require(item.get('type')=='message'and item.get('role')=='assistant','unexpected parent output type')
            self.check();require(response==value,'parent response changed during check');return value
        require(item.get('namespace')=='multi_agent_v1','subtask transport owns only native multi_agent_v1')
        require(set(item)=={'type','id','call_id','name','namespace','arguments'}and type(item['id'])is str and bool(item['id']),'native tool envelope outside explicit scope')
        args=parsed(item.get('arguments'));require(type(args)is dict,'native subtask arguments required')
        if item.get('name')=='spawn_agent':
            require(self.proposal is None and not self.completed,'subtask proposal already used')
            require(set(args)<= {'message','fork_context'} and args.get('message')==self.task.prompt and args.get('fork_context',False)is False,'only the explicitly registered fresh technical prompt is authorized')
            require(type(item.get('call_id'))is str and item['call_id'],'native call identity missing')
            self.check();require(response==value,'spawn response changed during policy check')
            self.proposal=dict(call_id=item['call_id'],task=self.task.task_id,prompt_digest=digest(self.task.prompt));return value
        require(item.get('name')=='wait_agent'and self.proposal is not None and self.child is not None,'only registered child waits are authorized')
        require(set(args)<= {'targets','timeout_ms'} and args.get('targets')==[self.child]and type(args.get('timeout_ms',10000))is int and 10000<=args.get('timeout_ms',10000)<=3600000,'wait target outside technical subtask')
        self.check();require(response==value,'wait response changed during policy check');self.wait_call=item['call_id'];return value
    def child_request(self,body,headers,hook):
        self.check();require(self.proposal is not None,'child without approved native spawn')
        original_hook=clone(hook)
        def header(name):
            values=headers.get_all(name,[]);require(len(values)==1,'one native subtask identity header required');return values[0]
        meta=parsed(header('x-codex-turn-metadata'));agent=header('thread-id')
        require(type(hook)is dict and hook.get('agent_id')==agent and hook.get('session_id')==self._thread and hook.get('agent_type')=='default'and hook.get('hook_event_name')=='UserPromptSubmit'and hook.get('prompt')==self.task.prompt,'independent child hook differs from approved task')
        require(uuid(agent)and agent!=self._thread and self.child in(None,agent)and header('session-id')==self._thread,'actual fresh child identity differs')
        expected=dict(session_id=self._thread,thread_id=agent,turn_id=hook.get('turn_id'),root_turn_id=self._active[2],parent_thread_id=self._thread,parent_turn_id=self._active[2],thread_source='subagent',subagent_kind='thread_spawn',history_initialization='new')
        require(all(meta.get(k)==v for k,v in expected.items())and uuid(hook.get('turn_id')),'actual fresh child native lineage differs')
        fields={'model','input','stream','tools','tool_choice','parallel_tool_calls','reasoning','store','include','prompt_cache_key','client_metadata'}
        require(type(body)is dict and set(body)<=fields and {'model','input','stream','store'}<=set(body)and body['store']is False and body['stream']is True and body['model']==self.startup.model and type(body['input'])is list,'closed stateless child request required')
        require(len(json.dumps(body,ensure_ascii=False,allow_nan=False).encode())<=1048576,'bounded full child input required')
        snapshot=clone(body);items=snapshot['input']
        require(len(items)==len(self.startup.message_digests)+1,'only approved startup and unique technical prompt allowed')
        projected=[]
        for item in items:
            require(type(item)is dict and set(item)<= {'type','id','role','content'}and {'type','role','content'}<=set(item)and item['type']=='message'and item['role']in('developer','user')and type(item['content'])is list and item['content'],'closed explicit startup message required')
            require('id'not in item or type(item['id'])is str and len(item['id'].encode())<=256,'bounded source message ID required')
            require(all(type(part)is dict and set(part)=={'type','text'}and part['type']=='input_text'and type(part['text'])is str for part in item['content']),'startup contains unsupported input data')
            projected.append({k:item[k]for k in('type','role','content')})
        require(tuple(digest(item)for item in projected[:-1])==self.startup.message_digests,'startup differs from independently reviewed inventory')
        require(projected[-1]==dict(type='message',role='user',content=[dict(type='input_text',text=self.task.prompt)]),'unique child technical prompt differs')
        self.check();require(body==snapshot and hook==original_hook,'child request or hook changed during policy check')
        self.child,self.child_hook=agent,clone(hook)
        # Build the explicitly approved child transport. No source IDs, cache
        # key, client metadata, model tool descriptions or reasoning options flow.
        return dict(model=self.startup.model,input=[dict(item,id='msg_guard_input_'+str(i))for i,item in enumerate(projected)],stream=True,store=False,tools=[],tool_choice='none',parallel_tool_calls=False)
    def child_response(self,response,*,agent):
        """Check the complete buffered response before emitting any SSE bytes."""
        self.check();require(agent==self.child and self.child_hook is not None and self.result is None and not self.return_blocked,'child result binding unavailable')
        require(type(response)is dict and len(json.dumps(response,ensure_ascii=False,allow_nan=False).encode())<=8192,'bounded full child response required')
        value=clone(response);items=value.get('output')
        require(set(value)=={'id','status','output'}and value['status']=='completed'and type(value['id'])is str and bool(value['id']),'closed child response envelope required')
        require(type(items)is list and len(items)==1,'one complete structured child result required')
        item=items[0];parts=item.get('content')
        require(set(item)=={'type','role','id','status','content'}and type(item['id'])is str and bool(item['id']),'closed child message envelope required')
        require(item.get('type')=='message'and item.get('role')=='assistant'and item.get('status')=='completed'and type(parts)is list and len(parts)==1 and parts[0].get('type')=='output_text'and parts[0].get('annotations',[])==[],'only structured terminal technical output is authorized')
        require(set(parts[0])=={'type','text','annotations'},'closed technical output part required')
        require(type(parts[0]['text'])is str and len(parts[0]['text'].encode())<=4096,'bounded technical result text required')
        result=parsed(parts[0].get('text'))
        require(digest(result)==digest(parsed(self.task.result_json)),'child return data outside explicit technical scope')
        self.check();require(response==value,'child response changed during policy check');self.result=digest(result)
        # Source response IDs are untrusted output channels. Publish only owned
        # identifiers and canonical approved JSON after full validation.
        return dict(id=self._response_id,status='completed',output=[dict(type='message',role='assistant',id='msg_guard_result_'+self._response_id[11:],status='completed',content=[dict(type='output_text',text=json.dumps(result,ensure_ascii=False,sort_keys=True,separators=(',',':')),annotations=[])])])
    def block_return(self,*,agent):
        """Trusted transport emits only its fixed failure after refusing a result."""
        self.check();require(agent==self.child and self.result is None,'cannot retire an already approved return')
        self.return_blocked=True
