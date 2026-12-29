"""Add Refresh All to the Hindsight 1.4.1 mental-models toolbar."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parent
PACKAGE = Path('node_modules/@vectorize-io/hindsight-control-plane')
NEXT = PACKAGE/'standalone/.next'
CHUNKS = NEXT/'static/chunks'
STATE = Path('build.json')
ASSET = '1bw_5o_4nx688.js'
BASES = {
    ASSET:'b11ce746a7f0b71c3e5df1fd1ba0af798c3e635286f15e70c5d905559389afcb',
    'd003f12729a14.js':'d003f12729a14bfb92e0e9f7f6087462187f7996ec9e2997ff72fab70f087c3d',
}
MANIFEST = NEXT/'server/app/[locale]/banks/[bankId]/page_client-reference-manifest.js'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def render(source):
    text = source.decode('utf8')
    helper = (ROOT/'refresh_all.js').read_text('utf8')
    if 'hsBulkRefresh' in text or 'hsBulkIds' in text:
        raise ValueError('Expected an unmodified mental-models component')

    def replace(old,new,count=1):
        nonlocal text
        if text.count(old) != count:
            raise ValueError('Unexpected mental-models view '+old[:50])
        text = text.replace(old,new)

    replace('[Z,J]=(0,s.useState)(!1),ee=i.filter(',
            '[Z,J]=(0,s.useState)(!1),[hsBulkIds,hsSetBulkIds]=(0,s.useState)(new Set),ee=i.filter(')
    replace('ed=async(t,s)=>{if(!n)return;', 'ed=async(t,s)=>{if(!n||hsBulkIds.has(t.id))return;')
    replace('refreshing:es.has(s.id),', 'refreshing:es.has(s.id)||hsBulkIds.has(s.id),')
    replace('refreshingIds:es,refreshAttempts:er,', 'refreshingIds:new Set([...es,...hsBulkIds]),refreshAttempts:er,')
    marker = '(0,t.jsxs)(x.K,{onClick:()=>D(!0),size:"sm",children:'
    button = ('(0,t.jsx)(HsRefreshAll,{React:s,jsx:t,api:c.f,bankId:n,blocked:es.size>0,'
              'onBusy:ids=>hsSetBulkIds(new Set(ids)),onModel:model=>{'
              'd(rows=>rows.map(row=>row.id===model.id?model:row));$?.id===model.id&&O(model)}},n),')
    replace(marker,button+marker)
    output = ('(()=>{\n'+helper+'\n'+text+'\n})();\n').encode('utf8')
    subprocess.run(['node','--check','-'],input=output,capture_output=True,check=True,timeout=20)
    return output


def local(root,rel):
    path = root/rel
    if not path.resolve().is_relative_to(root) or path.is_symlink():
        raise ValueError('Expected a local asset')
    return path


def plan(root):
    root = root.resolve()
    before = local(root,STATE).read_bytes()
    state = json.loads(before)
    if state.get('version') != '1.4.1' or json.loads(local(root,PACKAGE/'package.json').read_bytes())['version'] != '1.4.1':
        raise ValueError('Expected Hindsight Control Plane 1.4.1')
    script = state['scripts'].setdefault(ASSET,{'file':ASSET,'sha256':BASES[ASSET],'files':{'.js':1}})
    current = script['file']
    base = state.get('refresh_all',{}).get('base',current)
    if base not in BASES:
        raise ValueError('Unrecognized mental-models view')
    source = local(root,CHUNKS/base).read_bytes()
    active = local(root,CHUNKS/current).read_bytes()
    if digest(source) != BASES[base] or digest(active) != script['sha256']:
        raise ValueError('Client asset has changed')
    data = render(source)
    sha = digest(data)
    new = sha[:13]+'.js'
    rel = CHUNKS/new
    changes = {}
    if local(root,rel).exists():
        if (root/rel).read_bytes() != data:
            raise ValueError('Conflicting client asset')
    else:
        changes[rel] = (None,data)
    outputs = state.get('zh_ui',{}).get('outputs')
    if outputs is not None:
        if outputs.get((CHUNKS/current).as_posix()) != digest(active):
            raise ValueError('Unrecognized translation build')
        outputs[rel.as_posix()] = sha
    old = local(root,MANIFEST).read_bytes()
    if old.count(current.encode()) != 2:
        raise ValueError('Unexpected client references')
    if outputs is not None and outputs.get(MANIFEST.as_posix()) != digest(old):
        raise ValueError('Client manifest has changed')
    after = old.replace(current.encode(),new.encode())
    if after != old:
        changes[MANIFEST] = (old,after)
    if outputs is not None:
        outputs[MANIFEST.as_posix()] = digest(after)
    script.update(file=new,sha256=sha)
    state['refresh_all'] = {'base':base}
    report = (json.dumps(state,ensure_ascii=False,indent=2)+'\n').encode('utf8')
    if before != report:
        changes[STATE] = (before,report)
    return changes


def save(path,data):
    with NamedTemporaryFile(dir=path.parent,delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def apply(root,changes):
    done = []
    try:
        for rel,(before,after) in changes.items():
            path = local(root,rel)
            if (path.read_bytes() if path.exists() else None) != before:
                raise ValueError('Concurrent change to '+str(rel))
            save(path,after)
            done.append(rel)
        if plan(root):
            raise ValueError('Installation verification failed')
    except Exception:
        for rel in reversed(done):
            before,after = changes[rel]
            if before is not None and (root/rel).read_bytes() == after:
                save(root/rel,before)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run',action='store_true')
    args = parser.parse_args()
    edits = plan(ROOT)
    print('Refresh All files to update:',len(edits))
    if edits and not args.dry_run:
        apply(ROOT,edits)
