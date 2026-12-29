"""Update both preference views for the primary LLM learning event."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from refresh_all import CHUNKS, PACKAGE, STATE, apply, local

ROOT = Path(__file__).resolve().parent
OLD = "const hsEventNames = {prompt:'提问', stop:'回合结束', sync:'同步', load:'插件加载'};"
NEW = OLD.replace("load:'插件加载'", "load:'插件加载', learn:'大模型识别'")
ASSETS = ('2104qeq0wn4el.js', '1bw_5o_4nx688.js')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def render(data):
    text = data.decode('utf8')
    if text.count(NEW) == 1 and OLD not in text:
        return data
    if text.count(OLD) != 1 or 'function hsValidSummary(raw)' not in text:
        raise ValueError('Unexpected preference event validator')
    result = text.replace(OLD, NEW).encode('utf8')
    subprocess.run(['node', '--check', '-'], input=result, check=True, capture_output=True, timeout=20)
    return result


def plan(root):
    root = root.resolve()
    before = local(root, STATE).read_bytes()
    state = json.loads(before)
    if state.get('version') != '1.4.1':
        raise ValueError('Expected control plane 1.4.1')
    outputs = state['zh_ui']['outputs']
    changes, replacements = {}, {}
    for key in ASSETS:
        info = state['scripts'][key]
        current = CHUNKS / info['file']
        data = local(root, current).read_bytes()
        if digest(data) != info['sha256'] or outputs.get(current.as_posix()) != digest(data):
            raise ValueError('Client asset changed')
        updated = render(data)
        if updated == data:
            continue
        sha = digest(updated)
        destination = CHUNKS / (sha[:13] + '.js')
        if local(root, destination).exists():
            if (root / destination).read_bytes() != updated:
                raise ValueError('Conflicting client asset')
        else:
            changes[destination] = (None, updated)
        replacements[current.name.encode()] = destination.name.encode()
        outputs[destination.as_posix()] = sha
        info.update(file=destination.name, sha256=sha)
    if not replacements:
        return {}
    counts = {old: 0 for old in replacements}
    for filename, checksum in list(outputs.items()):
        rel = Path(filename)
        if not rel.is_relative_to(PACKAGE / 'standalone/.next/server'):
            continue
        data = local(root, rel).read_bytes()
        if digest(data) != checksum:
            raise ValueError('Server reference changed')
        updated = data
        for old, new in replacements.items():
            counts[old] += data.count(old)
            updated = updated.replace(old, new)
        if len(updated) != len(data):
            raise ValueError('RSC reference length changed')
        if updated != data:
            changes[rel] = (data, updated)
            outputs[filename] = digest(updated)
    if any(n == 0 for n in counts.values()):
        raise ValueError('Missing active client reference')
    state['preference_events'] = {'version': 1, 'events': ['prompt', 'stop', 'sync', 'load', 'learn']}
    changes[STATE] = (before, (json.dumps(state, ensure_ascii=False, indent=2) + '\n').encode('utf8'))
    return changes


def install(root, changes):
    # Reuse atomic publication and rollback, with this patch's verification.
    import refresh_all
    original = refresh_all.plan
    try:
        refresh_all.plan = plan
        apply(root, changes)
    finally:
        refresh_all.plan = original


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    edits = plan(ROOT)
    print('Preference event files to update', len(edits))
    if edits and not args.dry_run:
        install(ROOT, edits)
