"""Install the site-wide desktop design in existing registered static assets."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parent))
from refresh_all import CHUNKS,STATE,local,save
import site_chinese

ROOT=Path(__file__).resolve().parent
SHELL='3h9dp9ds9c11w.js'
CSS_MARKER='/* Hindsight site design v1 */'
JS_START='// Hindsight site navigation v1'
JS_END='// End Hindsight site navigation v1'


def sha(data):return hashlib.sha256(data).hexdigest()


def replace_once(text,old,new):
    if text.count(old)!=1:raise ValueError('Unsupported site design integration anchor')
    return text.replace(old,new,1)


def render_shell(data):
    text=data.decode('utf8')
    # Bring already-localized pickers in line with folders.picker. The route
    # selects the new bank after the previous bank's view has been removed.
    early='R(e),J(!1);let t=l.get("view")'
    if early in text:
        text=replace_once(text,early,'J(!1);let t=l.get("view")')
    if JS_START in text:
        start=text.index(JS_START);end=text.index(JS_END,start)+len(JS_END)
        text=text[:start]+text[end:].lstrip('\n')
    if 'const hsSitePath=' not in text:
        anchor='function lh({kind:e="memory",knowledgeBankId:t}){const hsDesktop=hsUseDesktop(d);'
        text=replace_once(text,anchor,anchor+'const hsSitePath=(0,c.usePathname)();')
        anchor='className:"flex items-center gap-2 sm:gap-4 text-sm",children:[(0,o.jsxs)("button",{type:"button"'
        replacement='className:"flex items-center gap-2 sm:gap-4 text-sm",children:[(0,o.jsx)(HsWorkspaceNav,{React:d,path:hsSitePath,navigate:e=>n.push(e)}),(0,o.jsxs)("button",{type:"button"'
        text=replace_once(text,anchor,replacement)
        anchor='if((0,d.useEffect)(()=>{x.f.getVersion().then(e=>R(e.api_version)).catch(()=>R(null))},[])'
        text=replace_once(text,anchor,'if((0,d.useEffect)(()=>y(false),[]),(0,d.useEffect)(()=>{x.f.getVersion().then(e=>R(e.api_version)).catch(()=>R(null))},[])')
    helper=(ROOT/'site_shell.js').read_text('utf8')
    text=text.replace("h('span',{className:'hl-count'},'4 项配置')","h('span',{className:'hl-count'},scopes.length+' 项配置')")
    for old,new in site_chinese.SETTINGS_LABELS.items():text=text.replace(old,new)
    if not text.startswith('(()=>{\n'):raise ValueError('Unsupported shared shell wrapper')
    text='(()=>{\n'+JS_START+'\n'+helper+'\n'+JS_END+'\n'+text[len('(()=>{\n'):]
    after=text.encode('utf8')
    subprocess.run(['node','--check','-'],input=after,capture_output=True,check=True,timeout=20)
    return after


def render_css(data):
    text=data.decode('utf8').split(CSS_MARKER)[0].rstrip()
    return (text+'\n\n'+CSS_MARKER+'\n'+(ROOT/'site_theme.css').read_text('utf8').rstrip()+'\n').encode('utf8')


def plan(root):
    root=root.resolve();before=local(root,STATE).read_bytes();state=json.loads(before)
    if state.get('version')!='1.4.1':raise ValueError('Expected control plane 1.4.1')
    info=state['scripts'][SHELL];js_rel=CHUNKS/info['file'];css_rel=CHUNKS/state['css']
    changes={};outputs=state['zh_ui']['outputs']
    assets=[(js_rel,info['sha256'],render_shell),(css_rel,state['sha256'],render_css)]
    for bundle in site_chinese.RULES:
        entry=state['scripts'][bundle]
        assets.append((CHUNKS/entry['file'],entry['sha256'],lambda source,bundle=bundle:site_chinese.render(bundle,source)))
        alias=state.get('preferences_ui',{}).get('runtimeAliases',{}).get(bundle)
        if alias and alias!=entry['file']:
            if not isinstance(alias,str) or not re.fullmatch(r'[a-z0-9_]{13}\.js',alias):raise ValueError('Invalid runtime alias')
            alias_rel=CHUNKS/alias;expected=outputs.get(alias_rel.as_posix())
            if not expected:raise ValueError('Unregistered runtime alias')
            assets.append((alias_rel,expected,lambda source,bundle=bundle:site_chinese.render(bundle,source)))
    for rel,expected,render in assets:
        source=local(root,rel).read_bytes()
        if sha(source)!=expected:raise ValueError('Static asset changed concurrently')
        if rel!=css_rel and outputs.get(rel.as_posix())!=sha(source):raise ValueError('Client script inventory changed')
        after=render(source)
        if source!=after:changes[rel]=(source,after)
        if rel!=css_rel:
            for entry in state['scripts'].values():
                if entry['file']==rel.name:entry['sha256']=sha(after)
            outputs[rel.as_posix()]=sha(after)
            if source!=after:subprocess.run(['node','--check','-'],input=after,capture_output=True,check=True,timeout=20)
        else:
            state['sha256']=sha(after)
            original=local(root,CHUNKS/state['source_css']).read_bytes()
            if not after.startswith(original.rstrip()):raise ValueError('Original CSS prefix changed')
            state['theme_sha256']=sha(after[len(original):])
    state['site_design']={'version':1,'desktop':True,'shell':info['file'],'css':state['css'],'chinese_supplement':1}
    after=(json.dumps(state,ensure_ascii=False,indent=2)+'\n').encode('utf8')
    if after!=before:changes[STATE]=(before,after)
    return changes


def install(root,changes):
    root=root.resolve();allowed={STATE};state=json.loads(local(root,STATE).read_bytes())
    allowed.update((CHUNKS/state['css'],CHUNKS/state['scripts'][SHELL]['file']))
    allowed.update(CHUNKS/state['scripts'][bundle]['file'] for bundle in site_chinese.RULES)
    allowed.update(CHUNKS/name for bundle,name in state.get('preferences_ui',{}).get('runtimeAliases',{}).items() if bundle in site_chinese.RULES)
    if not set(changes)<=allowed:raise ValueError('Only site design static files may be installed')
    for rel,(before,_) in changes.items():
        if local(root,rel).read_bytes()!=before:raise ValueError('Concurrent change before site UI install')
    done=[]
    try:
        for rel,(_,after) in changes.items():
            save(local(root,rel),after);done.append(rel)
        if plan(root):raise ValueError('Site design install verification failed')
    except Exception:
        for rel in reversed(done):
            before,after=changes[rel]
            if local(root,rel).read_bytes()==after:save(local(root,rel),before)
        raise


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-root',type=Path,required=True)
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args();changes=plan(args.web_root)
    print('Site design static files to update',len(changes))
    if changes and not args.dry_run:install(args.web_root,changes)
