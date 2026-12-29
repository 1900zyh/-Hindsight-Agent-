"""Install the manual Codex extraction control in the existing local dashboard."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from refresh_all import CHUNKS, PACKAGE, STATE, local
import preference_events
from llm_settings import cached_references

ROOT=Path(__file__).resolve().parent
PRIVATE=PACKAGE/'standalone/local-preferences'
ASSETS=('2104qeq0wn4el.js','1bw_5o_4nx688.js')
MARKER='// Hindsight manual extraction control v1'
WORKER_MARKER='# Hindsight manual extraction backend v1'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def replace(text,old,new):
    if text.count(old)!=1:
        raise ValueError('Unsupported manual extraction integration anchor')
    return text.replace(old,new)


def render_api(data):
    text=data.decode('utf8')
    if MARKER in text:return data
    text=replace(text,"internal: 500,","internal: 500, extraction_paused: 409,")
    text=replace(text,"body.action === 'sync') return fields(body, 'action')",
                 "['sync','extract'].includes(body.action)) return fields(body, 'action')")
    text=replace(text,"if (!validBody(body)) return deny(400, 'invalid')",
                 "if (!validBody(body) || (body.action === 'extract' && owner !== 'codex')) return deny(400, 'invalid')")
    output=(MARKER+'\n'+text).encode()
    subprocess.run(['node','--check','-'],input=output,capture_output=True,check=True,timeout=20)
    return output


def render_worker(data):
    text=data.decode('utf8')
    if WORKER_MARKER in text:return data
    text=replace(text,"if action in ('summary', 'list', 'sync'):","if action in ('summary', 'list', 'sync', 'extract'):")
    anchor="    if action in ('save', 'remove', 'sync') and prefs.pending_count():"
    addition="""    if action == 'extract':
        if owner != 'codex':
            raise OperationError('invalid')
        try:
            manual = importlib.import_module(prefs.__package__ + '.manual')
            manual.request()
        except ValueError:
            raise OperationError('extraction_paused') from None
"""
    text=replace(text,anchor,addition+anchor)
    text=replace(text,"    result['summary'] = activity.snapshot()", """    result['summary'] = activity.snapshot()
    if owner == 'codex':
        manual = importlib.import_module(prefs.__package__ + '.manual')
        result['summary']['extraction'] = manual.status()""")
    output=(WORKER_MARKER+'\n'+text).encode()
    compile(output,'worker.py','exec')
    return output


def render_client(data,key):
    text=data.decode('utf8')
    if MARKER in text:
        start=text.index('const hsExtractLabels =')
        end=text.index('function HsManualExtract(',start)
        helper=(ROOT/'manual_extract.js').read_text('utf8')
        prefix=helper[helper.index('const hsExtractLabels ='):helper.index('function HsManualExtract(')]
        output=(text[:start]+prefix+text[end:]).encode()
        subprocess.run(['node','--check','-'],input=output,capture_output=True,check=True,timeout=20)
        return output
    text=preference_events.render(data).decode('utf8')
    helper=(ROOT/'manual_extract.js').read_text('utf8')
    text=replace(text,"const hsEventNames =",MARKER+'\n'+helper+'\nconst hsEventNames =')
    text=replace(text,"const hsErrors = {","const hsErrors = {\n  extraction_paused:'学习已暂停，请先恢复学习后再开始提取。',")
    if key==ASSETS[0]:
        anchor="jsx('button',{className:'dsh-action',type:'button',onClick:refresh,children:'刷新状态'}),"
        text=replace(text,anchor,"jsx(HsManualExtract,{React:t,jsx:s,owner:profile.owner}),\n        "+anchor)
    else:
        anchor="button('refresh',busy==='list'?'刷新中…':'刷新',()=>request({action:'list'}),'','refresh',!!busy),"
        text=replace(text,anchor,"h(HsManualExtract,{React:s,owner}),\n        "+anchor)
    result=text.encode()
    subprocess.run(['node','--check','-'],input=result,capture_output=True,check=True,timeout=20)
    return result


def plan(root):
    root=root.resolve()
    state_before=local(root,STATE).read_bytes()
    state=json.loads(state_before)
    if state.get('version')!='1.4.1':raise ValueError('Expected control plane 1.4.1')
    outputs=state['zh_ui']['outputs']
    changes={}
    links={}
    for key in ASSETS:
        info=state['scripts'][key]
        old=CHUNKS/info['file']
        before=local(root,old).read_bytes()
        if sha(before)!=info['sha256'] or outputs.get(old.as_posix())!=sha(before):
            raise ValueError('Changed active client asset')
        after=render_client(before,key)
        if after==before:continue
        digest=sha(after);new=CHUNKS/(digest[:13]+'.js')
        if local(root,new).exists():
            if (root/new).read_bytes()!=after:raise ValueError('Asset name conflict')
        else:changes[new]=(None,after)
        links[old.name.encode()]=new.name.encode()
        info.update(file=new.name,sha256=digest)
        outputs[new.as_posix()]=digest
        changes.update(cached_references(root,{old.name},new.name))
    hits={old:0 for old in links}
    for filename,digest in list(outputs.items()):
        rel=Path(filename)
        if not rel.is_relative_to(PACKAGE/'standalone/.next/server'):continue
        before=local(root,rel).read_bytes()
        if sha(before)!=digest:raise ValueError('Changed server reference')
        after=before
        for old,new in links.items():
            hits[old]+=before.count(old);after=after.replace(old,new)
        if len(before)!=len(after):raise ValueError('RSC length changed')
        if before!=after:
            changes[rel]=(before,after);outputs[filename]=sha(after)
    if any(n==0 for n in hits.values()):raise ValueError('Missing client references')
    inventory_rel=PRIVATE/'install.json'
    inventory_before=local(root,inventory_rel).read_bytes()
    inventory=json.loads(inventory_before)
    if inventory.get('owner')!='hindsight-local-preferences-v3':raise ValueError('Unsupported local API')
    host=PACKAGE/'standalone/node_modules/next/dist/server/lib/start-server.js'
    if sha(local(root,host).read_bytes())!=inventory['host']:raise ValueError('Changed local API mount')
    for name,digest in inventory['files'].items():
        before=local(root,PRIVATE/name).read_bytes()
        if sha(before)!=digest:raise ValueError('Changed private backend')
        after=render_api(before) if name=='local-api.cjs' else render_worker(before) if name=='worker.py' else before
        if after!=before:
            changes[PRIVATE/name]=(before,after);inventory['files'][name]=sha(after)
    inventory_after=(json.dumps(inventory,sort_keys=True,indent=2)+'\n').encode()
    if inventory_after!=inventory_before:changes[inventory_rel]=(inventory_before,inventory_after)
    state['manual_extract']={'version':1,'owner':'codex'}
    report=(json.dumps(state,ensure_ascii=False,indent=2)+'\n').encode()
    if report!=state_before:changes[STATE]=(state_before,report)
    return changes


def install(root,changes):
    import refresh_all
    original=refresh_all.plan
    try:
        refresh_all.plan=plan
        refresh_all.apply(root,changes)
    finally:
        refresh_all.plan=original


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    edits=plan(ROOT)
    print('Manual extraction files to update',len(edits))
    if edits and not args.dry_run:install(ROOT,edits)
