"""Offline smoke test using local client bundles and both server header modules."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch as mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patch


def populate(source, root):
    scripts, outputs = {}, {}
    (root / patch.CHUNKS).mkdir(parents=True)
    (root / patch.APP).mkdir(parents=True)
    (root / patch.PACKAGE / 'package.json').write_bytes(b'{"version":"1.4.1"}')
    for name, (checksum, _, counts) in patch.BUNDLES.items():
        asset = patch.CHUNKS / (checksum[:13] + '.js')
        data = (source / asset).read_bytes()
        if patch.digest(data) != checksum:
            raise ValueError(f'原始脚本校验失败 {name}')
        (root / asset).write_bytes(data)
        scripts[name] = dict(file=asset.name, sha256=checksum, files=counts)
        outputs[asset.as_posix()] = checksum
    for asset in patch.HEADER_CHUNKS:
        # The installed copy may already point at the main project.
        data = (source / asset).read_bytes().replace(patch.REPOSITORY, patch.UPSTREAM)
        (root / asset).parent.mkdir(parents=True, exist_ok=True)
        (root / asset).write_bytes(data)
        outputs[asset.as_posix()] = patch.digest(data)
    # Minimal stand-in for the Next.js manifests, pages and RSC records.
    for ext, n in scripts[patch.PICKER]['files'].items():
        for i in range(n):
            rel = patch.APP / (str(i) + ext)
            # The dashboard and details use different reference manifests,
            # both of which also contain the picker script.
            data = ' '.join(s['file'] for name, s in scripts.items()
                            if 0 <= i - int(name == patch.DETAIL) < s['files'].get(ext, 0)).encode('ascii')
            if ext == '.html' and i < scripts[patch.DASHBOARD]['files'][ext]:
                rel = patch.APP / str(i) / 'dashboard.html'
                (root / rel).parent.mkdir()
                data += b'<a href="%s" target="_blank" rel="noopener noreferrer">GitHub</a>' % patch.UPSTREAM
            (root / rel).write_bytes(data)
            outputs[rel.as_posix()] = patch.digest(data)
    state = dict(version='1.4.1', scripts=scripts, zh_ui=dict(locale='zh-CN', outputs=outputs))
    (root / patch.BUILD).write_bytes(json.dumps(state).encode('utf-8'))


def expect_error(error, action, root):
    try:
        patch.run(action, root)
    except error:
        return
    raise AssertionError(f'Expected {error} for {action}')


def legacy_copy(root, version):
    # Older archives are opaque to v3. Upgrading and rolling back leave them intact.
    edits, _ = patch.plan(root, None, legacy=version)
    for rel, (_, target) in edits.items():
        (root / rel).write_bytes(target)
    for v in range(1, version + 1):
        (root / f'.hindsight-dsh-dashboard-v{v}.zip').write_bytes(b'old archive')


def check_mounts(assets):
    """Exercise the actual mount expressions in their separate module scopes."""
    dashboard, picker, detail = (assets[key] for key in (patch.DASHBOARD, patch.PICKER, patch.DETAIL))
    panel = patch._helper('panel.js')
    assert dashboard.count(panel) == 1 and patch._helper('status.js') not in dashboard
    assert detail.count(patch._helper('detail.js')) == 1 and 'hsRoute=(0,a.useParams)()?.bankId' in detail
    assert patch._DETAIL_HELPERS in detail
    assert dashboard.count(patch._V3_CARD) == picker.count(patch._PICKER_PUSH) == 1
    assert picker.count('href:"https://github.com/1900zyh/-Hindsight-Agent-"') == 3
    assert detail.count(patch._V3_HOME) == detail.count(patch._BACK) == 1
    start = detail.index('hsManage=hsWide&&')
    guards = detail[start:detail.index(',N=m.get("view")', start)]
    groups = dashboard[dashboard.index('const hsProfiles ='):dashboard.index(patch._helper('client.js'))]
    # Browser-specific components are checked with the surrounding bundle by
    # node --check. Mock just their JSX boundary here, not the route filters.
    helpers = [groups, patch._helper('status.js'), patch._DETAIL_HELPERS,
               'function overview(visiblePersonal,desktop,B,s,hsOverview){return ' + patch._V3_CARD + '}',
               'function pick(e,r,n,f){return ' + patch._PICKER_PUSH + '}',
               'function detail(g,hsRoute,hsWide,y,t,tC,HsPreferences,e$){const ' + guards + ';'
               'return [' + patch._BACK + patch._V3_HOME + ']}',
               Path(__file__).with_name('smoke.js').read_text(encoding='utf-8')]
    subprocess.run(['node', '-'], input=('\n'.join(helpers)).encode('utf-8'), check=True)


def exercise(root):
    def snapshot():
        return {p: p.read_bytes() for p in root.rglob('*') if p.is_file() and p.name != patch.BACKUP.name}

    before = snapshot()
    v3 = json.loads(before[root / patch.BUILD])['scripts'][patch.PICKER]['sha256'] == patch.V3_PICKER
    assert ('88 个文件' if v3 else '90 个文件') in patch.run('check', root)
    assert snapshot() == before and not (root / patch.BACKUP).exists()
    old = json.loads(before[root / patch.BUILD])
    for info in old['scripts'].values():
        source = root / patch.CHUNKS / info['file']
        source.write_bytes(b'altered')
        expect_error(ValueError, 'apply', root)
        source.write_bytes(before[source])
    manifest = root / patch.APP / '1.js'
    manifest.write_bytes(b'unrelated change')
    expect_error(ValueError, 'apply', root)
    manifest.write_bytes(before[manifest])
    assert snapshot() == before and not (root / patch.BACKUP).exists()

    write = patch.write_file

    def fail_once(path, data, *args):
        if path == root / patch.HEADER_CHUNKS[1]:
            raise OSError('simulated write failure')
        write(path, data, *args)

    with mock.object(patch, 'write_file', fail_once):
        expect_error(OSError, 'apply', root)
    assert snapshot() == before
    print(patch.run('apply', root))
    after = snapshot()
    print(patch.run('apply', root))
    assert snapshot() == after
    state = json.loads((root / patch.BUILD).read_bytes())
    for filename, checksum in state['zh_ui']['outputs'].items():
        assert patch.digest((root / filename).read_bytes()) == checksum
    for rel in patch.HEADER_CHUNKS:
        assert after[root / rel] == before[root / rel].replace(patch.UPSTREAM, patch.REPOSITORY)
        assert after[root / rel].count(patch.REPOSITORY) == 3
        subprocess.run(['node', '--check', '-'], input=after[root / rel], check=True)
    pages = list((root / patch.APP).glob('*/dashboard.html'))
    assert len(pages) == 10 and all(after[p].count(patch.REPOSITORY) == 1 for p in pages)
    assets = {}
    for name, info in state['scripts'].items():
        assert info['sha256'] == patch.V3_HASHES[name]
        path = root / patch.CHUNKS / info['file']
        subprocess.run(['node', '--check', '-'], input=path.read_bytes(), check=True)
        assets[name] = path.read_text(encoding='utf-8')
        old_name = old['scripts'][name]['file'].encode()
        refs = [p for p in before if p.is_relative_to(root / patch.APP) and old_name in before[p]]
        assert refs and all(len(before[p]) == len(after[p].replace(patch.REPOSITORY, patch.UPSTREAM))
                            and info['file'].encode() in after[p] for p in refs)
        if old_name != info['file'].encode():
            assert all(old_name not in after[p] for p in refs)
        path.write_bytes(b'altered')
        expect_error(ValueError, 'restore', root)
        path.write_bytes(after[path])
    check_mounts(assets)
    with mock.object(patch, 'write_file', fail_once):
        expect_error(OSError, 'restore', root)
    assert snapshot() == after
    # Resume after interruption without losing the original archive.
    (root / patch.BUILD).write_bytes(before[root / patch.BUILD])
    assert '1 个文件' in patch.run('check', root)
    patch.run('apply', root)
    assert snapshot() == after
    print(patch.run('restore', root))
    print(patch.run('restore', root))
    assert snapshot() == before


def exercise_conflicts(root):
    """Refuse mixed baselines, protect existing files, and detect lost backups."""
    manifest = root / patch.BUILD
    original = manifest.read_bytes()
    mixed = json.loads(original)
    # Keep the original dashboard, but present the v1 picker as current.
    source, checksum, _ = patch.BUNDLES[patch.PICKER]
    path = patch.CHUNKS / (checksum[:13] + '.js')
    (root / path).write_bytes(patch.render(patch.PICKER, (root / patch.CHUNKS / (source[:13] + '.js')).read_bytes()))
    mixed['scripts'][patch.PICKER].update(file=path.name, sha256=checksum)
    mixed['zh_ui']['outputs'][path.as_posix()] = checksum
    manifest.write_bytes(json.dumps(mixed).encode())
    expect_error(ValueError, 'apply', root)
    manifest.write_bytes(original)
    edits, _ = patch.plan(root, None)
    assets = [p for p in edits if p.parent == patch.CHUNKS]
    assert len(assets) == 3
    (root / assets[0]).write_bytes(b'other application')
    expect_error(ValueError, 'apply', root)
    assert (root / assets[0]).read_bytes() == b'other application'
    assert not (root / patch.BACKUP).exists()
    for rel in assets:
        (root / rel).write_bytes(edits[rel][1])
    # Existing identical scripts survive restore. Only references need updating.
    assert '87 个文件' in patch.run('check', root)
    patch.run('apply', root)
    backup = root / patch.BACKUP
    assert len(patch.original_backup(backup)) == 90
    saved = backup.read_bytes()
    backup.unlink()
    expect_error(ValueError, 'restore', root)
    backup.write_bytes(saved)
    patch.run('restore', root)
    assert manifest.read_bytes() == original
    assert all((root / rel).read_bytes() == edits[rel][1] for rel in assets)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--web-root', type=Path, required=True)
    args = parser.parse_args()
    for upgrade in (0, 1, 2, 3):
        with tempfile.TemporaryDirectory(prefix='dsh-ui-') as folder:
            root = Path(folder).resolve()
            populate(args.web_root, root)
            if upgrade:
                legacy_copy(root, upgrade)
            exercise(root)
    with tempfile.TemporaryDirectory(prefix='dsh-ui-conflicts-') as folder:
        root = Path(folder).resolve()
        populate(args.web_root, root)
        exercise_conflicts(root)
    print('离线检查通过')
