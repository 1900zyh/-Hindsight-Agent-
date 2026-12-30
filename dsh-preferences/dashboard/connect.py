"""在本机 Hindsight 控制台安装个人偏好接口。仅支持已核验的独立 Next.js 启动脚本。

在仓库根目录运行，按实际位置替换路径。使用前请确认控制台只监听本机回环地址。

    python dashboard/connect.py check --web-root WEB --dsh-profile PROFILE --dsh-python PYTHON
    python dashboard/connect.py apply --web-root WEB --dsh-profile PROFILE --dsh-python PYTHON
    python dashboard/connect.py restore --web-root WEB

可同时加 --codex-dir PERSONAL_PREFS --codex-python PYTHON，也可仅提供这组参数。
每次 apply 以本次指定的完整后端列表为准。修改前先停控制台，完成后按原方式启动。
该工具不会启动服务、调用解释器、读取偏好数据库或修改 Codex 和 DSH 配置。
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


HERE = Path(__file__).resolve().parent
STANDALONE = Path('node_modules/@vectorize-io/hindsight-control-plane/standalone')
SERVER = Path('node_modules/next/dist/server/lib/start-server.js')
PRIVATE = 'local-preferences'
BACKUP = '.hindsight-local-preferences-v3.bak'
LOCK = '.hindsight-local-preferences-v3.lock'
OWNER = 'hindsight-local-preferences-v3'
SOURCES = {'worker.py': HERE / 'worker.py', 'local-api.cjs': HERE / 'local-api.cjs',
           'registration.py': HERE.parent / 'registration.py'}
PAYLOAD = {*SOURCES, 'private-config.json'}
INVENTORY = 'install.json'
ORIGINAL_HASH = 'c45a466eb23911c25bbcd9a2466589ab010de61e641a8e60eb58c10abf6164c5'
PATCHED_HASH = 'bb35095d00e4d10d7eecaf01cfa09f6934c0e7b46b8cbb7d051b5cfe00e2cbb9'
ANCHOR = b'            await requestHandler(req, res);'
# Relative to next/dist/server/lib. All paths specific to an installation live
# in private-config.json outside public/ and .next/static/.
MOUNT = b"""            if (req.url === '/api/local-preferences/codex' || req.url === '/api/local-preferences/dsh') {
                try {
                    if (await require('../../../../../local-preferences/local-api.cjs').handle(req,res)) return;
                } catch {
                    if (!res.destroyed && !res.writableEnded) {
                        if (!res.headersSent) {
                            res.writeHead(503, {'Content-Type':'application/json; charset=utf-8', 'Cache-Control':'no-store', 'X-Content-Type-Options':'nosniff'});
                            res.end('{"ok":false,"error":"unavailable"}');
                        } else {
                            res.end();
                        }
                    }
                    return;
                }
            }
"""


class ConnectionError(RuntimeError):
    """Diagnostics never contain a path, user-supplied configuration or a server response."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def patched(source):
    if digest(source) != ORIGINAL_HASH or source.count(ANCHOR) != 1:
        raise ConnectionError('控制台版本不匹配或启动脚本有外部改动。')
    data = source.replace(ANCHOR, MOUNT + ANCHOR)
    if digest(data) != PATCHED_HASH:
        raise ConnectionError('启动脚本生成结果校验失败。')
    return data


def _plain(path):
    if (path.resolve() != path.absolute() or path.is_symlink()
            or (path.exists() and getattr(path.lstat(), 'st_file_attributes', 0) & 0x400)):
        raise ConnectionError('安装路径有重定向，已停止操作。')


def _read(path):
    _plain(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 1024 * 1024:
        raise ConnectionError('文件类型、链接数或大小异常，已停止操作。')
    return path.read_bytes()


def _folder(raw):
    web = Path(raw).expanduser().absolute()
    folder = web / STANDALONE
    _plain(folder)
    if (not folder.is_dir() or str(folder).startswith(('//', '\\\\')) or
            re.search(r'(?:^|/)(?:public|\.next/static)(?:/|$)', folder.as_posix(), re.I)):
        raise ConnectionError('未找到独立控制台，或路径位于公开目录内。')
    return folder


def _json(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode('utf-8')


def _inventory(payload):
    return _json({'owner': OWNER, 'host': PATCHED_HASH,
                  'files': {name: digest(data) for name, data in payload.items()}})


def _payload(folder, options):
    config = {}
    for owner, module, python in (('codex', options.codex_dir, options.codex_python),
                                  ('dsh', options.dsh_profile, options.dsh_python)):
        if module is None and python is None:
            continue
        if module is None or python is None:
            raise ConnectionError('请同时指定对应智能体的模块目录和 Python 解释器。')
        module = module.expanduser().resolve(strict=True)
        python = python.expanduser().resolve(strict=True)
        if (not module.is_dir() or not python.is_file() or
                not re.fullmatch(r'python(?:3(?:\.\d+)?)?(?:\.exe)?', python.name, re.I) or
                any(str(path).startswith(('//', '\\\\')) for path in (module, python))):
            raise ConnectionError('模块目录或 Python 解释器不符合本机接口要求。')
        config[owner] = {'moduleDir': str(module), 'python': str(python),
                         'script': str(folder / PRIVATE / 'worker.py')}
    if not config:
        raise ConnectionError('至少指定一个本机偏好后端。')
    if len({os.path.normcase(spec['moduleDir']) for spec in config.values()}) != len(config):
        raise ConnectionError('两种智能体必须使用不同的模块目录。')
    files = {'private-config.json': _json(config)}
    if len(files['private-config.json']) > 16384:
        raise ConnectionError('后端路径过长。')
    for name, source in SOURCES.items():
        data = _read(source)
        if not data:
            raise ConnectionError('控制台连接组件缺失。')
        if name.endswith('.py'):
            compile(data, name, 'exec')
        files[name] = data
    files[INVENTORY] = _inventory(files)
    return files


def _installed(directory):
    _plain(directory)
    if not directory.exists():
        return {}
    if not directory.is_dir() or {p.name for p in directory.iterdir()} != PAYLOAD | {INVENTORY}:
        raise ConnectionError('发现未受管理的文件，已保留现有接口目录。')
    files = {name: _read(directory / name) for name in PAYLOAD}
    if not all(files.values()) or _read(directory / INVENTORY) != _inventory(files):
        raise ConnectionError('接口目录已被其他程序修改，已保留现有文件。')
    files[INVENTORY] = _inventory(files)
    return files


@contextmanager
def _lock(folder):
    path = folder / LOCK
    try:
        handle = path.open('xb')
    except FileExistsError:
        raise ConnectionError('另一个安装或恢复操作尚未结束。') from None
    with handle:
        inode = os.fstat(handle.fileno())
    try:
        yield
    finally:
        if path.exists() and os.path.samestat(inode, path.lstat()):
            path.unlink()


def _change(path, old, new):
    """Publish a single verified file. Never write through a hard link."""
    if _read(path) != old:
        raise ConnectionError('操作过程中有其他程序更改了文件。')
    if new is None:
        path.unlink()
        return
    mode = 0o600 if old is None else stat.S_IMODE(path.stat().st_mode)
    fd, name = tempfile.mkstemp(prefix='.preferences-', dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(new)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != 'nt':
            temp.chmod(mode)
        if _read(path) != old:
            raise ConnectionError('操作过程中有其他程序更改了文件。')
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _execute(folder, options):
    server, backup, directory = folder / SERVER, folder / BACKUP, folder / PRIVATE
    current, saved = _read(server), _read(backup)
    if not current or (saved is not None and digest(saved) != ORIGINAL_HASH):
        raise ConnectionError('控制台启动文件缺失或原始备份不匹配。')
    original = saved if saved is not None else current
    updated = patched(original)
    if current not in (original, updated):
        raise ConnectionError('启动脚本已被其他程序修改，未覆盖。')
    before = _installed(directory)
    if (before and saved is None) or (current == updated and not before):
        raise ConnectionError('安装记录不完整，已保留现有文件。')
    restore = options.action == 'restore'
    target = original if restore else updated
    desired = {} if restore else _payload(folder, options)
    changes = []
    if not restore and saved is None:
        changes.append((backup, None, original))
    # Restore the original listener before removing its dependencies. On
    # installation, switch the listener only after its dependencies are ready.
    host = [(server, current, target)] if current != target else []
    files = [(directory / name, before.get(name), desired.get(name))
             for name in sorted(PAYLOAD) + [INVENTORY] if before.get(name) != desired.get(name)]
    changes.extend(host + files if restore else files + host)
    if options.action == 'check' or not changes:
        return f'{options.action} 校验通过，待更新 {len(changes)} 个文件。'
    done = []
    created = False
    try:
        if not before and desired:
            directory.mkdir(mode=0o700)
            created = True
        for path, old, new in changes:
            _change(path, old, new)
            done.append((path, old, new))
        if (_read(server) != target or _read(backup) != original
                or (desired and _installed(directory) != desired)):
            raise ConnectionError('本机接口安装结果校验失败。')
        if restore and before:
            directory.rmdir()  # Never remove unrelated files, even during a race.
    except (Exception, KeyboardInterrupt):
        for path, old, new in reversed(done):
            if _read(path) == new:
                _change(path, new, old)
        if created and not any(directory.iterdir()):
            directory.rmdir()
        raise
    return f'{options.action} 完成，已校验 {len(changes)} 个文件。请按原方式重启控制台。'


def run(options):
    if options.action not in ('check', 'apply', 'restore'):
        raise ConnectionError('未知操作。')
    folder = _folder(options.web_root)
    if options.action == 'check':
        return _execute(folder, options)
    with _lock(folder):
        return _execute(folder, options)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('action', choices=('check', 'apply', 'restore'))
    parser.add_argument('--web-root', type=Path, required=True)
    for option in ('codex-dir', 'codex-python', 'dsh-profile', 'dsh-python'):
        parser.add_argument('--' + option, type=Path)
    try:
        print(run(parser.parse_args()))
    except ConnectionError as exc:
        sys.exit(str(exc))
    except (OSError, ValueError, RuntimeError, SyntaxError):
        sys.exit('无法操作本机控制台接口。请检查目录、解释器及文件权限。')


if __name__ == '__main__':
    main()
