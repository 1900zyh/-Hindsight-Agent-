"""Match DSH's bank routing using local paths and Git directory markers only."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata


def _normalize(path):
    return unicodedata.normalize('NFC', os.path.normcase(os.path.normpath(str(path))))


def _local(path):
    if not path.is_absolute() or '..' in path.parts or str(path).startswith(('\\\\', '//')):
        raise ValueError
    if os.name == 'nt':
        import ctypes
        if (not re.fullmatch('[a-zA-Z]:', path.drive) or
                ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6)):
            raise ValueError
    for part in (*reversed(path.parents), path):
        if _link(part):
            raise ValueError
    return path


def _link(path):
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _pointer(path, prefix):
    if _link(path) or not path.is_file():
        raise ValueError
    with path.open('r', encoding='utf8') as f:
        text = f.read(4097).strip()
    value = text.removeprefix(prefix).strip()
    if not text.startswith(prefix) or not value or len(text) > 4096 or len(text.splitlines()) != 1:
        raise ValueError
    return _local(Path(os.path.normpath(path.parent / value)))


def _root(cwd):
    """Return the main Git root, or None for an ordinary non-repository directory."""
    for parent in (cwd, *cwd.parents):
        dotgit = parent / '.git'
        if not os.path.lexists(dotgit):
            continue
        if _link(dotgit):
            raise ValueError
        git = dotgit if dotgit.is_dir() else _pointer(dotgit, 'gitdir:')
        marker = git / 'commondir'
        main = _pointer(marker, '') if os.path.lexists(marker) else git
        if main.name.casefold() != '.git' or not main.is_dir():
            raise ValueError
        return main.parent
    return None


def _configured(path):
    if not isinstance(path, str) or not path.strip():
        raise ValueError
    configured = Path(path)
    if configured.parts and configured.parts[0] == '~':
        configured = Path.home().joinpath(*configured.parts[1:])
    return _normalize(configured)


def _lookup(table, directory):
    """Use the nearest matching parent, rejecting conflicting normalized paths."""
    paths = {_normalize(p) for p in (directory, *directory.parents)}
    hits = {}
    for path, value in table.items():
        root = _configured(path)
        if root in paths:
            if value is None or hits.setdefault(root, value) != value:
                raise ValueError
    return hits[max(hits, key=len)] if hits else None


def config_path():
    override = os.environ.get('HINDSIGHT_CONFIG')
    if not override:
        return Path.home() / '.hindsight' / 'coding-agent.json'
    path = Path(override).expanduser()
    # Relative paths would vary between the installer, DSH and the hook.
    if not path.is_absolute() or not path.is_file():
        raise ValueError('HINDSIGHT_CONFIG must point to an existing absolute path')
    return path


def _options():
    # DSH applies the environment first, then common settings, then harnesses.dsh.
    # Only the fields affecting project identity and opt-in are used here.
    env = {}
    for field, suffix in (('bankId', 'BANK_ID'), ('bankIdTemplate', 'BANK_ID_TEMPLATE'),
                          ('disabled', 'DISABLED'), ('dynamicBankId', 'DYNAMIC_BANK_ID'),
                          ('resolveWorktrees', 'RESOLVE_WORKTREES'), ('optInOnly', 'OPT_IN_ONLY'),
                          ('optInPaths', 'OPT_IN_PATHS'), ('requireGitRepo', 'REQUIRE_GIT_REPO')):
        value = os.environ.get('HINDSIGHT_' + suffix, '')
        if not value.strip():
            continue
        if field == 'optInPaths':
            env[field] = [p.strip() for p in value.split(',') if p.strip()]
        elif field in ('bankId', 'bankIdTemplate'):
            env[field] = value
        else:
            env[field] = value.strip().lower() in ('1', 'true', 'yes', 'on')
    cfg = config_path()
    try:
        data = json.loads(cfg.read_text('utf-8-sig'))
    except FileNotFoundError:
        return env
    local = data.get('harnesses', {}).get('dsh', {})
    options = {**env, **data, **local}
    for field in ('banks', 'paths'):
        options[field] = {**data.get(field, {}), **local.get(field, {})}
    return options


def _bank_name(options, cwd, root):
    static = options.get('bankId')
    dynamic = options.get('dynamicBankId')
    if dynamic is False or (dynamic is None and static):
        return static or 'coding'
    template = options.get('bankIdTemplate') or 'coding-agent::{gitProject}'
    names = {'gitProject': (root or cwd).name or 'unknown', 'project': cwd.name or 'unknown', 'harness': 'dsh'}
    # Unknown or origin-dependent templates cannot safely identify a project
    # without inspecting Git content or other identity data. Do not guess.
    return re.sub(r'\{([a-zA-Z_]+)\}', lambda match: names[match.group(1)], template)


def _allowed(bank):
    if not isinstance(bank, str) or not bank.strip() or re.search(r'[/\\\x00-\x1f]', bank):
        return False
    name = bank.strip().casefold()
    return name != 'codex' and not name.startswith(('codex-', 'codex:', 'personal-preferences'))


def project_key(raw):
    """Return a digest, or None for disabled, ambiguous or unsafe locations."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        cwd = _local(Path(raw.removeprefix('\\\\?\\')))
        if not cwd.is_dir():
            return None
        options = _options()
        if options.get('disabled'):
            return None
        resolve = options.get('resolveWorktrees') is not False
        root = _root(cwd) if resolve or options.get('requireGitRepo') else None
        directories = (cwd, root) if resolve and root and root != cwd else (cwd,)
        mapping = options.get('mapPathToBank', {})
        direct = _lookup(mapping, cwd)
        mapped = _lookup(mapping, root) if direct is None and len(directories) > 1 else direct
        if mapped is not None and not _allowed(mapped):
            return None
        # Explicit path mappings count as opt-in. A static bank ID alone never does.
        if options.get('requireGitRepo') and not direct and root is None:
            return None
        if options.get('optInOnly') and not mapped:
            paths = options.get('optInPaths')
            if not isinstance(paths, list):
                return None
            approved = {_configured(p) for p in paths if isinstance(p, str) and p.strip()}
            if not any(_normalize(p) in approved for d in directories for p in (d, *d.parents)):
                return None
        for directory in directories:
            section = _lookup(options.get('paths', {}), directory)
            if section is not None:
                if section.get('disabled'):
                    return None
                break
        resolved = mapped or _bank_name(options, cwd, root if resolve else None)
        banks = options.get('banks', {})
        if not _allowed(resolved) or banks.get(resolved, {}).get('disabled'):
            return None
        # DSH applies the selected bank's rename once. Do not count aliases as
        # extra projects, or let a redirect enter a disabled or non-DSH bank.
        bank = banks.get(resolved, {}).get('bank') or resolved
        if not _allowed(bank) or banks.get(bank, {}).get('disabled'):
            return None
        return digest_bank(bank)
    except (ValueError, TypeError, KeyError, AttributeError, RuntimeError, OSError):
        return None


def digest_bank(bank):
    name = unicodedata.normalize('NFC', bank).casefold()
    return hashlib.sha256(('dsh\0' + name).encode('utf8')).hexdigest()
