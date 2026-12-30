"""The installer writes runtime.json next to plugin.mjs, outside the checkout."""
import json
from pathlib import Path


RUNTIME = Path(__file__).resolve().parents[1] / 'runtime.json'


def api_port():
    if not RUNTIME.is_file() or RUNTIME.resolve() != RUNTIME:
        raise ValueError('缺少有效的 DSH 运行配置，请重新安装。')
    value = json.loads(RUNTIME.read_bytes())['apiPort']
    if type(value) is not int or not 1 <= value <= 65535:
        raise ValueError('Hindsight 端口无效')
    return value


def model_settings():
    """Resolve an explicitly configured local model manager without sharing selections."""
    from . import prefs
    file = prefs.DB.parent / 'model-settings.json'
    if not file.exists():
        return None
    if file.resolve() != file or file.stat().st_nlink != 1 or file.stat().st_size > 8192:
        raise ValueError('模型配置路径无效。')
    path = Path(json.loads(file.read_bytes())['module'])
    if (not path.is_absolute() or path.resolve() != path or not path.is_file()
            or path.name != 'llm_settings.py'):
        raise ValueError('模型管理模块不可用。')
    return path
