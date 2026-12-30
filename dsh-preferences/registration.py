"""Register one Desktop Cordis plugin without re-serializing user YAML."""

from __future__ import annotations

import codecs
import json
import os
import re
import stat
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode


PLUGIN_ID = "hindsight-dsh-preferences"
_ANY = object()
_PATCH = "cordis.patch.yml"
_UNSAFE = "无法安全修改 DSH 的 cordis.patch.yml，请检查 YAML 格式或同名插件条目。"


class RegistrationError(RuntimeError):
    """A user-safe diagnostic which never embeds YAML content."""


@dataclass(frozen=True)
class _Entry:
    sequence: SequenceNode
    item: MappingNode
    name: ScalarNode
    path: Path


def _fields(node):
    if not isinstance(node, MappingNode):
        raise RegistrationError(_UNSAFE)
    result = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.value in result or key.value == "<<":
            raise RegistrationError(_UNSAFE)
        result[key.value] = value
    return result


def _check_groups(entry):
    # Group children share the root ID namespace. Never mistake one for our
    # own top-level registration or silently shadow it with another insert.
    pending, seen = [entry], set()
    while pending:
        fields = pending.pop()
        children = fields.get("config")
        if "group" not in fields or not isinstance(children, SequenceNode):
            continue
        if id(children) in seen:
            raise RegistrationError(_UNSAFE)
        seen.add(id(children))
        for child in children.value:
            nested = _fields(child)
            if getattr(nested.get("id"), "value", None) == PLUGIN_ID:
                raise RegistrationError("DSH 插件组中已有同名条目，已保留原配置。")
            pending.append(nested)


def _parse(text: str):
    # Compose only. DSH tags such as !!js must never be constructed or evaluated.
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, ValueError, RecursionError):
        raise RegistrationError(_UNSAFE) from None
    if root is None:
        return None, None
    if not isinstance(root, SequenceNode):
        raise RegistrationError(_UNSAFE)
    found = None
    for patch in root.value:
        fields = _fields(patch)
        if getattr(fields.get("id"), "value", None) == PLUGIN_ID:
            raise RegistrationError("检测到同名 DSH 插件的单独覆盖设置，请先检查该设置。")
        inserted = fields.get("insert")
        if inserted is None:
            continue
        if not isinstance(inserted, SequenceNode):
            raise RegistrationError(_UNSAFE)
        for row in inserted.value:
            entry = _fields(row)
            _check_groups(entry)
            if getattr(entry.get("id"), "value", None) != PLUGIN_ID:
                continue
            if found is not None:
                raise RegistrationError("检测到重复的 DSH 偏好插件条目，请先移除重复项。")
            name = entry.get("name")
            # Desktop can wrap a long quoted path across physical lines. PyYAML
            # resolves continuations in value and keeps the full span for edits.
            if (set(fields) != {"insert"} or set(entry) != {"id", "name"}
                    or not isinstance(name, ScalarNode) or name.tag != "tag:yaml.org,2002:str"
                    or (name.start_mark.line != name.end_mark.line and name.style not in ('"', "'"))
                    or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", name.value)
                    or not Path(name.value).is_absolute()):
                raise RegistrationError(_UNSAFE)
            seq, item = (root, patch) if len(inserted.value) == 1 else (inserted, row)
            # An alias could point outside the section we intend to edit.
            if not (patch.start_mark.index <= inserted.start_mark.index <= row.start_mark.index
                    and all(row.start_mark.index <= node.start_mark.index < row.end_mark.index
                            for pair in row.value for node in pair)):
                raise RegistrationError(_UNSAFE)
            found = _Entry(seq, item, name, Path(name.value))
    return root, found


def _add(text: str, root, quoted: str) -> str:
    if root is not None and root.flow_style:
        # Preserve a stock profile's [] and any comments around it.
        start = root.start_mark.index
        if text[start] != "[":
            raise RegistrationError(_UNSAFE)
        entry = '{"insert": [{"id": "' + PLUGIN_ID + '", "name": ' + quoted + '}]}'
        return text[:start + 1] + entry + (", " if root.value else "") + text[start + 1:]

    newline = "\r\n" if "\r\n" in text else "\n"
    end = root.end_mark.index if root else len(text)
    indent = " " * (root.start_mark.column if root else 0)
    block = newline.join(indent + line for line in (
        "- insert:", f"    - id: {PLUGIN_ID}", f"      name: {quoted}",
    ))
    if end and not text[:end].endswith("\n"):
        return text[:end] + newline + block + text[end:]
    return text[:end] + block + newline + text[end:]


def _remove(text: str, entry: _Entry) -> str:
    seq, item = entry.sequence, entry.item
    start, end = item.start_mark.index, item.end_mark.index
    if seq.flow_style:
        # For a flow sequence remove only the element and its separator.
        if len(seq.value) > 1:
            if item is seq.value[-1]:
                sep = re.search(r",[ \t]*$", text[:start])
                if not sep:
                    raise RegistrationError(_UNSAFE)
                start = sep.start()
            else:
                sep = re.match(r", ?", text[end:])
                if not sep:
                    raise RegistrationError(_UNSAFE)
                end += sep.end()
        return text[:start] + text[end:]

    line = start - item.start_mark.column
    if not re.fullmatch(r" *- +", text[line:start]):
        raise RegistrationError(_UNSAFE)
    # A block mapping's end mark includes trailing comments and blank lines.
    # Use the final scalar or closing bracket instead, leaving those lines intact.
    def content_end(node):
        if isinstance(node, ScalarNode) or node.flow_style:
            return node.end_mark.index
        last = node.value[-1]
        return content_end(last[1] if isinstance(node, MappingNode) else last)

    end = content_end(item)
    tail = re.match(r"[ \t]*(?:\r?\n|\Z)", text[end:])
    if not tail or re.search(r"(?m)^\s*#", text[line:end]):
        raise RegistrationError(_UNSAFE)
    if len(seq.value) == 1:
        return text[:line] + " " * seq.start_mark.column + "[]" + text[end:]
    if end == len(text):
        line -= 2 if text[:line].endswith("\r\n") else 1
    return text[:line] + text[end + tail.end():]


def _read(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None, None
    if not stat.S_ISREG(info.st_mode):
        raise RegistrationError("DSH 的 cordis.patch.yml 必须是普通文件。")
    return path.read_bytes(), stat.S_IMODE(info.st_mode)


def get_entry(profile: Path) -> Path | None:
    """Return the registered absolute module path, including a missing release."""
    try:
        data, _ = _read(Path(profile) / _PATCH)
        _, entry = _parse((data or b"").decode("utf-8-sig"))
        return entry.path if entry else None
    except (OSError, UnicodeError):
        raise RegistrationError("无法读取 DSH 插件配置，请检查文件权限和 UTF-8 编码。") from None


@contextmanager
def _profile_lock(profile: Path):
    # DSH's config editor and plugin manager both lock package.json for patch edits.
    lock = profile / "package.json.lock"
    try:
        fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise RegistrationError("DSH 正在更新插件配置，请稍后再试。") from None
    owner = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(f"{os.getpid()}\n".encode("ascii"))
        yield
    finally:
        try:
            if os.path.samestat(owner, lock.lstat()):
                lock.unlink()
        except FileNotFoundError:
            pass


def _commit(path: Path, original, mode, updated: bytes) -> None:
    if mode is not None and not mode & stat.S_IWUSR:
        raise RegistrationError("DSH 插件配置文件为只读，已保留原配置。")
    fd, filename = tempfile.mkstemp(dir=path.parent, prefix=".dsh-preferences-", suffix=".tmp")
    temp = Path(filename)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(updated)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(temp, mode)
        if _read(path) != (original, mode):
            raise RegistrationError("DSH 插件配置已被其他程序修改，请重试。")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _releases(plugin: Path) -> Path:
    if (not plugin.is_absolute() or ".." in plugin.parts or plugin.name != "plugin.mjs"
            or plugin.parent.parent.name != "releases"):
        raise RegistrationError("插件路径必须指向 releases 目录下某个版本的 plugin.mjs。")
    return plugin.parent.parent


def _change(profile: Path, plugin: Path, install: bool, expected=_ANY) -> bool:
    profile, plugin = Path(profile), Path(plugin)
    releases = _releases(plugin)
    try:
        if not profile.is_dir():
            if not install and not profile.exists():
                return False
            raise RegistrationError("找不到 DSH Desktop 配置目录，请先启动一次 DSH 或检查路径。")
        if install and not plugin.is_file():
            raise RegistrationError("找不到待注册的 plugin.mjs，请检查安装目录。")
        path = profile / _PATCH
        with _profile_lock(profile):
            original, mode = _read(path)
            data = original or b""
            text = data.decode("utf-8-sig")
            root, current = _parse(text)
            if current and _releases(current.path) != releases:
                raise RegistrationError("同名 DSH 插件位于其他安装目录，已保留原配置。")
            if ((not install and current and current.path != plugin) or
                    (expected is not _ANY and (current.path if current else None) != expected)):
                raise RegistrationError("插件版本已在其他进程中变更，请重新检查。")
            if install:
                if current and current.path == plugin:
                    return False
                quoted = json.dumps(plugin.as_posix(), ensure_ascii=False)
                if current:
                    name = current.name
                    updated = text[:name.start_mark.index] + quoted + text[name.end_mark.index:]
                else:
                    updated = _add(text, root, quoted)
            else:
                if not current:
                    return False
                updated = _remove(text, current)

            # Validate before the sole write to the live path. A failure leaves it unchanged.
            _, after = _parse(updated)
            if (after.path if after else None) != (plugin if install else None):
                raise RegistrationError(_UNSAFE)
            bom = codecs.BOM_UTF8 if data.startswith(codecs.BOM_UTF8) else b""
            _commit(path, original, mode, bom + updated.encode("utf-8"))
            return True
    except (OSError, UnicodeError):
        raise RegistrationError("无法更新 DSH 插件配置，请检查文件权限和 UTF-8 编码。") from None


def register(profile: Path, plugin: Path, *, expected=_ANY) -> bool:
    """Register or upgrade a release. Return True only if the patch changed."""
    return _change(profile, plugin, True, expected)


def unregister(profile: Path, plugin: Path) -> bool:
    """Remove only this release's registration, even after file loss."""
    return _change(profile, plugin, False)
