"""Per-user Start Menu entry for the isolated DSH desktop preference editor."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
from pathlib import Path


class ShortcutError(RuntimeError):
    """A diagnostic that never includes shortcut contents or command output."""


_WINDOWS = os.name == 'nt'
_DESCRIPTION = 'DSH 个人偏好 (hindsight-dsh-preferences)'

# The PowerShell source is constant. Paths and arguments, including characters
# meaningful to the shell, are data in the child environment only.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$spec = $env:DSH_SHORTCUT_SPEC | ConvertFrom-Json
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($spec.path)
if ($null -ne $spec.save) {
    $link.TargetPath = $spec.save.target
    $link.Arguments = $spec.save.arguments
    $link.WorkingDirectory = $spec.save.working
    $link.Description = $spec.save.description
    $link.Save()
    $link = $shell.CreateShortcut($spec.path)
}
@{target=$link.TargetPath; arguments=$link.Arguments; working=$link.WorkingDirectory;
  description=$link.Description} | ConvertTo-Json -Compress
"""


def _link_path() -> Path:
    base = Path(os.environ.get('APPDATA', ''))
    if not base.is_absolute() or '..' in base.parts:
        raise ShortcutError('找不到当前用户的开始菜单目录。')
    return base / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'DSH 个人偏好.lnk'


def _link(path: Path, save=None) -> dict:
    system = Path(os.environ.get('SystemRoot', ''))
    if not system.is_absolute():
        raise ShortcutError('找不到 Windows PowerShell。')
    powershell = system / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    spec = json.dumps({'path': str(path), 'save': save})
    try:
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
             '-Command', _SCRIPT],
            env={**os.environ, 'DSH_SHORTCUT_SPEC': spec}, creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=20,
        )
        info = json.loads(result.stdout)
        if isinstance(info, dict) and all(isinstance(info.get(field), str)
                                         for field in ('target', 'arguments', 'working', 'description')):
            return info
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    raise ShortcutError('无法读取或创建开始菜单快捷方式，请检查 Windows PowerShell 和文件权限。')


def _releases(plugin: Path) -> Path:
    if (not plugin.is_absolute() or '..' in plugin.parts or plugin.name != 'plugin.mjs'
            or plugin.parent.parent.name != 'releases'):
        raise ShortcutError('插件路径必须指向 releases 目录下某个版本的 plugin.mjs。')
    return plugin.parent.parent


def _properties(folder: Path, target: Path) -> dict:
    manager = folder / 'dsh_prefs' / 'manager.py'
    return dict(target=str(target), arguments=f'-I -B -X utf8 "{manager}"',
                working=str(folder), description=_DESCRIPTION)


def _expected(plugin: Path, python: Path) -> dict:
    _releases(plugin)
    if not python.is_absolute() or '..' in python.parts or python.name.lower() != 'python.exe':
        raise ShortcutError('请提供 python.exe 的绝对路径。')
    pythonw = python.with_name('pythonw.exe')
    if not python.is_file() or not pythonw.is_file():
        raise ShortcutError('开始菜单快捷方式需要同一目录下的 python.exe 和 pythonw.exe。')
    if not plugin.is_file() or not (plugin.parent / 'dsh_prefs' / 'manager.py').is_file():
        raise ShortcutError('找不到 DSH 个人偏好插件或桌面管理器，请检查安装目录。')
    return _properties(plugin.parent, pythonw)


def _owned(info: dict, releases: Path) -> bool:
    folder, target = Path(info['working']), Path(info['target'])
    return (folder.parent == releases and '..' not in folder.parts
            and target.is_absolute() and target.name.lower() == 'pythonw.exe'
            and info == _properties(folder, target))


def _stamp(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ShortcutError('开始菜单存在同名的特殊文件，已保留原文件。')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def install(plugin: Path, python: Path) -> bool:
    """Create or upgrade an owned shortcut. Return True only if it changed."""
    if not _WINDOWS:
        return False
    try:
        expected = _expected(plugin, python)
        path = _link_path()
        before = _stamp(path)
        if before is not None:
            current = _link(path)
            if current == expected:
                return False
            if not _owned(current, _releases(plugin)):
                raise ShortcutError('开始菜单中已有其他同名快捷方式，已保留原文件。')
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent, prefix='.dsh-') as work:
            staged = Path(work) / path.name
            if _link(staged, expected) != expected or not staged.is_file():
                raise ShortcutError('无法验证新的 DSH 个人偏好快捷方式。')
            if _stamp(path) != before:
                raise ShortcutError('开始菜单快捷方式已被其他程序修改，请重试。')
            if before is None:
                staged.rename(path)  # Windows refuses to clobber a newly created file.
            else:
                staged.replace(path)
        return True
    except OSError:
        raise ShortcutError('无法更新 DSH 个人偏好快捷方式，请检查开始菜单的文件权限。') from None


def valid(plugin: Path, python: Path) -> bool:
    """Check the exact installed release, interpreter and editor files without writing."""
    if not _WINDOWS:
        return False
    try:
        path = _link_path()
        return _stamp(path) is not None and _link(path) == _expected(plugin, python)
    except (OSError, ShortcutError):
        return False


def remove(plugin: Path) -> bool:
    """Unlink only our release root's entry, even after the release was removed."""
    if not _WINDOWS:
        return False
    try:
        releases = _releases(plugin)
        path = _link_path()
        before = _stamp(path)
        if before is None or not _owned(_link(path), releases) or _stamp(path) != before:
            return False
        path.unlink()
        return True
    except (OSError, ShortcutError):
        return False
