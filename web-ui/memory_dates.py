"""Apply a view-only time display patch to the pinned Hindsight 1.4.1 UI."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parent
PACKAGE = Path('node_modules/@vectorize-io/hindsight-control-plane')
NEXT = PACKAGE / 'standalone/.next'
CHUNKS = NEXT / 'static/chunks'
STATE = Path('build.json')
ASSET = '2dzfax1ha3rhl.js'
BASES = {
    ASSET: 'bee94e328cff699c721901773f49ded64b0241217f87d5f21eafb99ee71c6175',
    '6be622f893312.js': '6be622f89331208178b6204c212b59ea2502d5a0446cb4784cc2a274a63cd813',
}
MANIFESTS = tuple(NEXT / 'server/app/[locale]' / kind / '[bankId]/page_client-reference-manifest.js'
                  for kind in ('banks', 'knowledge-banks'))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def render(source):
    """Match the two supported variants, leaving editors and server fields intact."""
    text = source.decode('utf-8')
    helper = (ROOT / 'memory_dates.js').read_text('utf-8')
    if 'hsMemoryDates' in text or 'hsInput' in text:
        raise ValueError('Expected the original client asset')

    def replace(old, new, count=1):
        nonlocal text
        if text.count(old) != count:
            raise ValueError('Unexpected memory view structure: ' + old[:55])
        text = text.replace(old, new)

    table = re.search(r'let i=n\.occurred_start\?new Date\(n\.occurred_start\)[^;]{1,165}'
                      r',a=n\.mentioned_at\?new Date\(n\.mentioned_at\)[^;]{1,165};', text)
    if not table:
        raise ValueError('Memory table date cells not found')
    replace(table[0], 'let i=hsMemoryDates.occurred(t,n),a=hsMemoryDates.mentioned(t,n);')

    # Keep the translated section heading and icon on both detail layouts.
    start = 'S.occurred_start&&(0,t.jsxs)("div",'
    end = 'S.mentioned_at&&(0,t.jsxs)("div",'
    section = text[text.index(start):text.index(end, text.index(start))]
    span = section.index('(0,t.jsxs)("span",{children:[new Date(S.occurred_start)')
    if 'v("sectionOccurred")' not in section or not section.endswith(']})]})]}),'):
        raise ValueError('Unexpected memory detail layout')
    replace(section, section[:span].removeprefix('S.occurred_start&&') +
            'hsMemoryDates.occurred(t,S)]})]}),', 2)

    # Resolve dates only in the occurrence view. The upstream sorter keeps the
    # rows without dates in its own group and preserves all memory identifiers.
    replace('function Y({data:e,filteredRows:a,bankId:s,onMemoryClick:l})',
            'function Y({data:e,filteredRows:hsInput,bankId:s,onMemoryClick:l})')
    marker = '{sortedItems:C,itemsWithoutDates:T}=(0,n.useMemo)('
    replace(marker, 'a=(0,n.useMemo)(()=>hsMemoryDates.timeline(hsInput,N),[hsInput,N]),' + marker)
    replace('children:z(e[N]).time', 'children:e.hsDateLabel??z(e[N]).time')
    out = ('(()=>{\n' + helper + '\n' + text + '\n})();\n').encode('utf-8')
    subprocess.run(['node', '--check', '-'], input=out, check=True, capture_output=True, timeout=20)
    return out


def local(root, rel):
    path = root / rel
    if not path.resolve().is_relative_to(root) or path.is_symlink():
        raise ValueError(f'Expected a local asset: {rel}')
    return path


def plan(root):
    """Create the new chunk first, switch both routes, and write the state last."""
    root = root.resolve()
    state = json.loads(local(root, STATE).read_bytes())
    if state.get('version') != '1.4.1' or json.loads(local(root, PACKAGE/'package.json').read_bytes())['version'] != '1.4.1':
        raise ValueError('Expected Hindsight Control Plane 1.4.1')
    scripts = state['scripts']
    current = scripts.get(ASSET, {}).get('file', ASSET)
    original = state.get('memory_dates', {}).get('base', current)
    if original not in BASES or not re.fullmatch(r'[a-z0-9_-]{13}\.js', current):
        raise ValueError('Unsupported base asset')
    source = local(root, CHUNKS/original).read_bytes()
    active = local(root, CHUNKS/current).read_bytes()
    if digest(source) != BASES[original] or digest(active) != scripts.get(ASSET, {}).get('sha256', BASES[original]):
        raise ValueError('The installed memory view has changed')
    rendered = render(source)
    sha = digest(rendered)
    new = sha[:13] + '.js'
    target = CHUNKS / new
    changes = {}
    if local(root, target).exists():
        if (root/target).read_bytes() != rendered:
            raise ValueError('Conflicting asset name')
    else:
        changes[target] = (None, rendered)
    outputs = state.get('zh_ui', {}).get('outputs')
    if outputs is not None:
        if outputs.get((CHUNKS/current).as_posix()) != digest(active):
            raise ValueError('The translated asset is not registered')
        outputs[target.as_posix()] = sha
    for rel in MANIFESTS:
        data = local(root, rel).read_bytes()
        if data.count(current.encode()) != 2 or (new != current and new.encode() in data):
            raise ValueError(f'Unexpected asset references: {rel}')
        if outputs is not None and outputs.get(rel.as_posix()) != digest(data):
            raise ValueError(f'Manifest has changed: {rel}')
        updated = data.replace(current.encode(), new.encode())
        if data != updated:
            changes[rel] = (data, updated)
        if outputs is not None:
            outputs[rel.as_posix()] = digest(updated)
    scripts[ASSET] = {'file':new, 'sha256':sha, 'files':{'.js':len(MANIFESTS)}}
    state['memory_dates'] = {'base':original}
    before = (root/STATE).read_bytes()
    report = (json.dumps(state, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if before != report:
        changes[STATE] = (before, report)
    return changes


def save(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(root, changes):
    done = []
    try:
        for rel, (before, after) in changes.items():
            path = local(root, rel)
            if (path.read_bytes() if path.exists() else None) != before:
                raise ValueError(f'Concurrent change to {rel}')
            save(path, after)
            done.append(rel)
        if plan(root):
            raise ValueError('Verification after installation failed')
    except Exception:
        for rel in reversed(done):
            before, after = changes[rel]
            if before is not None and (root/rel).read_bytes() == after:
                save(root/rel, before)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    changes = plan(ROOT)
    print('Memory time display files to update:', len(changes))
    if changes and not args.dry_run:
        apply(ROOT, changes)
