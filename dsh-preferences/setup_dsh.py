"""Install a versioned DSH Desktop plugin. Run with the intended Python interpreter."""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
if sys.version_info < (3, 11):
    sys.exit('请使用 Python 3.11 或更高版本。')
sys.path.insert(0, str(ROOT))
try:
    import registration
except ModuleNotFoundError as error:
    if error.name != 'yaml':
        raise
    sys.exit('安装器缺少 PyYAML，请用当前 Python 运行 -m pip install -r requirements.txt。')
import windows_shortcut
from dsh_prefs import activity, bank, prefs, semantic, settings, workspace

RELEASES = Path.home() / '.hindsight' / 'dsh-preferences' / 'releases'
FILES = ('plugin.mjs',) + tuple('dsh_prefs/' + name + '.py' for name in (
    '__init__', 'activity', 'bank', 'detect', 'history', 'hook', 'manager', 'matching', 'prefs', 'semantic',
    'settings', 'syncer', 'workspace', 'adaptive', 'collector', 'project', 'learning', 'facts', 'llm', 'manual', 'service', 'comparison', 'queue_review', 'comparison_cache'))


class SetupError(RuntimeError):
    pass


@dataclass(frozen=True)
class Options:
    home: Path
    port: int
    model: Path | None
    shortcut: bool

    @property
    def profile(self):
        return self.home / 'profiles' / 'desktop'


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise SetupError('配置文件包含重复的选项。')
    return result


def parse():
    parser = argparse.ArgumentParser(description='为 DSH Desktop 配置独立的跨项目偏好。')
    parser.add_argument('action', choices=('install', 'check', 'history', 'manager', 'sync', 'dashboard', 'uninstall'))
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--web-root', type=Path, help='为本机控制台生成只读状态摘要')
    group.add_argument('--disconnect', action='store_true', help='停止向网页提供运行状态并清空统计摘要')
    parser.add_argument('--config', type=Path, help='本机 JSON 配置文件，示例见 config.example.json')
    parser.add_argument('--dsh-home', type=Path, help='含 profiles/desktop 的 DSH 主目录')
    parser.add_argument('--api-port', type=int, help='本机 Hindsight API 端口')
    parser.add_argument('--model-dir', type=Path, help='可选的本地中文 ONNX 模型目录')
    parser.add_argument('--no-shortcut', action='store_true', help='不创建 Windows 开始菜单入口')
    parser.add_argument('--dry-run', action='store_true', help='仅检查安装条件')
    parser.add_argument('--apply', action='store_true', help='将历史提取结果写入 DSH 偏好')
    args = parser.parse_args()
    if (args.action == 'dashboard') != bool(args.web_root or args.disconnect):
        parser.error('dashboard 需使用 --web-root 或 --disconnect，这两个选项仅供 dashboard 使用。')
    if (args.apply and args.action != 'history') or (args.dry_run and args.action != 'install'):
        parser.error('--apply 仅用于 history，--dry-run 仅用于 install。')
    try:
        cfg = json.loads(args.config.read_text('utf-8-sig'), object_pairs_hook=unique_fields) if args.config else {}
    except (OSError, ValueError):
        raise SetupError('无法读取配置，请检查文件位置和 JSON 格式。') from None
    if not isinstance(cfg, dict) or set(cfg) - {'dshHome', 'apiPort', 'modelDir', 'shortcut'}:
        raise SetupError('配置文件含未知选项，请参照 config.example.json。')
    for key in ('dshHome', 'modelDir'):
        value = cfg.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise SetupError(key + ' 必须是非空路径或 null。')
    port = args.api_port if args.api_port is not None else cfg.get('apiPort', 8888)
    shortcut = cfg.get('shortcut', True)
    if type(port) is not int or not 1 <= port <= 65535 or type(shortcut) is not bool:
        raise SetupError('端口应为 1–65535 之间的整数，shortcut 为 true 或 false。')
    home = args.dsh_home or cfg.get('dshHome') or os.environ.get('DSH_HOME') or '~/.dsh'
    model = args.model_dir or cfg.get('modelDir')
    options = Options(Path(home).expanduser().resolve(), port,
                      Path(model).expanduser().resolve() if model else None,
                      os.name == 'nt' and shortcut and not args.no_shortcut)
    return args, options


def sha(data):
    return hashlib.sha256(data).hexdigest()


_MODEL_PREFIX = 'dsh_prefs/model/'


def _read_models():
    """Verify the pinned pair in the selected source or installed release."""
    data = {}
    for name in semantic._FILES:
        path = semantic._MODEL / name
        if path.resolve() != path or not path.is_file():
            raise ValueError
        data[_MODEL_PREFIX + name] = semantic._read_verified(name)
    return data


def _shared_models(data, *, create=False):
    """Import the pinned pair once. Never rewrite a model linked to running releases."""
    pool = RELEASES.parent / 'models' / 'bge-small-zh-v1.5'
    paths = {_MODEL_PREFIX + name: pool / name for name in semantic._FILES}
    if pool.resolve() != pool or pool.is_relative_to(ROOT):
        raise SetupError('共享模型目录不应重定向或位于源码目录内。')
    if not pool.exists():
        if not create:
            return paths
        # Stage both files before exposing the shared directory. External
        # modelDir files can later change independently of the installed pair.
        pool.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=pool.parent) as tmp:
            staged = Path(tmp) / pool.name
            staged.mkdir(mode=0o700)
            for key, path in paths.items():
                raw = data[key]
                if (len(raw), sha(raw)) != semantic._FILES[path.name]:
                    raise SetupError('模型文件校验失败，已停止安装。')
                (staged / path.name).write_bytes(raw)
            try:
                staged.rename(pool)
            except OSError:
                if not pool.is_dir():
                    raise
                # A concurrent install may have created the pool first.
    for key, path in paths.items():
        if (path.resolve() != path or not path.is_file() or path.stat().st_size != len(data[key])
                or path.read_bytes() != data[key]):
            raise SetupError('共享模型文件缺失或与校验版本不符，已保留原文件并停止安装。')
    return paths


def source_files(options):
    data = {}
    for rel in FILES:
        src = ROOT / rel
        if src.resolve() != src or not src.is_file():
            raise SetupError('发布源码不完整或包含重定向。')
        data[rel] = src.read_bytes()
        if rel.endswith('.py'):
            compile(data[rel], rel, 'exec')
    if options.model:
        semantic._MODEL = options.model
        try:
            data.update(_read_models())
        except (OSError, ValueError):
            raise SetupError('模型文件缺失或校验失败，请核对 modelDir、文件名与版本。') from None
        _shared_models(data)  # Also check for conflicting local files on dry runs.
        try:
            semantic._rank('我喜欢回答开门见山。')
        except RuntimeError:
            raise SetupError('本地模型未能运行，请检查 requirements-semantic.txt 和模型目录。') from None
    return data


def describe(data, port, python):
    files = {name: sha(raw) for name, raw in data.items()}
    spec = {'format': 2, 'files': files, 'apiPort': port, 'python': str(python),
            'semanticEnabled': any(key.startswith(_MODEL_PREFIX) for key in files)}
    return sha(json.dumps(spec, sort_keys=True).encode())[:20]


def publish(options, data):
    python = Path(sys.executable).absolute()
    folder = RELEASES / describe(data, options.port, python)
    script = folder / 'dsh_prefs' / 'hook.py'
    config = dict(apiPort=options.port, python=str(python), script=str(script),
                  statusFile=str(folder / 'status.json'), semanticEnabled=bool(options.model))
    payload = {**data, 'runtime.json': (json.dumps(config, indent=2) + '\n').encode()}
    if folder.resolve() != folder.absolute() or folder.is_relative_to(ROOT):
        raise SetupError('安装目录不应重定向或位于源码目录内。')
    expected = {_MODEL_PREFIX + name for name in semantic._FILES} if options.model else set()
    if {key for key in data if key.startswith(_MODEL_PREFIX)} != expected:
        raise SetupError('安装选项与模型文件不一致。')
    links = _shared_models(data, create=True) if options.model else {}
    RELEASES.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not folder.exists():
        # Complete all files before exposing the module to the DSH loader.
        with tempfile.TemporaryDirectory(dir=RELEASES) as tmp:
            staged = Path(tmp) / 'release'
            for key, raw in payload.items():
                path = staged / key
                path.parent.mkdir(parents=True, exist_ok=True)
                if key in links:
                    try:
                        path.hardlink_to(links[key])
                    except (OSError, NotImplementedError):
                        raise SetupError('无法创建共享模型硬链接，请检查磁盘支持和权限，或取消 modelDir 使用规则识别。') from None
                else:
                    path.write_bytes(raw)
            staged.rename(folder)
    for key, raw in payload.items():
        path = folder / key
        if (path.resolve() != path or not path.is_file() or path.stat().st_size != len(raw)
                or path.read_bytes() != raw or (key in links and not path.samefile(links[key]))):
            raise SetupError('已安装版本存在本地改动，保留文件并停止切换。')
    return folder / 'plugin.mjs'


def entry(options):
    path = registration.get_entry(options.profile)
    if path is not None and (path.parent.parent != RELEASES or path.name != 'plugin.mjs'
                             or path.resolve() != path.absolute()):
        raise SetupError('发现由其他目录管理的同名插件，保留原注册。')
    return path


def check_project_config():
    try:
        cfg = workspace.config_path()
        options = workspace._options()
    except (OSError, ValueError, TypeError, AttributeError):
        raise SetupError('无法读取 Hindsight 项目配置，请检查 coding-agent.json 或 HINDSIGHT_CONFIG。') from None
    if (options.get('bankId') == bank.BANK_ID or options.get('bankIdTemplate') == bank.BANK_ID
            or (cfg.is_file() and bank.BANK_ID in cfg.read_text('utf-8-sig'))):
        raise SetupError('个人库 ID 出现在现有项目配置中，请先排除项目映射冲突。')
    if prefs.DB.resolve() != prefs.DB.absolute():
        raise SetupError('DSH 本地存储路径已重定向，停止操作。')


def install(options, dry_run=False):
    if not (options.profile / 'package.json').is_file():
        raise SetupError('未找到 DSH Desktop 配置，请先打开一次桌面端或提供 --dsh-home。')
    current = entry(options)
    check_project_config()
    data = source_files(options)
    if options.shortcut:
        try:
            import tkinter
        except ImportError:
            raise SetupError('无法加载 Tk，请安装带 Tk 的 Python 或使用 --no-shortcut。') from None
        try:
            tkinter.Tcl()
        except (tkinter.TclError, RuntimeError, OSError):
            raise SetupError('无法加载 Tk，请安装带 Tk 的 Python 或使用 --no-shortcut。') from None
        if not Path(sys.executable).with_name('pythonw.exe').is_file():
            raise SetupError('缺少 pythonw.exe，请安装带 Tk 的 Python 或使用 --no-shortcut。')
    # Pin the port for this process without trusting a checkout-local runtime.json.
    bank.api_port = lambda: options.port
    if dry_run:
        available = bank._Client(5, 0).ready()
        print('安装检查通过。个人库' + ('已就绪。' if available else '将在安装时创建。'))
        return
    plugin = publish(options, data)
    bank.ensure(timeout=10, retries=0)
    changed = registration.register(options.profile, plugin, expected=current)
    try:
        if entry(options) != plugin:
            raise SetupError('未能确认插件注册。')
        if options.shortcut:
            windows_shortcut.install(plugin, Path(sys.executable))
        elif current is not None and os.name == 'nt':
            # A shortcut to the previous release may point to a different API port.
            windows_shortcut.remove(current)
    except Exception:
        if changed and entry(options) == plugin:
            if current is None:
                registration.unregister(options.profile, plugin)
            elif current.is_file():
                registration.register(options.profile, current, expected=plugin)
        raise
    print('DSH 个人偏好' + ('已注册。' if changed else '已是当前版本。'))
    print('本地语义识别' + ('已启用。' if options.model else '未启用，使用规则识别。'))
    if changed:
        print('如 DSH 尚未加载新版本，请保存工作后完全退出并重新打开 DSH Desktop。')


def select_release(plugin):
    if plugin is None:
        raise SetupError('尚未注册 DSH 个人偏好。')
    folder = plugin.parent
    settings.RUNTIME = folder / 'runtime.json'
    if settings.RUNTIME.resolve() != settings.RUNTIME:
        raise SetupError('插件运行配置的路径异常。')
    try:
        config = json.loads(settings.RUNTIME.read_bytes(), object_pairs_hook=unique_fields)
        python = Path(config['python'])
        port = settings.api_port()
        script, marker = Path(config['script']), Path(config['statusFile'])
    except (OSError, ValueError, TypeError, KeyError):
        raise SetupError('插件运行配置缺失或无效。请核对安装副本和端口，再用 install 安装。') from None
    if (not python.is_absolute() or not python.is_file()
            or script != folder / 'dsh_prefs/hook.py' or marker != folder / 'status.json'):
        raise SetupError('已安装版本的路径或解释器失效，请重新安装。')
    semantic._MODEL = folder / 'dsh_prefs/model'
    if (config.get('semanticEnabled') is not semantic._MODEL.is_dir()
            or semantic._MODEL.resolve() != semantic._MODEL):
        raise SetupError('运行配置与模型目录不一致，请核对当前版本并重新安装。')
    if any((folder / k).resolve() != folder / k for k in FILES):
        raise SetupError('安装文件中出现重定向。')
    data = {k: (folder / k).read_bytes() for k in FILES}
    if config['semanticEnabled']:
        try:
            data.update(_read_models())
            if any(not (folder / k).samefile(path) for k, path in _shared_models(data).items()):
                raise ValueError
        except (ValueError, OSError):
            raise SetupError('共享模型或硬链接校验失败，请核对模型文件和安装副本。') from None
    if describe(data, port, python) != folder.name:
        raise SetupError('已安装版本校验失败，请先检查本地文件。')
    if any((ROOT / k).read_bytes() != data[k] for k in FILES):
        raise SetupError('源码和已安装版本不一致，请先用 install 更新。')
    return python


def check(plugin, python):
    print('DSH 已注册，运行文件校验通过。')
    fact_learning=False
    if prefs.DB.exists():
        with closing(sqlite3.connect(prefs.DB.as_uri()+'?mode=ro',uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_config'").fetchone():
                row=db.execute('SELECT enabled FROM learning_config WHERE id=1').fetchone()
                fact_learning=bool(row and row[0])
    print('偏好识别方式为' + ('项目事实增量大模型学习。' if fact_learning else
                          '规则和本地语义模型。' if semantic.available() else '本地规则。'))
    marker = plugin.parent / 'status.json'
    if marker.is_file():
        from datetime import datetime
        try:
            status = json.loads(marker.read_bytes())
            loaded = datetime.fromtimestamp(status['loadedAt'] / 1000).isoformat(timespec='seconds')
            print(f"当前版本上次加载时间 {loaded}，进程号 {int(status['pid'])}。")
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            print('加载记录无效，请重开 DSH Desktop 后复查。')
    else:
        print('尚未看到当前版本的加载记录。请在 DSH Desktop 重开后复查。')
    if os.name == 'nt':
        print('开始菜单入口' + ('已核验。' if windows_shortcut.valid(plugin, python) else '未配置或不匹配。'))
    for item in activity.recent(5):
        from datetime import datetime
        stamp = datetime.fromtimestamp(item['at'] / 1000).isoformat(timespec='seconds')
        print(f"{stamp}  {activity.describe(item)}  {item['ms']} 毫秒")
    if not prefs.DB.exists():
        print('本地偏好库尚未初始化，首次使用时自动建立。')
    else:
        with closing(sqlite3.connect(prefs.DB.as_uri() + '?mode=ro', uri=True)) as db:
            counts = dict(db.execute('SELECT status, count(*) FROM items GROUP BY status'))
            pending = db.execute('SELECT count(*) FROM outbox').fetchone()[0]
            print('学习和应用' + ('已开启。' if prefs._enabled(db) else '已暂停。'))
            print(f"本地生效 {counts.get('active', 0)} 条，候选 {counts.get('candidate', 0)} 条，待同步 {pending} 条。")
    if not bank._Client(5, 0).ready():
        raise SetupError('DSH 偏好库缺失，请再次执行 install。')
    print(f'个人库 {bank.BANK_ID} 就绪，端口 {settings.api_port()}。')


def configure_dashboard(root):
    try:
        if root is not None:
            root = root.expanduser().resolve(strict=True)
            manifest = json.loads((root / 'build.json').read_bytes())
            if manifest.get('version') != '1.4.1' or manifest.get('zh_ui', {}).get('locale') != 'zh-CN':
                raise ValueError
        activity.dashboard(root)
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        raise SetupError('无法配置网页摘要，请检查控制台版本、目录和文件权限。') from None
    print('已启用本机网页状态摘要。' if root is not None else '已关闭网页状态摘要。')


def main():
    args, options = parse()
    if args.action == 'install':
        install(options, args.dry_run)
        return
    if args.action == 'dashboard' and args.disconnect:
        configure_dashboard(None)
        return
    plugin = entry(options)
    if args.action == 'uninstall':
        if plugin is not None:
            registration.unregister(options.profile, plugin)
            windows_shortcut.remove(plugin)
            if (prefs.DB.parent / 'dashboard.json').is_file():
                configure_dashboard(None)
        print('DSH 偏好插件已取消注册。重新打开 DSH 后生效。保留安装副本、个人库和本地数据。')
        return
    check_project_config()
    python = select_release(plugin)
    if args.action == 'check':
        check(plugin, python)
    elif args.action == 'dashboard':
        configure_dashboard(args.web_root)
    elif args.action == 'manager':
        from dsh_prefs import manager
        manager.main()
    elif args.action == 'history':
        from dsh_prefs import history
        if semantic._MODEL.is_dir():
            try:
                semantic._rank('我喜欢回答开门见山。')
            except RuntimeError:
                raise SetupError('历史提取无法加载已安装的语义模型，请使用安装时的 Python。') from None
        history.run(options.home, args.apply)
        if args.apply:
            activity.refresh()
    elif args.action == 'sync':
        pending = prefs.sync()
        print(f'待同步 {pending} 条。')
        if pending:
            raise SetupError('部分偏好仍在队列，请检查本机服务后重试。')


if __name__ == '__main__':
    try:
        main()
    except (SetupError, registration.RegistrationError, windows_shortcut.ShortcutError, bank.BankError) as exc:
        sys.exit(str(exc))
    except Exception as exc:
        # Never echo potentially private file contents, prompts or HTTP responses.
        if type(exc).__name__ == 'HistoryError':
            sys.exit(str(exc))
        sys.exit('未完成操作，请核对本机环境、文件与服务，错误类型为 ' + type(exc).__name__)
