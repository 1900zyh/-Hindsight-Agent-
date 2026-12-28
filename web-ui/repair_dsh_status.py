"""Repair DSH Desktop's wrapped YAML paths in an existing v3 preferences backend."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile


STANDALONE = Path('node_modules/@vectorize-io/hindsight-control-plane/standalone')
LOCK = '.hindsight-local-preferences-v3.lock'
SERVER = 'node_modules/next/dist/server/lib/start-server.js'
HOST_SHA = 'bb35095d00e4d10d7eecaf01cfa09f6934c0e7b46b8cbb7d051b5cfe00e2cbb9'
API_SHA = 'c377fcd81d319ec693999af9b8a5a16a96c6dca954706e42723a25623ccad094'
# SHA-256 of the complete source files before and after the reversible edits.
VERSIONS = {
    'registration.py': ('378b71223ab1418f0253ec8c1b2bfcf0bf08c2dc42f6e412a28c179bba99111e',
                        'a9cc8986cf061e764c71d1eb800f5706237010e17b502c575c8f5963aec2dcc2'),
    'worker.py': ('42775a4e1c8fd5bd5d517e78b5732abfacd60294e0c3d90ad8bb650326ed11d1',
                  'a90ec7d408e7e3e5e9d7033dcbb97362cd9f0a8734d067aedc93912ac64d852f'),
}

_FIELDS = b'''            if (set(fields) != {"insert"} or set(entry) != {"id", "name"}
                    or not isinstance(name, ScalarNode) or name.tag != "tag:yaml.org,2002:str"
'''
EDITS = {
    'registration.py': (
        _FIELDS + b'''                    or name.start_mark.line != name.end_mark.line or not Path(name.value).is_absolute()):''',
        b'''            # Desktop can wrap a long quoted path across physical lines. PyYAML
            # resolves continuations in value and keeps the full span for edits.
''' + _FIELDS + br'''                    or (name.start_mark.line != name.end_mark.line and name.style not in ('"', "'"))
                    or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", name.value)
                    or not Path(name.value).is_absolute()):''',
    ),
    'worker.py': (
        b'    plugin = registration.get_entry(profile)\n',
        b'''    try:
        plugin = registration.get_entry(profile)
    except registration.RegistrationError:
        # An unreadable or ambiguous profile is not a worker crash. Never
        # include the user's YAML or guess a release from the install folder.
        raise OperationError('unavailable') from None
''',
    ),
}


class RepairError(RuntimeError):
    pass


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    info = path.lstat()
    if (path.resolve(strict=True) != path or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1 or info.st_size > 1024 * 1024):
        raise RepairError('文件被重定向、存在硬链接或大小异常。')
    return path.read_bytes()


def convert(name, data, target):
    versions = VERSIONS[name]
    digest = sha(data)
    if digest == versions[target]:
        return data
    old, new = EDITS[name][1 - target], EDITS[name][target]
    if digest != versions[1 - target] or data.count(old) != 1:
        raise RepairError(f'{name} 版本不匹配或有本地修改。')
    updated = data.replace(old, new)
    if sha(updated) != versions[target]:
        raise RepairError(f'{name} 更新结果校验失败。')
    compile(updated, name, 'exec')
    return updated


def inventory(files):
    record = {'owner': 'hindsight-local-preferences-v3', 'host': HOST_SHA, 'files': files}
    return (json.dumps(record, sort_keys=True, indent=2) + '\n').encode()


def plan(root, source, target):
    folder = root if source else root / 'local-preferences'
    paths = [folder / 'registration.py', (folder / 'dashboard' if source else folder) / 'worker.py']
    changes = {}
    for path in paths:
        before = read(path)
        changes[path] = before, convert(path.name, before, target)
    if not source:
        if sha(read(root / SERVER)) != HOST_SHA or sha(read(folder / 'local-api.cjs')) != API_SHA:
            raise RepairError('控制台与 v3 本机接口版本不匹配。')
        # Keep the existing connection settings opaque. Only compare their fingerprint.
        files = {'local-api.cjs': API_SHA, 'private-config.json': sha(read(folder / 'private-config.json'))}
        files.update({p.name: sha(old) for p, (old, _) in changes.items()})
        manifest = folder / 'install.json'
        current = read(manifest)
        if current != inventory(files):
            raise RepairError('安装清单与本机接口文件不一致。')
        files.update({p.name: sha(new) for p, (_, new) in changes.items()})
        changes[manifest] = current, inventory(files)
    return {path: pair for path, pair in changes.items() if pair[0] != pair[1]}


@contextmanager
def lock(root):
    # The v3 connector acquires this same lock for installs and removals.
    path = root / LOCK
    try:
        stream = path.open('xb')
    except FileExistsError:
        raise RepairError('另一个安装或更新操作正在进行。') from None
    with stream:
        owner = os.fstat(stream.fileno())
    try:
        yield
    finally:
        if path.exists() and os.path.samestat(owner, path.lstat()):
            path.unlink()


def replace(path, before, after):
    mode = stat.S_IMODE(path.stat().st_mode)
    fd, name = tempfile.mkstemp(dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(after)
            stream.flush()
            os.fsync(stream.fileno())
        temp.chmod(mode)
        if read(path) != before:
            raise RepairError('文件在操作期间发生变化。')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def run(action, *, web_root=None, source_root=None):
    if (web_root is None) == (source_root is None) or action not in ('check', 'apply', 'restore'):
        raise RepairError('请指定操作以及一个目标目录。')
    source = source_root is not None
    root = (source_root if source else web_root / STANDALONE).expanduser().absolute()
    if str(root).startswith(('//', '\\\\')) or root.resolve(strict=True) != root or not root.is_dir():
        raise RepairError('请指定本机未重定向的安装目录。')
    target = int(action != 'restore')
    changes = plan(root, source, target)
    if action == 'check' or not changes:
        return len(changes)
    with lock(root):
        if plan(root, source, target) != changes:
            raise RepairError('文件在操作期间发生变化。')
        done = []
        try:
            for path, (old, new) in changes.items():
                replace(path, old, new)
                done.append(path)
            if plan(root, source, target):
                raise RepairError('写入后校验失败。')
        except (Exception, KeyboardInterrupt):
            for path in reversed(done):
                old, new = changes[path]
                if read(path) == new:
                    replace(path, new, old)
            raise
    return len(changes)


def main():
    parser = argparse.ArgumentParser(description='修复 DSH 个人偏好 v3 对折行插件路径的读取。')
    parser.add_argument('action', choices=('check', 'apply', 'restore'))
    roots = parser.add_mutually_exclusive_group(required=True)
    roots.add_argument('--web-root', type=Path, help='已接入本机偏好的 web-ui 目录')
    roots.add_argument('--source-root', type=Path, help='已有的 DSH 个人偏好扩展源码根目录')
    args = parser.parse_args()
    try:
        count = run(**vars(args))
    except RepairError as exc:
        parser.exit(1, f'{exc}\n')
    except FileNotFoundError:
        parser.exit(1, '未找到所需的 v3 文件。请核对目录，此工具仅用于更新已有的个人偏好扩展。\n')
    except (OSError, RuntimeError, ValueError, SyntaxError):
        parser.exit(1, '无法校验或更新文件，请检查 v3 安装目录和文件权限。\n')
    if args.action == 'check':
        print(f'可修复，待更新 {count} 个文件。' if count else '已包含修复，无需更新。')
    else:
        print(f'{args.action} 完成，已更新 {count} 个文件。')


if __name__ == '__main__':
    main()
