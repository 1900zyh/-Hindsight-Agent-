# Hindsight manual extraction backend v1
"""One operation for one local profile. Arguments come from the private UI configuration."""
from __future__ import annotations

import importlib
import importlib.util
import inspect
import json
from pathlib import Path
import re
import sqlite3
import sys
from types import ModuleType


BANKS = {'codex': 'personal-preferences', 'dsh': 'personal-preferences-dsh'}


class OperationError(Exception):
    pass


def regular(path):
    if not path.is_absolute() or path.resolve(strict=True) != path or not path.is_file():
        raise OperationError('unavailable')
    return path


def registered_module(profile):
    # Use the current registration, never a stale release left by uninstall or upgrade.
    filename = regular(Path(__file__).resolve().with_name('registration.py'))
    spec = importlib.util.spec_from_file_location('registration', filename)
    registration = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = registration
    spec.loader.exec_module(registration)
    try:
        plugin = registration.get_entry(profile)
    except registration.RegistrationError:
        # An unreadable or ambiguous profile is not a worker crash. Never
        # include the user's YAML or guess a release from the install folder.
        raise OperationError('unavailable') from None
    releases = Path.home() / '.hindsight' / 'dsh-preferences' / 'releases'
    if (not plugin or plugin.name != 'plugin.mjs' or plugin.parent.parent != releases
            or not re.fullmatch('[0-9a-f]{20}', plugin.parent.name)):
        raise OperationError('unavailable')
    folder = regular(plugin).parent
    config = json.loads(regular(folder / 'runtime.json').read_bytes())
    if (Path(config['python']) != Path(sys.executable) or Path(config['script']) != folder / 'dsh_prefs/hook.py'
            or type(config['apiPort']) is not int or not 1 <= config['apiPort'] <= 65535):
        raise OperationError('unavailable')
    return folder / 'dsh_prefs'


def backend(owner, location):
    if owner not in BANKS or not location.is_absolute() or location.resolve(strict=True) != location:
        raise OperationError('unavailable')
    folder = registered_module(location) if owner == 'dsh' else location
    for module in ('prefs', 'syncer', 'activity', 'bank', 'detect'):
        regular(folder / (module + '.py'))
    # A short-lived, isolated Python process loads one backend as a package. No
    # user project, transcript, search path or arbitrary module is an input.
    package = ModuleType('_profile')
    package.__path__ = [str(folder)]
    sys.modules[package.__name__] = package
    prefs = importlib.import_module('_profile.prefs')
    activity = importlib.import_module('_profile.activity')
    db = Path.home() / '.hindsight' / 'personal-prefs' / owner / 'preferences.sqlite3'
    if (prefs.DB != db or db.resolve() != db or (db.exists() and db.stat().st_nlink != 1)
            or prefs.syncer.bank.BANK_ID != BANKS[owner]):
        raise OperationError('unavailable')
    if not {'expected_updated', 'local_only', 'require_new'} <= set(inspect.signature(prefs.save).parameters):
        raise OperationError('unsupported')
    return prefs, activity


def _valid_version(request):
    return (isinstance(request.get('id'), str) and re.fullmatch('[a-f0-9]{32}', request['id'])
            and isinstance(request.get('version'), str) and 1 <= len(request['version']) <= 64)


def _mutate(prefs, action, data):
    if action == 'save':
        edit = 'id' in data
        if (set(data) != {'action', 'scope', 'text', 'localOnly'} | ({'id', 'version'} if edit else set())
                or (edit and not _valid_version(data)) or type(data['localOnly']) is not bool
                or not all(isinstance(data[k], str) for k in ('text', 'scope'))
                or any(c in data['text'] + data['scope'] for c in '\r\n\0\t')):
            raise OperationError('invalid')
        try:
            prefs._validate(data['text'], data['scope'], local_only=data['localOnly'])
        except ValueError as exc:
            hint = str(exc)
            if '仅本机' in hint:
                raise OperationError('local_required') from None
            if '凭据' in hint:
                raise OperationError('credentials') from None
            raise OperationError('invalid') from None
        prefs.save(data['text'], data['scope'], data.get('id'), local_only=data['localOnly'],
                   expected_updated=data.get('version'), require_new=not edit)
    elif action == 'remove' and set(data) == {'action', 'id', 'version'} and _valid_version(data):
        prefs.remove(data['id'], expected_updated=data['version'])
    elif action == 'toggle' and set(data) == {'action', 'enabled'} and type(data['enabled']) is bool:
        prefs.set_enabled(data['enabled'])
    else:
        raise OperationError('invalid')


def process(owner, prefs, activity, data):
    if not isinstance(data, dict) or owner not in BANKS:
        raise OperationError('invalid')
    action = data.get('action')
    if action == 'review_retry':
        if set(data) != {'action','id'}:
            raise OperationError('invalid')
        review = importlib.import_module(prefs.__package__ + '.queue_review')
        try:
            review.retry(data['id'])
        except ValueError as exc:
            raise OperationError('extraction_paused' if str(exc)=='extraction_paused' else 'invalid') from None
        manual = importlib.import_module(prefs.__package__ + '.manual')
        return {'ok':True,'owner':owner,'items':[],'summary':dict(activity.snapshot(),extraction=manual.status())}

    if action == 'extract':
        if set(data) not in ({'action'},{'action','mode'}) or data.get('mode','incremental') not in ('full','incremental'):
            raise OperationError('invalid')
    elif action in ('summary', 'list', 'sync'):
        if set(data) != {'action'}:
            raise OperationError('invalid')
    else:
        try:
            _mutate(prefs, action, data)
        except ValueError:
            raise OperationError('conflict') from None
    if action == 'extract':
        try:
            manual = importlib.import_module(prefs.__package__ + '.manual')
            manual.request(mode=data['mode']) if 'mode' in data else manual.request()
        except ValueError as exc:
            raise OperationError('extraction_busy' if str(exc)=='extraction_busy' else 'extraction_paused') from None
    if action in ('save', 'remove', 'sync') and prefs.pending_count():
        try:
            prefs.sync()
        except Exception:
            # A committed change stays valid locally. Its outbox is authoritative.
            if action == 'sync':
                raise OperationError('sync_failed') from None
    result = {'ok': True, 'owner': owner}
    if action != 'summary':
        rows = prefs.list_items() if prefs.DB.exists() else []
        result['items'] = [dict(id=row['id'], version=row['updated'], status=row['status'],
                                scope=row['scope'], text=row['text'], reason=row['reason'],
                                manual=row['manual'], localOnly=row['local_only'], score=row['score'],
                                projects=row['projects'], sync=row['sync']) for row in rows]
    result['summary'] = activity.snapshot()
    if owner in ('codex','dsh') and prefs.DB.exists():
        manual = importlib.import_module(prefs.__package__ + '.manual')
        result['summary']['extraction'] = manual.status()
    return result


def response():
    try:
        owner, location = sys.argv[1:]
        raw = sys.stdin.buffer.read(8193)
        if len(raw) > 8192:
            raise OperationError('invalid')
        data = json.loads(raw)
        prefs, activity = backend(owner, Path(location))
        return process(owner, prefs, activity, data)
    except OperationError as exc:
        code = exc.args[0]
    except sqlite3.Error:
        code = 'storage'
    except (ImportError, OSError, KeyError, AttributeError):
        code = 'unavailable'
    except (ValueError, TypeError):
        code = 'invalid'
    except Exception:
        code = 'internal'
    return {'ok': False, 'error': code}


if __name__ == '__main__':
    print(json.dumps(response(), ensure_ascii=False, separators=(',', ':')))
