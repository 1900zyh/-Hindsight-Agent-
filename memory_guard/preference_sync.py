"""Explicit sync of global preferences to one host-authorized client replica.

The host owns the destination, permission lookup and transport. Serialize calls
per replica. replace() must perform one synchronous, idempotent replacement of
this source's replica, including an empty snapshot, and return True only after
commit. It must not enqueue the payload or retry it independently. A transient
response can raise RetryableSyncError to request a fresh projection.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .privacy import PrivacyStore


class RetryableSyncError(Exception):
    """The host reports temporary unavailability or an uncertain receipt."""


@dataclass(frozen=True)
class PreferenceTarget:
    client: str
    authorized: Callable[[], bool]
    replace: Callable[[dict[str, str]], bool]


_MESSAGES = {
    'synced': '目标已确认替换这份全局偏好副本。',
    'denied': '仅可同步到当前客户端已授权的目标。',
    'source_unavailable': '无法核实本机偏好及撤回限制，已停止同步。',
    'unverified': '未收到有效的同步确认，目标状态待核验。',
}


def _report(status, attempts):
    # No preference keys, values, source identifiers or callback error details.
    message = _MESSAGES[status]
    if attempts and status in ('denied', 'source_unavailable'):
        message += '之前的请求可能已送达，目标状态待核验。'
    return dict(status=status, attempts=attempts, message=message,
                local_only='“仅本机”偏好不会通过此同步发送。若将偏好放入推理请求并发送给外部模型，'
                           '模型服务商可能看到这些内容。')


def _snapshot(store, client, private):
    db = store._db
    if db.in_transaction:
        raise RuntimeError('Sync needs an independent committed view')
    # preferences() reads several tables. Check restrictions in the same
    # committed view and release the read transaction before calling the host.
    with db:
        db.execute('BEGIN')
        if store.settings()['client'] != client:
            raise PermissionError('Client mismatch')
        active = store.preferences(for_sync=True)
        # Also exclude copies of local text embedded under another key, even
        # if the original is scoped to a project or activity.
        private.update(row[0] for row in db.execute('SELECT value FROM manual WHERE local_only<>0'))
        return {key: value for key, value in active.items()
                if not store._withdrawn(store._pref(key, ''))
                and not any(text in key or text in value for text in private)}


def sync_preferences(store: PrivacyStore, target: PreferenceTarget, *, retries: int = 1) -> dict:
    """Run one explicit sync. The caller may pass a read-only PrivacyStore."""
    if type(retries) is not int or retries < 0:
        raise ValueError('Expected a nonnegative retry count')
    attempts = 0
    # A withdrawal deletes the original row. Keep its text excluded from any
    # other keys throughout this invocation, without persisting a retry queue.
    private = set()
    while attempts <= retries:
        try:
            if target.client != store.client or target.authorized() is not True:
                return _report('denied', attempts)
        except Exception:
            return _report('denied', attempts)
        try:
            snapshot = _snapshot(store, target.client, private)
        except PermissionError:
            return _report('denied', attempts)
        except Exception:
            return _report('source_unavailable', attempts)
        attempts += 1
        try:
            confirmed = target.replace(snapshot)
        except (RetryableSyncError, TimeoutError, ConnectionError):
            continue
        except Exception:
            return _report('unverified', attempts)
        return _report('synced' if confirmed is True else 'unverified', attempts)
    return _report('unverified', attempts)
