"""Upgrade the supported Codex preferences source tree without importing it."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


SOURCE = Path(__file__).resolve().parent
BACKUP = '.codex-preferences-v3-backup'
LOCK = '.codex-preferences-v3.lock'
# Only these source files are consulted. No globbing in the user installation.
UNCHANGED = {
    'adaptive.py': 'c17578a5550b8d44eef6453bba01d4dd0e222f1b2a0b16a978aa3a360e79c016',
    'bank.py': 'c101288242d2ed3511e571f97e8982382a47bcef32bf381f81b72b75e28e234d',
    'project.py': 'bc2dcb70cc552c2215e172a572f6d3f67f22e502b09082ef309bcf5fc8015b1a',
    'semantic.py': '2aa9a964bb11e6ec93ecb90eaf5d30e14b04ce3e65fc4616816964ef61889468',
    'syncer.py': '525b3468563dfd07496dd66c65a936c3879cd1213cc3e5bb046f23182d3cdd2e',
}
# Required old bytes (None for additions), shipped bytes. Install dependencies first.
CHANGES = {
    'activity.py': (
        None,
        '73fac086f626486c5e49fae765224d16e4906510e40e5a65204973cf89526f48'),
    'matching.py': (
        None,
        '4893c9ad1b70f6ac9d3277ed56814cf3aedda4262be0ea2249c436fae541683d'),
    'detect.py': (
        '805956005dad9c16557ba94635f32b04652d9ccad6f93712f5545205e7d2fd78',
        'a1a6c52a1b7ccde0ff09eda49c2279eb441f89b17cb8e97815e34ae7ffe20357'),
    'prefs.py': (
        '059366b908c262a24f8eced79ca89d2244ba362942dff18056f3e4529a340a07',
        '3e4e9622b1b4f129a97f0bafbf4e6529a8e209bbf50f669856bed0c3d3eaabd4'),
    'hook.py': (
        'ad11926cc1bb91a4587797180cf27a13ac8b3189fba7e9e1bbbc4877a4e5b109',
        'ff13ac6f70f0972d22195785b291390a97c26baf176d2b98df15b993a254dcb4'),
    'manager.py': (
        '08ee7fdd31750e8cc12da9460a24db4ccc9dc3bf53b254c10028fa87552bf951',
        '03a71b92f197c492353e31aff51308c111c74809f09a573295e44cecb19b498f'),
    'test_activity.py': (
        None,
        '2503d1d19c1a509f24d254cd856230f5acda88d8a4342ad06a3956c3c1114211'),
    'test_detect.py': (
        'f8c3c08f8aa533a132694852d8cac736627aa8990b122be1c5f799bcb244aeb8',
        '79dde29924cc53ebbb970557802adc5c59fdf613a92ffd41da98e801cfc629bb'),
    'test_hook.py': (
        '0588d19c5e121a2ea97b246f2e88245f8a5573ad1ece0635601f5b45ac427d56',
        'e2e8ec7e2230fd76fb518688246aa5763abac11700b9f7caef8b8b123be72d70'),
    'test_learning_flow.py': (
        'a86813461ae2c5dfb3a63f0547b7c5738d4e46923a0113fe2f780998959b0278',
        'fd73eb7ab07709a90eb46a2b8e29a2b7992fb44d04e7c02fd848ab7c02c5db82'),
    'test_manager.py': (
        'a11cbcb3b522f1bb583fa9a6408456b04fd0c9df351203617a2c18da62516125',
        'f5015b89cd1deb559bf9ec22d0c90edea1c317ee9ad6920d7686436aa17e7f0a'),
    'test_manual.py': (
        'd43bcf44222523f60acba419266ea3093678d267d4b64afcaa40331ee65f9b4a',
        '49d4121d66be435bd2ba8a43a2b1ce6240bcafb9f5119bb751592857952fa4eb'),
    'test_matching.py': (
        None,
        'f2a311c100608f60d2c377f6fb261dd5115c51c959675ed242f00618e5e3b37d'),
    'test_prefs.py': (
        '0021f601f6bc73a25ff8807e4e3fec056f938c890e710fc6f8613ce3cb9913c1',
        '219e23356e398451bcedda9e6757aa50595bfbc038883058ba3815c414a53063'),
}


class UpgradeError(RuntimeError):
    pass


def _digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _info(path, *, directory=False):
    if path.resolve() != path.absolute():
        raise UpgradeError('升级路径存在重定向。')
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if ((getattr(info, 'st_file_attributes', 0) & 0x400)
            or (not stat.S_ISDIR(info.st_mode) if directory else
                not stat.S_ISREG(info.st_mode) or info.st_nlink != 1)):
        raise UpgradeError('发现特殊文件或共享链接，已停止操作。')
    return info


def _read(path):
    info = _info(path)
    if info is None:
        return None
    if info.st_size > 1_000_000:
        raise UpgradeError('源码或备份文件大小异常。')
    return path.read_bytes()


def _payload(name):
    if name.startswith('test_'):
        return SOURCE / 'checks' / name.removeprefix('test_')
    return SOURCE / 'updates' / name


def _verify_base(data):
    for name, (baseline, _) in CHANGES.items():
        if name.startswith('test_') and data[name] is None:
            # Some installations omit the test suite. Restore their original layout.
            continue
        if _digest(data[name]) != baseline:
            raise UpgradeError(f'基线或备份不匹配，已保留 {name}。')


def _load_backup(folder):
    if _info(folder, directory=True) is None:
        return None
    original = {name: _read(folder / (name + '.bak')) for name in CHANGES}
    _verify_base(original)
    expected = {name: _digest(data) for name, data in original.items()}
    manifest = _read(folder / 'manifest.json')
    if not manifest or json.loads(manifest) != expected:
        raise UpgradeError('原始备份不完整，请检查备份目录。')
    return original


def _save_backup(folder, original):
    _verify_base(original)
    with tempfile.TemporaryDirectory(dir=folder.parent) as work:
        staged = Path(work) / BACKUP
        staged.mkdir(mode=0o700)
        for name, data in original.items():
            if data is not None:
                (staged / (name + '.bak')).write_bytes(data)
        manifest = {name: _digest(data) for name, data in original.items()}
        (staged / 'manifest.json').write_bytes(json.dumps(manifest, sort_keys=True).encode('ascii'))
        if _load_backup(staged) != original or _info(folder, directory=True) is not None:
            raise UpgradeError('无法核验原始备份，未更新源码。')
        staged.rename(folder)
    if _load_backup(folder) != original:
        raise UpgradeError('备份校验失败，未更新源码。')


def _verify_unchanged(root):
    for name, checksum in UNCHANGED.items():
        if _digest(_read(root / name)) != checksum:
            raise UpgradeError(f'不支持当前 Codex 版本或已修改 {name}。')


def _inspect(root):
    _verify_unchanged(root)
    current, latest = {}, {}
    for name, (_, expected) in CHANGES.items():
        data = _read(_payload(name))
        if _digest(data) != expected:
            raise UpgradeError(f'升级组件缺失或校验失败，请核对 {name}。')
        compile(data, name, 'exec')
        latest[name] = data
        current[name] = _read(root / name)
    backup = _load_backup(root / BACKUP)
    if backup is not None:
        for name, data in current.items():
            if data not in (backup[name], latest[name]):
                raise UpgradeError(f'发现本地改动，已保留 {name}。')
    elif current != latest:
        _verify_base(current)
    return current, latest, backup


@contextmanager
def _lock(root):
    path = root / LOCK
    try:
        handle = path.open('xb')
    except FileExistsError:
        raise UpgradeError('已有升级锁，请先确认其他操作是否结束。') from None
    owner = os.fstat(handle.fileno())
    try:
        yield
    finally:
        handle.close()
        try:
            if os.path.samestat(owner, path.lstat()):
                path.unlink()
        except FileNotFoundError:
            pass


def _replace(path, before, after):
    if _read(path) != before:
        raise UpgradeError(f'升级期间 {path.name} 已更改，保留该文件。')
    if after is None:
        path.unlink()
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        staged = Path(stream.name)
    try:
        staged.write_bytes(after)
        if before is not None:
            staged.chmod(stat.S_IMODE(path.stat().st_mode))
        if _read(staged) != after or _read(path) != before:
            raise UpgradeError(f'写入前校验失败，已保留 {path.name}。')
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def run(action, root):
    if action not in ('check', 'apply', 'restore'):
        raise UpgradeError('未知操作。')
    root = Path(root).expanduser().absolute()
    if _info(root, directory=True) is None or root.is_relative_to(SOURCE):
        raise UpgradeError('请指定已安装的 Codex 个人偏好源码目录。')
    if action == 'check':
        if _info(root / LOCK) is not None:
            raise UpgradeError('已有升级锁。')
        current, latest, backup = _inspect(root)
        count = sum(current[name] != latest[name] for name in CHANGES)
        status = '已升级' if not count else '部分更新' if backup and backup != current else '基线匹配'
        return f'{status}，待更新 {count} 个文件。' + ('原始备份已核验。' if backup else '未找到原始备份。')
    with _lock(root):
        current, latest, backup = _inspect(root)
        if action == 'restore' and backup is None:
            if current == latest:
                raise UpgradeError('缺少原始备份，无法恢复。')
            return '已是原始基线，无需恢复。'
        if action == 'apply' and current != latest and backup is None:
            _save_backup(root / BACKUP, current)
        target = latest if action == 'apply' else backup
        order = list(CHANGES) if action == 'apply' else list(reversed(CHANGES))
        done = []
        try:
            for name in order:
                if current[name] != target[name]:
                    _replace(root / name, current[name], target[name])
                    done.append(name)
            _verify_unchanged(root)
            if any(_read(root / name) != target[name] for name in CHANGES):
                raise UpgradeError('写入后校验失败。')
        except (Exception, KeyboardInterrupt):
            failures = []
            for name in reversed(done):
                try:
                    _replace(root / name, target[name], current[name])
                except (OSError, UpgradeError):
                    failures.append(name)
            if failures:
                raise UpgradeError('回退未完成，已保留备份，请检查 ' + '、'.join(failures)) from None
            raise
    verb = '升级' if action == 'apply' else '恢复'
    return f'Codex 源码{verb}完成，已更改 {len(done)} 个文件。数据库、模型和钩子注册保持原样。'


def main():
    parser = argparse.ArgumentParser(description='校验、升级或恢复受支持的 Codex 个人偏好源码。')
    parser.add_argument('action', choices=('check', 'apply', 'restore'))
    parser.add_argument('--root', required=True, type=Path, help='已安装的个人偏好源码目录，内含 hook.py')
    args = parser.parse_args()
    try:
        print(run(args.action, args.root))
    except UpgradeError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, RuntimeError, SyntaxError, RecursionError) as exc:
        sys.exit('请核对目录、备份与文件权限。操作未完成，错误类型为 ' + type(exc).__name__)


if __name__ == '__main__':
    main()
