"""Install owner-isolated manual extraction controls in the existing local dashboard."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from refresh_all import CHUNKS, PACKAGE, STATE, local
import preference_events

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
    output=(ROOT/'local-api.cjs').read_bytes()
    subprocess.run(['node','--check','-'],input=output,capture_output=True,check=True,timeout=20)
    return output


def render_worker(data):
    # Publish the complete generic worker so upgrades retain both owners.
    output=(ROOT/'worker.py').read_bytes()
    compile(output,'worker.py','exec')
    return output


def render_client(data,key):
    text=data.decode('utf8')
    if "extraction_busy:" not in text:
        text=replace(text,'const hsErrors = {',"const hsErrors = {\n  extraction_busy:'已有另一种模式的提取任务，请等待完成后再切换。',")
    if MARKER in text:
        start=text.index(MARKER)
        end=text.index('const hsEventNames =',start)
        helper=client_helper()
        output=(text[:start]+MARKER+'\n'+helper+'\n'+text[end:]).encode()
        subprocess.run(['node','--check','-'],input=output,capture_output=True,check=True,timeout=20)
        return output
    text=preference_events.render(data).decode('utf8')
    helper=client_helper()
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


def client_helper():
    css=(ROOT/'extraction_layout.css').read_text('utf8')
    return ('const hsExtractionCSS='+json.dumps(css,ensure_ascii=False)+';\n'+
            (ROOT/'manual_extract.js').read_text('utf8'))


def cached_references(root,outputs,targets,planned=None):
    """Update verified historical preference chunks in Next's persisted cache."""
    replacements={}
    anchors={ASSETS[0]:'jsx(HsManualExtract,{React:t,jsx:s,owner:profile.owner})',
             ASSETS[1]:'h(HsManualExtract,{React:s,owner})'}
    for filename,digest in outputs.items():
        rel=Path(filename)
        if rel.parent!=CHUNKS or rel.suffix!='.js':
            continue
        source=planned[rel][1] if planned and rel in planned else local(root,rel).read_bytes()
        if sha(source)!=digest:
            raise ValueError('Changed historical client asset')
        if b'function HsManualExtract' not in source:
            continue
        for key,anchor in anchors.items():
            target=targets[key]
            if rel.name!=target and anchor.encode() in source:
                replacements[rel.name.encode()]=target.encode()
    cache=PACKAGE/'standalone/.next/server/route-cache'
    folder=local(root,cache)
    if not folder.exists():
        return {}
    changes={}
    for directory,folders,files in os.walk(folder,followlinks=False):
        folders[:]=[name for name in folders if (Path(directory)/name).resolve()==Path(directory)/name
                    and not (Path(directory)/name).is_symlink()]
        for name in files:
            rel=(Path(directory)/name).relative_to(root)
            if rel.suffix not in ('.html','.rsc','.js','.json'):
                continue
            try:
                before=local(root,rel).read_bytes()
            except FileNotFoundError:
                # Next can evict route cache entries while a read-only plan
                # is being prepared. Packaged source hashes stay mandatory.
                continue
            after=before
            for old,new in replacements.items():
                after=after.replace(old,new)
            if before!=after:
                if len(before)!=len(after):
                    raise ValueError('Cached RSC reference length changed')
                changes[rel]=(before,after)
    return changes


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
    # Persisted route-cache HTML/RSC can survive service restarts and retain
    # older Codex-only chunks even when packaged templates are already current.
    changes.update(cached_references(root,outputs,{key:state['scripts'][key]['file'] for key in ASSETS},changes))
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
    state['manual_extract']={'version':2,'owners':['codex','dsh']}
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
    parser.add_argument('--web-root',type=Path,required=True)
    args=parser.parse_args()
    edits=plan(args.web_root)
    print('Manual extraction files to update',len(edits))
    if edits and not args.dry_run:install(args.web_root,edits)
