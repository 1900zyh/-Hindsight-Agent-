"""Read DSH session headers only. Full messages are opened for source verification."""
import json
import os
from pathlib import Path
import re
from . import history, workspace


def home():
    # DSH Desktop supports a relocated home through a local junction. Resolve
    # this one known root, then reject redirects in the resolved session tree.
    path=Path(os.environ.get('DSH_HOME') or str(Path.home()/'.dsh'))
    if not path.is_absolute():
        raise ValueError('session_home')
    return workspace._local(path.resolve(strict=True))


def _path(raw):
    path = workspace._local(Path(raw))
    base = home()/'sessions'
    if not path.is_relative_to(base) or not path.is_file() or path.suffixes[-2:] != ['.jsonl','.zstd']:
        raise ValueError('session_path')
    return path


def _registry():
    base = home()/'sessions'
    if not base.is_dir():
        return []
    result = {}
    duplicate = set()
    for group in base.iterdir():
        if workspace._link(group) or not group.is_dir():
            continue
        for folder in group.iterdir():
            sid = folder.name
            if workspace._link(folder) or not folder.is_dir() or not re.fullmatch(r'[\w.-]{1,160}',sid):
                continue
            paths = [p for p in folder.glob('*.jsonl.zstd') if p.is_file() and not workspace._link(p)]
            if len(paths) != 1:
                continue
            try:
                path = _path(str(paths[0]))
                with history._open_session(path) as stream:
                    line = stream.readline(131073)
                if len(line)>131072:
                    continue
                head=json.loads(line)
                if (head.get('type')!='session' or head.get('id')!=sid or head.get('isSeeded') is not False
                    or 'origin' in head or 'parentSession' in head or head.get('delegationDepth',0)!=0
                    or not workspace.project_key(head.get('cwd'))):
                    continue
                if sid in result:
                    duplicate.add(sid)
                result[sid]=dict(id=sid,cwd=head['cwd'],rollout_path=str(path),updated_at=path.stat().st_mtime)
            except (OSError,ValueError,KeyError,TypeError,EOFError):
                continue
    return [row for sid,row in result.items() if sid not in duplicate]


def scan_once(*args, **kwargs):
    # Session-wide learning is intentionally unavailable in fact mode.
    return dict(threads=0,messages=0,skipped=0,errors=0)
