"""Install model controls on the pinned, already customized Hindsight UI."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent/'dashboard'))
from refresh_all import CHUNKS, PACKAGE, STATE, local, save

ROOT = Path(__file__).resolve().parent
ASSET = '3h9dp9ds9c11w.js'
PRIVATE = PACKAGE / 'standalone/local-llm'
HOST = PACKAGE / 'standalone/node_modules/next/dist/server/lib/start-server.js'
MARKER = '// Hindsight model settings v1'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def render_client(data):
    text = data.decode('utf8')
    component = '(0,o.jsx)(HsLlmSettings,{React:d,jsx:o}),'
    prefix = '(()=>{\n'
    needs_navigation = 'const hsSitePath=' in text and 'function HsWorkspaceNav(' not in text
    if MARKER in text:
        start = text.find('/* Hindsight local script: ' + ASSET + ' */')
        marker = text.find(MARKER)
        if (not text.startswith(prefix) or start < marker or text.count(MARKER) != 1
                or not text.endswith('\n})();\n') or text.count(component) != 2):
            raise ValueError('Unsupported installed model controls')
        # Independent helpers share this closure with the compiled client.
        # Replace only the model helper and preserve the preceding declarations.
        prefix = text[:marker]
        text = text[start:-len('\n})();\n')].replace(component, '')
    if needs_navigation:
        candidate = ROOT / 'site_shell.js'
        if not candidate.exists():
            candidate = ROOT.parent / 'dashboard/site_shell.js'
        navigation = candidate.read_text('utf8')
        if 'function HsWorkspaceNav(' not in navigation:
            raise ValueError('Missing site navigation component')
        prefix += '// Hindsight site navigation v1\n' + navigation + '\n// End Hindsight site navigation v1\n'
    anchor = 'children:[(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"'
    anchor2 = 'children:[(0,o.jsx)("div",{className:"flex-1"}),(0,o.jsxs)("a",{href:"https://github.com/1900zyh/-Hindsight-Agent-"'
    if text.count(anchor) != 1 or text.count(anchor2) != 1:
        raise ValueError('Unsupported header toolbar')
    text = text.replace(anchor, 'children:[' + component + anchor[len('children:['):])
    text = text.replace(anchor2, 'children:[(0,o.jsx)("div",{className:"flex-1"}),' + component + anchor2[len('children:[(0,o.jsx)("div",{className:"flex-1"}),'):])
    helper = (ROOT / 'llm_settings.js').read_text('utf8')
    css = (ROOT / 'llm_settings.css').read_text('utf8')
    helper = 'const hsLlmCss = ' + json.dumps(css) + ';\n' + helper
    output = (prefix + MARKER + '\n' + helper + ';\n' + text + '\n})();\n').encode()
    subprocess.run(['node', '--check', '-'], input=output, capture_output=True, check=True)
    return output


def render_host(data):
    text = data.decode('utf8')
    if MARKER in text:
        return data
    anchor = "            if (req.url === '/api/local-preferences/codex'"
    if text.count(anchor) != 1:
        raise ValueError('Unsupported local API host')
    addition = """            // Hindsight model settings v1
            if (req.url === '/api/local-llm') {
                try {
                    if (await require('../../../../../local-llm/llm_api.cjs').handle(req,res)) return;
                } catch {
                    if (!res.destroyed && !res.writableEnded) {
                        res.writeHead(503, {'Content-Type':'application/json', 'Cache-Control':'no-store'});
                        res.end('{"ok":false,"error":"unavailable"}');
                    }
                    return;
                }
            }
"""
    return text.replace(anchor, addition + anchor).encode()


def cached_references(root, names, target):
    """Reconcile the live Next route cache as well as its packaged templates."""
    cache = root / PACKAGE / 'standalone/.next/server/route-cache'
    if not cache.exists():
        return {}
    if cache.is_symlink() or not cache.resolve().is_relative_to(root.resolve()):
        raise ValueError('Expected local route cache')
    changes = {}
    for directory, folders, files in os.walk(cache, followlinks=False):
        folders[:] = [name for name in folders if not (Path(directory)/name).is_symlink()]
        for name in files:
            path = Path(directory)/name
            if path.suffix not in ('.html', '.rsc', '.js', '.json'):
                continue
            rel = path.relative_to(root)
            before = local(root, rel).read_bytes()
            after = before
            for previous in names:
                after = after.replace(previous.encode(), target.encode())
            if before != after:
                if len(before) != len(after):
                    raise ValueError('Cached RSC length changed')
                changes[rel] = (before, after)
    return changes


def plan(root, app_root, python):
    root = root.resolve()
    before = local(root, STATE).read_bytes()
    state = json.loads(before)
    if state.get('version') != '1.4.1':
        raise ValueError('Expected Hindsight 1.4.1')
    outputs = state['zh_ui']['outputs']
    info = state['scripts'][ASSET]
    old = CHUNKS / info['file']
    source = local(root, old).read_bytes()
    if sha(source) != info['sha256'] or outputs.get(old.as_posix()) != sha(source):
        raise ValueError('Changed header asset')
    result = render_client(source)
    digest = sha(result)
    new = CHUNKS / (digest[:13] + '.js')
    changes = {}
    if not local(root, new).exists():
        changes[new] = (None, result)
    elif local(root, new).read_bytes() != result:
        raise ValueError('Asset collision')
    outputs[new.as_posix()] = digest
    hits = 0
    if old != new:
        for filename, expected in list(outputs.items()):
            rel = Path(filename)
            if not rel.is_relative_to(PACKAGE / 'standalone/.next/server'):
                continue
            content = local(root, rel).read_bytes()
            if sha(content) != expected:
                raise ValueError('Changed server reference')
            replacement = content.replace(old.name.encode(), new.name.encode())
            hits += content.count(old.name.encode())
            if replacement != content:
                changes[rel] = (content, replacement)
                outputs[filename] = sha(replacement)
        if not hits:
            raise ValueError('Header reference missing')
    info.update(file=new.name, sha256=digest)
    # Cached HTML/RSC can outlive a restart and still name an earlier bundle.
    # Recognize only header resources retained in the verified build inventory.
    header_names = set()
    for filename, expected in outputs.items():
        rel = Path(filename)
        if rel.parent != CHUNKS or rel.suffix != '.js':
            continue
        candidate = local(root, rel)
        if not candidate.exists():
            continue
        content = candidate.read_bytes()
        if ('/* Hindsight local script: ' + ASSET + ' */').encode() in content:
            if sha(content) != expected:
                raise ValueError('Changed prior header asset')
            header_names.add(rel.name)
    changes.update(cached_references(root, header_names, new.name))
    host = local(root, HOST).read_bytes()
    host_after = render_host(host)
    inventory_rel = PACKAGE / 'standalone/local-preferences/install.json'
    inventory_before = local(root, inventory_rel).read_bytes()
    inventory = json.loads(inventory_before)
    if sha(host) != inventory['host']:
        raise ValueError('Changed local API mount')
    if host != host_after:
        changes[HOST] = (host, host_after)
        inventory['host'] = sha(host_after)
        changes[inventory_rel] = (inventory_before, (json.dumps(inventory, indent=2, sort_keys=True)+'\n').encode())
    files = {'llm_api.cjs': (ROOT/'llm_api.cjs').read_bytes(),
        'private-config.json': (json.dumps(dict(python=str(python.resolve()), script=str((app_root/'manager/llm_settings.py').resolve())),indent=2)+'\n').encode()}
    for name, content in files.items():
        rel = PRIVATE / name
        previous = local(root, rel).read_bytes() if local(root, rel).exists() else None
        if previous != content:
            changes[rel] = (previous, content)
    if isinstance(state.get('site_design'),dict):state['site_design']['shell']=new.name
    state['llm_settings'] = {'version': 1}
    report = (json.dumps(state, ensure_ascii=False, indent=2)+'\n').encode()
    if report != before:
        changes[STATE] = (before, report)
    return changes


def install(root, app_root, python, changes):
    done = []
    try:
        for rel, (before, after) in changes.items():
            path = local(root, rel)
            if (path.read_bytes() if path.exists() else None) != before:
                raise ValueError('Concurrent file change')
            path.parent.mkdir(parents=True, exist_ok=True)
            save(path, after)
            done.append(rel)
        if plan(root, app_root, python):
            raise ValueError('Installation verification failed')
    except Exception:
        for rel in reversed(done):
            before, after = changes[rel]
            if (root/rel).read_bytes() == after:
                if before is None:
                    (root/rel).unlink()
                else:
                    save(root/rel, before)
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-root', type=Path, default=ROOT)
    parser.add_argument('--app-root', type=Path, default=ROOT.parent)
    parser.add_argument('--python', type=Path, default=Path(sys.executable))
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    edits = plan(args.web_root, args.app_root, args.python)
    print('Model settings files to update', len(edits))
    if edits and not args.dry_run:
        install(args.web_root, args.app_root, args.python, edits)
