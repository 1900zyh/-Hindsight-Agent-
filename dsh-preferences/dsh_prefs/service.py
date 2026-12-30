"""Background worker and a local status CLI. No new network listener."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = 'dsh_prefs'
from . import activity, collector, comparison, facts, learning, manual, prefs, syncer


def start():
    """Wake a detached singleton, keeping the prompt hook independent of the API."""
    if not learning.enabled():
        return False
    if _worker_locked():
        return True
    try:
        subprocess.Popen([sys.executable, '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve()), '--daemon'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            cwd=str(Path(__file__).resolve().parent),
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), close_fds=True)
        return True
    except OSError:
        activity.record('learn', 'worker_error', time.monotonic())
        return False


def _worker_locked():
    path = prefs.DB.parent / 'learning-worker.lock'
    if not path.exists():
        return False
    try:
        with path.open('r+b') as handle:
            try:
                syncer._try_lock(handle)
            except OSError:
                return True
    except OSError:
        return False
    return False


def _heartbeat():
    path = prefs.DB.parent / 'learning-heartbeat.json'
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'pid': os.getpid(), 'at': time.time()}), encoding='utf8')
    temporary.replace(path)


def run(*, once=False, scan_only=False):
    prefs.DB.parent.mkdir(parents=True, exist_ok=True)
    with (prefs.DB.parent / 'learning-worker.lock').open('a+b') as lock:
        try:
            syncer._try_lock(lock)
        except OSError:
            return 0
        scanned = 0
        while True:
            _heartbeat()
            if learning.enabled():
                try:
                    if facts.mode():
                        facts.repair_paused_once()
                    requested=manual.tick() if facts.mode() else False
                    if requested:
                        scanned=time.monotonic()
                    elif time.monotonic() - scanned >= 5 or once or scan_only:
                        if facts.mode():
                            facts.scan_once()
                        else:
                            collector.scan_once()
                        scanned = time.monotonic()
                    if not scan_only:
                        comparison.sweep_once()
                        done = learning.drain_once()
                        if done and prefs.pending_count():
                            prefs.sync()
                    else:
                        done = 0
                    if facts.mode():
                        manual.finish()
                    with prefs._db(True) as db:
                        learning._ensure(db)
                        db.execute("DELETE FROM learning_meta WHERE key='worker_error_type'")
                        db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)',
                                   ('worker_last_success',str(time.time())))
                except Exception as exc:
                    # Fixed diagnostic codes keep exception details and user
                    # content out of status and persistent logs.
                    kind=type(exc).__name__
                    allowed={'OSError','ValueError','KeyError','TypeError','OperationalError',
                             'ImportError','ModuleNotFoundError','AttributeError'}
                    try:
                        with prefs._db(True) as db:
                            learning._ensure(db)
                            db.execute('INSERT OR REPLACE INTO learning_meta VALUES (?,?)',
                                       ('worker_error_type',kind if kind in allowed else 'processing_error'))
                    except Exception:
                        pass
                    activity.record('learn', 'worker_error', time.monotonic())
                    done = 0
            else:
                done = 0
            if once or scan_only:
                break
            time.sleep(1 if done else 3)
    return 0


def status():
    result = learning.status()
    if __package__:
        from . import comparison_cache
    else:
        import comparison_cache
    result['comparison_cache']=comparison_cache.status()
    result['extraction']=manual.status()
    result['input_source']='project_facts' if facts.mode() else 'sessions'
    try:
        path = prefs.DB.parent / 'learning-heartbeat.json'
        beat = json.loads(path.read_text('utf8'))
        result['worker'] = {'pid': beat.get('pid'), 'last_tick': beat.get('at'),
                            'recent': _worker_locked() and time.time() - float(beat.get('at', 0)) < 90}
    except (OSError, ValueError, TypeError):
        result['worker'] = {'recent': False}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description='DSH 个人偏好大模型后台服务')
    parser.add_argument('--status', action='store_true')
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--scan-only', action='store_true')
    parser.add_argument('--daemon', action='store_true')
    parser.add_argument('--enable', action='store_true')
    parser.add_argument('--disable', action='store_true')
    parser.add_argument('--use-project-facts',action='store_true')
    parser.add_argument('--incremental-from-now',action='store_true')
    parser.add_argument('--model-settings',type=Path)
    args = parser.parse_args(argv)
    if args.enable and args.disable:
        parser.error('请只指定一种学习状态。')
    if args.enable or args.disable:
        learning.configure(args.enable)
    if args.use_project_facts:
        facts.activate(since=time.time() if args.incremental_from_now else None)
    if args.model_settings:
        from . import settings
        path=args.model_settings.absolute()
        if path.resolve()!=path or not path.is_file() or path.name!='llm_settings.py':
            parser.error('模型管理模块路径无效。')
        prefs.DB.parent.mkdir(parents=True,exist_ok=True)
        config=prefs.DB.parent/'model-settings.json'
        temporary=config.with_suffix('.tmp')
        temporary.write_text(json.dumps({'module':str(path)}),encoding='utf8')
        temporary.replace(config)
        settings.model_settings()
    if args.status:
        print(json.dumps(status(), ensure_ascii=False))
    elif args.daemon or args.once or args.scan_only:
        return run(once=args.once, scan_only=args.scan_only)
    elif args.enable:
        start()
    return 0


if __name__ == '__main__':
    sys.exit(main())
