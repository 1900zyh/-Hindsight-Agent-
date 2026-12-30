"""Provider-scoped comparison prefix caching and text-free daily usage counters."""
from contextlib import closing,contextmanager
from datetime import datetime,timezone,timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from urllib.parse import urlsplit

if __package__:
    from . import prefs
else:
    import prefs

OWNER='codex'
TEMPLATE='comparison-v2'


def payload(system, proposals, existing, model):
    """Keep reference IDs stable and isolate the changing proposals in a new message."""
    fixed=json.dumps(dict(existing=sorted(existing,key=lambda row:row['id'])),ensure_ascii=False)
    dynamic=json.dumps(dict(proposals=proposals),ensure_ascii=False)
    return dict(model=model,messages=[dict(role='system',content=system+'\n'+
        '数据归属 '+OWNER+'。existing 仅供比对，后续消息的 proposals 才是本次候选。'),
        dict(role='user',content=fixed),dict(role='user',content=dynamic)],
        response_format={'type':'json_object'},thinking={'type':'disabled'},temperature=0,max_tokens=2048,stream=False)


def supported(spec):
    mode=spec.get('cache_mode','auto')
    if mode not in ('auto','implicit','explicit','disabled'):return False
    try:
        url=urlsplit(spec['base_url'])
        secure=url.scheme=='https' or (url.scheme=='http' and url.hostname in ('localhost','127.0.0.1','::1'))
        return bool(secure and (mode=='explicit' or (mode=='auto' and spec.get('cache_capability')=='verified')))
    except (KeyError,TypeError,ValueError):return False


def identity(spec):
    # Only an opaque fingerprint is persisted. No URLs, keys or preference text.
    return hashlib.sha256(json.dumps([OWNER,TEMPLATE,spec.get('id'),spec.get('model'),spec.get('base_url'),
        spec.get('credential'),spec.get('cache_mode','auto'),spec.get('cache_capability','untested'),spec.get('cache_checked_at',0)],ensure_ascii=True,sort_keys=True).encode()).hexdigest()


@contextmanager
def _db():
    path=prefs.DB.parent/'comparison-cache.sqlite3'
    if path.resolve()!=path.absolute() or (path.exists() and (path.is_symlink() or path.stat().st_nlink!=1)):
        raise OSError('invalid_cache_statistics_path')
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=.25)) as db:
        db.row_factory=sqlite3.Row
        db.execute('''CREATE TABLE IF NOT EXISTS usage_daily (
            day TEXT,provider TEXT,mode TEXT,requests INTEGER,input INTEGER,read INTEGER,written INTEGER,
            output INTEGER,missing_usage INTEGER,errors INTEGER,elapsed_ms INTEGER,
            PRIMARY KEY(day,provider,mode))''')
        db.execute('CREATE TABLE IF NOT EXISTS compatibility (provider TEXT PRIMARY KEY,blocked_until REAL)')
        with db:yield db


def blocked(key):
    try:
        with _db() as db:
            row=db.execute('SELECT blocked_until FROM compatibility WHERE provider=?',(key,)).fetchone()
            return bool(row and row[0]>time.time())
    except (OSError,sqlite3.Error):return True


def block(key):
    try:
        with _db() as db:
            db.execute('INSERT OR REPLACE INTO compatibility VALUES (?,?)',(key,time.time()+86400))
            db.execute('DELETE FROM compatibility WHERE blocked_until<?',(time.time(),))
    except (OSError,sqlite3.Error):pass


def _count(value):
    return value if type(value) is int and 0<=value<=100_000_000 else None


def usage(response):
    raw=response.get('usage') if isinstance(response,dict) else None
    if not isinstance(raw,dict):return (0,0,0,0,1)
    details=raw.get('prompt_tokens_details') or raw.get('input_tokens_details') or {}
    if not isinstance(details,dict):details={}
    read=_count(details.get('cached_tokens',raw.get('prompt_cache_hit_tokens',raw.get('cache_read_input_tokens'))))
    written=_count(details.get('cache_creation_input_tokens',details.get('cache_write_tokens',raw.get('cache_creation_input_tokens',0))))
    total=_count(raw.get('prompt_tokens'))
    if total is None:
        base=_count(raw.get('input_tokens'))
        total=(base+(read or 0)+(written or 0) if 'cache_read_input_tokens' in raw or 'cache_creation_input_tokens' in raw else base) if base is not None else None
    if total is None:
        miss=_count(raw.get('prompt_cache_miss_tokens'))
        if read is not None and miss is not None:total=read+miss
    output=_count(raw.get('completion_tokens',raw.get('output_tokens')))
    missing=int(total is None or output is None or read is None or written is None)
    if total is not None and (read or 0)+(written or 0)>total:missing=1;read=written=0
    return total or 0,read or 0,written or 0,output or 0,missing


def record(key,mode,response,started,error=False):
    total,read,written,output,missing=usage(response)
    today=datetime.now(timezone.utc).date()
    try:
        with _db() as db:
            db.execute('''INSERT INTO usage_daily VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(day,provider,mode) DO UPDATE SET requests=requests+1,input=input+excluded.input,
                read=read+excluded.read,written=written+excluded.written,output=output+excluded.output,
                missing_usage=missing_usage+excluded.missing_usage,errors=errors+excluded.errors,
                elapsed_ms=elapsed_ms+excluded.elapsed_ms''',
                (today.isoformat(),key,mode,1,total,read,written,output,missing,int(error),
                 min(3_600_000,max(0,round((time.monotonic()-started)*1000)))))
            db.execute('DELETE FROM usage_daily WHERE day<?',((today-timedelta(days=29)).isoformat(),))
    except (OSError,sqlite3.Error):pass


def send(spec, request, call):
    """One message-end marker. Unsupported cache parameters fall back once without it."""
    key=identity(spec)
    explicit=supported(spec) and not blocked(key) and bool(json.loads(request['messages'][1]['content'])['existing'])
    data=request
    if explicit:
        data=dict(request,messages=[dict(row) for row in request['messages']])
        fixed=request['messages'][1]['content']
        data['messages'][1]['content']=[dict(type='text',text=fixed,cache_control={'type':'ephemeral'})]
    mode='explicit' if explicit else 'disabled' if spec.get('cache_mode')=='disabled' else 'implicit'
    started=time.monotonic()
    try:
        response=call(data)
    except Exception as exc:
        record(key,mode,None,started,True)
        if not explicit or getattr(exc,'http_status',0) not in (400,422):raise
        block(key)
        started=time.monotonic()
        try:response=call(request)
        except Exception:
            record(key,'fallback',None,started,True)
            raise
        record(key,'fallback',response,started)
        return response
    record(key,mode,response,started)
    return response


def status():
    path=prefs.DB.parent/'comparison-cache.sqlite3'
    result=dict(version=1,owner=OWNER,template=TEMPLATE,stage='comparison',requests=0,inputTokens=0,
        cachedTokens=0,cacheCreatedTokens=0,uncachedTokens=0,outputTokens=0,missingUsageRequests=0,errors=0,
        hitRate=None,byMode=[])
    if not path.exists():return result
    try:
        # Status reads never initialize a store or issue an upstream request.
        if path.resolve()!=path.absolute() or path.stat().st_nlink!=1:raise OSError
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
            for row in db.execute('SELECT mode,sum(requests),sum(input),sum(read),sum(written),sum(output),'
                'sum(missing_usage),sum(errors) FROM usage_daily WHERE day>=? GROUP BY mode',
                ((datetime.now(timezone.utc).date()-timedelta(days=29)).isoformat(),)):
                mode,requests,total,read,written,output,missing,errors=row
                result['byMode'].append(dict(mode=mode,requests=requests,inputTokens=total,cachedTokens=read,
                    cacheCreatedTokens=written,outputTokens=output,missingUsageRequests=missing,errors=errors))
                for key,value in zip(('requests','inputTokens','cachedTokens','cacheCreatedTokens','outputTokens',
                    'missingUsageRequests','errors'),row[1:]):result[key]+=value
        result['uncachedTokens']=max(0,result['inputTokens']-result['cachedTokens']-result['cacheCreatedTokens'])
        if result['inputTokens'] and not result['missingUsageRequests']:
            result['hitRate']=round(result['cachedTokens']/result['inputTokens'],6)
    except (OSError,sqlite3.Error):result['unavailable']=True
    return result
