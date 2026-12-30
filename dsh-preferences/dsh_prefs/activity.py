"""Bounded local diagnostics. Only enumerated outcomes leave the processing code."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from . import syncer


# Labels are constants. Neither exceptions nor strings from the prompt/manager
# are accepted as event details, including when reading a damaged local log.
_LABELS = {
    'review_required': '模型结果反复未通过校验，任务已保留待检查，停止自动重试',
    'local_validation': '本地保存校验未通过，已转待审核并停止自动重试',
    'duplicate': '已识别重复或被现有偏好完整包含，保留已有条目',
    'comparison_review': '已比对偏好，补充或冲突保留原项并等待审核',
    'comparison_done': '已有候选的语义比对已完成',
    'discovery_empty': '事实识别完成，模型未发现长期偏好',
    'origin_missing': '已发现候选，未找到可核验的用户原话',
    'verification_rejected': '已发现候选，原话核验未识别到对应偏好',
    'verification_ambiguous': '已发现候选，原话核验结果不唯一或不匹配',
    'older_evidence': '历史证据早于现有决定，保留现有偏好',
    'removed': '偏好已删除或已忽略，未自动恢复',
    'manual_protected': '保留人工确认的偏好',
    'ambiguous_retraction': '撤回依据不足，未更改偏好',
    'retracted': '已核验撤回要求，偏好已撤下',
    'llm_queued': '已进入大模型识别队列', 'llm_done': '大模型处理完成，未新增偏好',
    'llm_retry': '大模型识别暂未完成，保留队列并重试', 'worker_error': '后台学习服务暂不可用',
    'loaded': '插件已加载', 'checked': '本地读取正常，暂无适用偏好',
    'applied': '已应用现有偏好', 'staged': '已识别偏好，等待本轮完成',
    'active': '偏好已生效', 'candidate': '候选已更新', 'unchanged': '已有相同偏好或已忽略',
    'no_match': '本轮已完成，未发现新偏好', 'synced': '同步完成',
    'read_only': '仅匹配已有偏好，未学习本轮内容', 'read_applied': '已应用偏好，未学习本轮内容',
    'paused': '学习与应用已暂停', 'skipped': '本轮已跳过', 'no_stage': '没有待处理的输入',
    'protected': '隐私保护，已跳过', 'archive': '归档或引用，已跳过',
    'not_eligible': '项目未启用或无法确定归属', 'too_large': '输入超出处理上限',
    'interrupted': '本轮未完成，不学习', 'pending': '同步未完成，稍后重试',
    'model_error': '本地模型不可用，已降级为规则识别', 'database_error': '本地数据库暂不可用',
    'sync_error': '同步失败，修改保留在本机', 'bridge_error': 'Python 处理失败',
    'runtime_error': '无法加载运行配置', 'python_error': '无法启动 Python',
    'invalid_reply': '插件返回无效结果', 'timeout': '偏好处理超时',
}
_ERRORS = frozenset(('model_error', 'database_error', 'sync_error', 'bridge_error', 'runtime_error',
                    'python_error', 'invalid_reply', 'timeout', 'pending', 'llm_retry', 'worker_error', 'review_required'))
_SKIPS = frozenset(('paused', 'skipped', 'no_stage', 'protected', 'archive', 'not_eligible',
                    'too_large', 'interrupted'))
_EVENTS = ('prompt', 'stop', 'sync', 'load', 'learn')
_LIMIT = 64 * 1024
_WEB = Path('node_modules/@vectorize-io/hindsight-control-plane/standalone/.next/static/dsh-preferences')


def _directory():
    from . import prefs
    folder = prefs.DB.parent
    if folder.resolve() != folder.absolute():
        raise ValueError('偏好目录重定向')
    return folder


def _file(path):
    if path.resolve() != path.absolute() or path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
        raise ValueError('诊断文件不能重定向')
    return path


@contextmanager
def _locked():
    folder = _directory()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _file(folder / 'activity.lock').open('a+b') as lock:
        for retry in range(5):
            try:
                syncer._try_lock(lock)
                break
            except OSError:
                if retry == 4:
                    raise
                time.sleep(.01)
        yield folder


def _atomic(path, data):
    _file(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(json.dumps(data, ensure_ascii=False, separators=(',', ':')).encode())
        except Exception:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _entry(event, reason, at, ms):
    if (event not in _EVENTS or not isinstance(reason, str) or reason not in _LABELS
            or type(at) is not int or not 0 < at <= 32_503_680_000_000
            or type(ms) is not int or not 0 <= ms <= 86_400_000):
        raise ValueError('无效的运行状态')
    result = 'error' if reason in _ERRORS else 'skipped' if reason in _SKIPS else 'ok'
    return dict(at=at, event=event, result=result, reason=reason, ms=ms)


def describe(record):
    return _LABELS.get(record.get('reason'), '未知状态')


def recent(limit=20):
    rows = []
    for filename in ('activity.jsonl', 'bridge.jsonl'):
        try:
            with _file(_directory() / filename).open('rb') as stream:
                stream.seek(max(0, stream.seek(0, os.SEEK_END) - _LIMIT))
                lines = stream.read(_LIMIT).splitlines()
        except (OSError, ValueError):
            continue
        for line in reversed(lines):
            if len(line) > 256:
                continue
            try:
                item = json.loads(line)
                rows.append(_entry(item['event'], item['reason'], item['at'], item['ms']))
            except (KeyError, TypeError, ValueError):
                continue
    return sorted(rows, key=lambda r: r['at'], reverse=True)[:max(0, min(100, limit))]


def snapshot():
    """Read aggregate counters in a single transaction without initializing or migrating anything."""
    from . import prefs
    result = dict(version=1, updatedAt=int(time.time() * 1000), enabled=True, active=0,
                  candidate=0, pending=0, localOnly=0, progress=[], recent=[])
    if prefs.DB.exists():
        if prefs.DB.resolve() != prefs.DB.absolute():
            raise ValueError('本地数据库路径已重定向')
        with closing(sqlite3.connect(prefs.DB.as_uri() + '?mode=ro', uri=True, timeout=.15)) as db:
            db.execute('BEGIN')
            result['enabled'] = prefs._enabled(db)
            counts = dict(db.execute('SELECT status,count(*) FROM items GROUP BY status'))
            result['active'] = counts.get('active', 0)
            result['candidate'] = counts.get('candidate', 0)
            result['pending'] = db.execute('SELECT count(*) FROM outbox').fetchone()[0]
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='local_items'").fetchone():
                result['localOnly'] = db.execute('SELECT count(*) FROM local_items').fetchone()[0]
            if result['candidate']:
                result['progress'] = [min(3, n) for n, in db.execute("""SELECT count(e.project) FROM items i
                    LEFT JOIN evidence e ON e.id=i.id WHERE i.status='candidate'
                    GROUP BY i.id ORDER BY 1 DESC LIMIT 10""")]
    for row in recent():
        result['recent'].append(dict(at=row['at'], event=row['event'], ms=row['ms'],
                                     result=row['result'], label=describe(row)))
    return result


def _target(root):
    if not root.is_absolute() or not (root / _WEB.parent).is_dir() or (root / _WEB).resolve() != root / _WEB:
        raise ValueError('找不到控制台静态资源目录，或目录含重定向。')
    return root / _WEB


def _publish(folder):
    config = _file(folder / 'dashboard.json')
    if not config.is_file():
        return
    root = Path(json.loads(config.read_bytes())['root'])
    target = _target(root)
    try:
        data = snapshot()
    except (sqlite3.Error, ValueError, OSError, TypeError):
        data = {'version': 1, 'unavailable': True}
    _atomic(target / 'status.json', data)


def dashboard(root):
    """Opt in to a read-only summary on a trusted loopback dashboard, or disconnect it."""
    with _locked() as folder:
        config = _file(folder / 'dashboard.json')
        prior = Path(json.loads(config.read_bytes())['root']) if config.exists() else None
        unavailable = {'version': 1, 'unavailable': True}
        # Validate the destination before disturbing the working dashboard. Only an
        # existing binding can repair its own unreadable summary and bridge files.
        if root is not None:
            target = _target(root)
            if prior != root:
                for name, marker in (('status.json', unavailable), ('bridge.json', {})):
                    path = _file(target / name)
                    if path.exists() and json.loads(path.read_bytes()) != marker:
                        raise ValueError('统计文件与其他安装冲突。')
            target.mkdir(mode=0o700, exist_ok=True)
            _atomic(target / 'bridge.json', {})
        if prior == root:
            if root is not None:
                _publish(folder)
            return
        old = _target(prior) if prior and (prior / _WEB).exists() else None
        if root is not None:
            _atomic(config, {'root': str(root)})
        try:
            if old:
                _atomic(old / 'bridge.json', {})
                _atomic(old / 'status.json', unavailable)
            if root is None:
                config.unlink()
            else:
                _publish(folder)
        except (Exception, KeyboardInterrupt):
            if root is None:
                raise
            if prior is None:
                config.unlink(missing_ok=True)
            else:
                _atomic(config, {'root': str(prior)})
                if old:
                    _publish(folder)
            raise


def refresh():
    try:
        if (_directory() / 'dashboard.json').is_file():
            with _locked() as folder:
                _publish(folder)
    except Exception:
        # Diagnostic availability must never change the preference transaction.
        return False
    return True


def record(event, reason, start):
    try:
        row = _entry(event, reason, int(time.time() * 1000), max(0, round((time.monotonic() - start) * 1000)))
        line = json.dumps(row, separators=(',', ':')).encode() + b'\n'
        with _locked() as folder:
            path = _file(folder / 'activity.jsonl')
            with path.open('a+b') as stream:
                size = stream.tell()
                if size:
                    # An interrupted append must not corrupt the following event.
                    stream.seek(-1, os.SEEK_END)
                    if stream.read(1) != b'\n':
                        stream.write(b'\n')
                        size += 1
                if size + len(line) > _LIMIT:
                    stream.seek(max(0, size - _LIMIT // 2))
                    keep = stream.read(_LIMIT // 2).partition(b'\n')[2]
                    stream.seek(0)
                    stream.truncate()
                    stream.write(keep)
                stream.write(line)
            _publish(folder)
    except Exception:
        return False
    return True
