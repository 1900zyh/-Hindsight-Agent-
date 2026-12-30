"""Add bounded-failure progress and authenticated per-task retry to existing views."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
import manual_extract as base
from llm_settings import save

ROOT=Path(__file__).resolve().parent
MARKER='// Hindsight reviewed extraction tasks v1'
WORKER_MARKER='# Hindsight reviewed extraction tasks v1'
API_MARKER='// Hindsight reviewed extraction API v1'
original_client=base.render_client
original_worker=base.render_worker
original_api=base.render_api


def render_client(data,key):
    text=data.decode('utf8')
    if MARKER in text:return data
    if base.MARKER not in text:text=original_client(data,key).decode('utf8')
    # Preserve the installed extraction modes and owner-specific interaction.
    text,n=re.subn(r'(const hsExtractLabels\s*=\s*Object\.freeze\(\{)',r"\1review:'待检查',",text,count=1)
    if n!=1:raise ValueError('Extraction labels not found')
    anchor="  let label=hsExtractLabels[raw.state];"
    text=base.replace(text,anchor,anchor+"\n  if(raw.state==='review')label='本次自动处理结束，有任务待检查';")
    anchor="+raw.newActive;"
    text=base.replace(text,anchor,"+raw.newActive+' · 待检查 '+(raw.reviewCount||0);")
    text=base.replace(text,"    h('span',{role:'status'","    h(HsReviewTasks,{React,owner,data,onChange:()=>load()}),\n    h('span',{role:'status'")
    helper=(ROOT/'review_tasks.js').read_text('utf8')
    text=base.replace(text,'const hsEventNames =',helper+'\nconst hsEventNames =')
    output=text.encode()
    subprocess.run(['node','--check','-'],input=output,capture_output=True,check=True,timeout=20)
    return output


def render_worker(data):
    text=original_worker(data).decode('utf8')
    if WORKER_MARKER in text:
        return text.replace("return {'ok':True,'owner':owner,'summary':dict(activity.snapshot(),extraction=manual.status())}",
                            "return {'ok':True,'owner':owner,'items':[],'summary':dict(activity.snapshot(),extraction=manual.status())}").encode()
    match=re.search(r"(?m)^    action\s*=\s*data.get\('action'\)",text)
    if not match:raise ValueError('Worker action anchor not found')
    anchor=match[0]
    addition="""
    if action == 'review_retry':
        if owner != 'codex' or set(data) != {'action','id'}:
            raise OperationError('invalid')
        review = importlib.import_module(prefs.__package__ + '.queue_review')
        try:
            review.retry(data['id'])
        except ValueError as exc:
            raise OperationError('extraction_paused' if str(exc)=='extraction_paused' else 'invalid') from None
        manual = importlib.import_module(prefs.__package__ + '.manual')
        return {'ok':True,'owner':owner,'items':[],'summary':dict(activity.snapshot(),extraction=manual.status())}
"""
    text=base.replace(text,anchor,anchor+addition)
    output=(WORKER_MARKER+'\n'+text).encode();compile(output,'worker.py','exec')
    return output


def render_api(data):
    text=original_api(data).decode('utf8')
    if API_MARKER in text:return text.encode()
    anchor='if (readActions.has(body.action)'
    pos=text.index(anchor)
    text=text[:pos]+"if (body.action === 'review_retry') return fields(body,'action','id') && typeof body.id === 'string' && /^[a-f0-9]{64}$/.test(body.id)\n  "+text[pos:]
    anchor='if (!validBody(body)'
    pos=text.index(anchor)
    text=text[:pos]+"if (body?.action === 'review_retry' && owner !== 'codex') return deny(400,'invalid')\n    "+text[pos:]
    output=(API_MARKER+'\n'+text).encode()
    subprocess.run(['node','--check','-'],input=output,capture_output=True,check=True,timeout=20)
    return output


def platform_root(root):
    root=root.resolve()
    prefix=chr(92)*2+'?'+chr(92)
    if os.name=='nt' and not str(root).startswith(prefix):
        root=Path(prefix+str(root))
    return root


def plan(root):
    root=platform_root(root)
    old=(base.render_client,base.render_worker,base.render_api)
    try:
        base.render_client,base.render_worker,base.render_api=render_client,render_worker,render_api
        return base.plan(root)
    finally:
        base.render_client,base.render_worker,base.render_api=old


def install(root,changes):
    root=platform_root(root)
    done=[]
    try:
        for rel,(before,after) in changes.items():
            path=base.local(root,rel)
            if (path.read_bytes() if path.exists() else None)!=before:raise ValueError('Concurrent file change')
            save(path,after);done.append(rel)
        if plan(root):raise ValueError('Installation verification failed')
    except Exception:
        for rel in reversed(done):
            before,after=changes[rel];path=root/rel
            if path.read_bytes()==after:
                if before is None:path.unlink()
                else:save(path,before)
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-root',type=Path,default=ROOT)
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args();root=args.web_root.resolve();changes=plan(root)
    print('Reviewed task files to update',len(changes))
    if changes and not args.dry_run:install(root,changes)
