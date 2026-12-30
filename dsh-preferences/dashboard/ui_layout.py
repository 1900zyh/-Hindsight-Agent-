"""Publish preference UI assets without changing the API, workers or services."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from refresh_all import CHUNKS,PACKAGE,STATE,local
import refresh_all

ROOT=Path(__file__).resolve().parent
ASSETS=('2104qeq0wn4el.js','1bw_5o_4nx688.js')
MARKER='// Hindsight manual extraction control v1'


def sha(data):return hashlib.sha256(data).hexdigest()


def between(text,start,end,replacement):
    if text.count(start)!=1 or text.count(end)!=1:
        raise ValueError('Unsupported preference UI anchor')
    a=text.index(start);b=text.index(end,a)
    return text[:a]+replacement+'\n'+text[b:]


def render(data,key):
    text=data.decode('utf8')
    css=(ROOT/'extraction_layout.css').read_text('utf8')
    helper='const hsExtractionCSS='+json.dumps(css,ensure_ascii=False)+';\n'+(ROOT/'manual_extract.js').read_text('utf8')
    text=between(text,MARKER,'const hsEventNames =',MARKER+'\n'+helper)
    if key==ASSETS[0]:
        text=between(text,'// The folder card uses counts','function hsFolderIcon',
                     (ROOT/'panel.js').read_text('utf8'))
    elif key==ASSETS[1]:
        text=between(text,'// Only the two explicit desktop profile routes mount',
                     'let ln="hindsight.memories.subTab";',
                     (ROOT/'detail.js').read_text('utf8'))
    else:
        raise ValueError('Unknown preference UI asset')
    result=text.encode('utf8')
    subprocess.run(['node','--check','-'],input=result,capture_output=True,check=True,timeout=20)
    return result


def caches(root,outputs,targets,planned):
    replacements={}
    for filename,digest in list(outputs.items()):
        rel=Path(filename)
        if rel.parent!=CHUNKS or rel.suffix!='.js':continue
        data=planned[rel][1] if rel in planned else local(root,rel).read_bytes()
        if sha(data)!=digest:raise ValueError('Changed known client asset')
        if b'function HsManualExtract' not in data:continue
        key=ASSETS[0] if b'function hsOverview' in data else ASSETS[1] if b'function HsPreferences' in data else None
        if key and rel.name!=targets[key]:replacements[rel.name.encode()]=targets[key].encode()
    folder=local(root,PACKAGE/'standalone/.next/server/route-cache')
    changes={}
    if not folder.exists():return changes
    for path in folder.rglob('*'):
        if not path.is_file() or path.suffix not in ('.rsc','.html','.js','.json'):continue
        rel=path.relative_to(root)
        try:before=local(root,rel).read_bytes()
        except FileNotFoundError:continue
        after=before
        for old,new in replacements.items():after=after.replace(old,new)
        if len(after)!=len(before):raise ValueError('Cached RSC length changed')
        if before!=after:changes[rel]=(before,after)
    return changes


def plan(root,runtime_aliases=None):
    root=root.resolve();before=local(root,STATE).read_bytes();state=json.loads(before)
    if state.get('version')!='1.4.1':raise ValueError('Expected control plane 1.4.1')
    outputs=state['zh_ui']['outputs'];changes={};links={};targets={};rendered={}
    aliases=runtime_aliases if runtime_aliases is not None else state.get('preferences_ui',{}).get('runtimeAliases',{})
    if not isinstance(aliases,dict) or any(key not in ASSETS for key in aliases):
        raise ValueError('Unknown runtime UI alias')
    for key in ASSETS:
        info=state['scripts'][key];rel=CHUNKS/info['file'];source=local(root,rel).read_bytes()
        if sha(source)!=info['sha256'] or outputs.get(rel.as_posix())!=sha(source):
            raise ValueError('Changed active UI asset')
        output=render(source,key);rendered[key]=output;digest=sha(output);name=digest[:13]+'.js';targets[key]=name
        if source==output:continue
        new=CHUNKS/name
        if local(root,new).exists():
            if local(root,new).read_bytes()!=output:raise ValueError('Conflicting UI asset')
        else:changes[new]=(None,output)
        links[rel.name.encode()]=name.encode();info.update(file=name,sha256=digest)
        outputs[new.as_posix()]=digest
    # Next records static paths at startup. Known served paths remain usable
    # without restarting the shared service. New content is also available
    # under its content hash after the next normal service startup.
    for key,name in aliases.items():
        if not isinstance(name,str) or not re.fullmatch('[a-z0-9_]{13}\\.js',name):
            raise ValueError('Invalid runtime UI alias')
        rel=CHUNKS/name;source=local(root,rel).read_bytes()
        if outputs.get(rel.as_posix())!=sha(source):raise ValueError('Changed runtime UI alias')
        after=rendered[key]
        if source!=after:changes[rel]=(source,after);outputs[rel.as_posix()]=sha(after)
    hits={old:0 for old in links}
    for filename,digest in list(outputs.items()):
        rel=Path(filename)
        if not rel.is_relative_to(PACKAGE/'standalone/.next/server'):continue
        source=local(root,rel).read_bytes()
        if sha(source)!=digest:raise ValueError('Changed server UI reference')
        after=source
        for old,new in links.items():hits[old]+=source.count(old);after=after.replace(old,new)
        if len(after)!=len(source):raise ValueError('Server RSC length changed')
        if after!=source:changes[rel]=(source,after);outputs[filename]=sha(after)
    if any(count==0 for count in hits.values()):raise ValueError('Missing server UI references')
    changes.update(caches(root,outputs,targets,changes))
    state['preferences_ui']={'version':1,'owners':['codex','dsh'],'runtimeAliases':aliases}
    after=(json.dumps(state,ensure_ascii=False,indent=2)+'\n').encode('utf8')
    if after!=before:changes[STATE]=(before,after)
    return changes


def install(root,changes):
    original=refresh_all.plan
    try:
        refresh_all.plan=plan
        refresh_all.apply(root,changes)
    finally:refresh_all.plan=original


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-root',type=Path,required=True)
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args();changes=plan(args.web_root)
    print('Preference UI files to update',len(changes))
    if changes and not args.dry_run:install(args.web_root,changes)
