"""Bounded, project-local recovery for async Hindsight retains on Windows."""
import base64
import contextlib
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.error import HTTPError
import uuid


TTL = 7 * 86400
MAX_REPLAYS = 3
MAX_RECORD_BYTES = 1024 * 1024  # Well above a sealed hook summary.
TRANSIENT = {408, 429, 500, 502, 503, 504}
CANCELED = {'cancelled', 'canceled'}
IN_PROGRESS = {'pending', 'processing', 'running', 'queued', 'deferred'}
JOB_STATES = IN_PROGRESS | CANCELED | {'completed', 'failed'}
ACK_STATES = IN_PROGRESS | {'accepted', 'submitted', 'completed'}
DOC = re.compile(r'codex-turn-[0-9a-f]{32}')


def _seal(body, bank, op):
    import win32crypt
    plain = json.dumps(body, ensure_ascii=False).encode('utf-8')
    bound_to = (bank + '/' + op).encode('ascii')
    sealed = win32crypt.CryptProtectData(plain, 'Codex Hindsight', bound_to, None, None, 1)
    return base64.b64encode(sealed).decode('ascii')


def _unseal(record, bank, op):
    import win32crypt
    sealed = base64.b64decode(record['sealed'], validate=True)
    entropy = (bank + '/' + op).encode('ascii')
    body = json.loads(win32crypt.CryptUnprotectData(sealed, entropy, None, None, 1)[1])
    item, = body['items']
    if (body['operation_id'] != op or body['async'] is not True or
            item['document_id'] != record['document'] or not DOC.fullmatch(item['document_id'])):
        raise ValueError('Unexpected queued document')
    return body


def _write(path, record):
    temp = path.with_suffix('.tmp')
    try:
        temp.write_bytes(json.dumps(record).encode('ascii'))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


@contextlib.contextmanager
def _claim(folder, op):
    # Nonblocking, per-operation byte locks. A killed hook releases its lock.
    # Contention defers checking this marker, never a different project's recall.
    folder.mkdir(exist_ok=True, parents=True)
    with (folder / '.lock').open('a+b') as handle:
        handle.seek(int(op[:7], 16))
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


class Delivery:
    def __init__(self, state: Path, bank, request, log):
        self.queue = state / 'outbox' / bank
        self.pending = state / 'pending' / bank
        self.bank = bank
        self.request = request
        self.log = log

    def _mark(self, op, fallback=None):
        # An existing outbox record is independently discoverable. A broken
        # marker directory must not disable its acknowledgement or recovery.
        try:
            self.pending.mkdir(parents=True, exist_ok=True)
            (self.pending / op).touch()
        except OSError as exc:
            self._event('tracking_error', op, error=type(exc).__name__)
            # Only rotate records with an independent, validated creation time.
            if fallback is not None:
                with contextlib.suppress(OSError):
                    os.utime(fallback)

    def _clear(self, op):
        with contextlib.suppress(NotADirectoryError):
            (self.queue / (op + '.json')).unlink(missing_ok=True)
        with contextlib.suppress(NotADirectoryError):
            (self.pending / op).unlink(missing_ok=True)

    def _event(self, name, op, **fields):
        self.log(name, self.bank, operation=op, **fields)

    def _expire(self, op, created):
        if time.time() - created <= TTL:
            return False
        self._event('tracking_expired', op)
        self._clear(op)
        return True

    def _accepted(self, response, op):
        return (isinstance(response, dict) and response.get('success') is True
                and response.get('bank_id') == self.bank and response.get('async') is True
                and type(response.get('items_count')) is int and response['items_count'] == 1
                and response.get('operation_id') == op)

    def _confirm(self, op, record):
        if record and record.pop('sealed', None):
            _write(self.queue / (op + '.json'), record)

    def _consistent_ack(self, op, response):
        # Check optional status only after validating the target and receipt.
        # The ordinary async endpoint returns success without any status.
        status = response.get('status')
        if status in ('cancelled', 'canceled'):
            self._event('operation_' + status, op)
            self._clear(op)
            return False
        if (response.get('error') or response.get('isError', False) is not False
                or (status is not None and (not isinstance(status, str) or status not in ACK_STATES))):
            self._mark(op)
            self._event('tracking_error', op, error='InvalidReceipt')
            return False
        return True

    def _ack(self, op, record, response):
        if not self._accepted(response, op):
            self._clear(op)
            self._event('submission_rejected', op)
            return
        if not self._consistent_ack(op, response):
            return
        self._confirm(op, record)
        self._mark(op)
        self._event('submitted', op)

    def prepare(self, item, op, locks):
        # Called before closing the turn. Keep a nonblocking operation claim
        # until the first send finishes, without keeping the global turn lock.
        body = {'items': [item], 'async': True, 'operation_id': op}
        try:
            if not locks.enter_context(_claim(self.queue, op)):
                self._event('tracking_error', op, error='Busy')
                return body, None
            record = {'created': time.time(), 'document': item['document_id'], 'replays': 0}
            try:
                record['sealed'] = _seal(body, self.bank, op)
            except Exception as exc:
                # Never downgrade the retry copy to plaintext.
                self._event('protection_error', op, error=type(exc).__name__)
            _write(self.queue / (op + '.json'), record)
            return body, record
        except OSError as exc:
            self._event('tracking_error', op, error=type(exc).__name__)
            return body, None

    def send(self, body, record):
        op = body['operation_id']
        for attempt in range(2):
            try:
                response = self.request(self.bank, 'memories', body, timeout=2.1)
            except (OSError, IncompleteRead, UnicodeDecodeError, json.JSONDecodeError) as exc:
                if isinstance(exc, HTTPError) and exc.code not in TRANSIENT:
                    self._clear(op)
                    self._event('submission_rejected', op, status=exc.code)
                    return
                if attempt:
                    self._event('submission_unknown', op, error=type(exc).__name__)
                    self._mark(op)
                    return
                self._event('retry', op, error=type(exc).__name__)
                time.sleep(0.15)
            else:
                self._ack(op, record, response)
                return

    def _retry(self, op, record, missing, allowed, deadline):
        # Consent may have changed while the status request was in flight.
        if not allowed() or self._expire(op, record['created']):
            return
        if record['replays'] >= MAX_REPLAYS:
            self._event('recovery_exhausted', op)
            self._clear(op)
            return
        data = _unseal(record, self.bank, op) if missing else {}
        if missing and (not allowed() or self._expire(op, record['created'])):
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0.12:
            return
        record['replays'] += 1
        _write(self.queue / (op + '.json'), record)
        path = 'memories' if missing else 'operations/' + op + '/retry'
        try:
            response = self.request(self.bank, path, data, timeout=min(0.8, remaining))
        except HTTPError as exc:
            if exc.code in TRANSIENT or (not missing and exc.code == 409):
                raise
            self._event('recovery_rejected', op, status=exc.code)
            self._clear(op)
            return
        if missing:
            self._ack(op, record, response)
            return
        if (not isinstance(response, dict) or response.get('operation_id') != op
                or response.get('bank_id', self.bank) != self.bank):
            self._event('tracking_error', op, error='InvalidRetryReceipt')
            return
        if not self._consistent_ack(op, response):
            return
        if response.get('success') is not True:
            self._event('tracking_error', op, error='InvalidRetryReceipt')
            return
        self._event('operation_retried', op)

    def _process(self, op, allowed, deadline):
        path = self.queue / (op + '.json')
        marker = self.pending / op
        if path.is_file():
            # Rotate an unreadable slot as well. Never let damaged queue files
            # monopolize both checks, or extend the lifetime of their payload.
            try:
                with path.open('rb') as source:
                    raw = source.read(MAX_RECORD_BYTES + 1)
                if len(raw) > MAX_RECORD_BYTES:
                    raise ValueError('Oversized record')
                record = json.loads(raw)
                created = record['created']
                if (type(created) not in (int, float) or not 0 < created <= time.time() + TTL
                        or type(record['replays']) is not int or record['replays'] < 0
                        or not DOC.fullmatch(record['document'])):
                    raise ValueError('Invalid record')
            except (TypeError, ValueError, KeyError, OSError, RecursionError):
                if not self._expire(op, path.stat().st_mtime):
                    self._mark(op)
                    self._event('tracking_error', op, error='InvalidQueue')
                return
        elif marker.is_file():
            record = None  # A marker from an older hook is read-only.
            info = marker.stat()
            created = getattr(info, 'st_birthtime', info.st_ctime)
        else:
            return
        if self._expire(op, created):
            return
        self._mark(op, fallback=path if record else None)
        if not allowed() or time.monotonic() + 0.55 > deadline:
            return
        receipt = self.request(self.bank, 'operations/' + op, timeout=0.55)
        # Validate the complete reply before dropping a sealed copy or retrying.
        # A missing operation cannot simultaneously report existing child jobs.
        if not isinstance(receipt, dict):
            self._event('tracking_error', op, error='InvalidReceipt')
            return
        status = receipt.get('status')
        meta = receipt.get('result_metadata')
        meta = {} if meta is None else meta
        children = receipt.get('child_operations')
        children = [] if children is None else children
        kind = receipt.get('operation_type')
        missing = status == 'not_found'
        if (receipt.get('operation_id') != op or receipt.get('bank_id', self.bank) != self.bank
                or not isinstance(status, str) or (not missing and status not in JOB_STATES)
                or (kind != 'batch_retain' and not (missing and kind is None))
                or not isinstance(meta, dict) or not isinstance(children, list)
                or (missing and (children or any(meta.values())))
                or any(not isinstance(child, dict) or not isinstance(child.get('status'), str)
                       or child['status'] not in JOB_STATES or child.get('bank_id', self.bank) != self.bank
                       for child in children)
                or (record and meta.get('document_id') not in (None, record['document']))):
            self._event('tracking_error', op, error='InvalidReceipt')
            return
        child_states = {child['status'] for child in children}
        cancelled = bool(child_states & CANCELED)
        # A later poll may omit the child list. Never revive a cancelled job
        # on a subsequent failed/not_found result, even across hook processes.
        if (record and cancelled and status not in CANCELED and status != 'failed'
                and not record.get('cancelled_child')):
            record['cancelled_child'] = True
            _write(path, record)
        cancelled = cancelled or bool(record and record.get('cancelled_child'))
        if ((status == 'completed' and (receipt.get('success', True) is not True or child_states - {'completed'}))
                or (status == 'failed' and not cancelled and child_states & IN_PROGRESS)):
            self._event('tracking_error', op, error='InvalidReceipt')
            return
        if not missing:
            self._confirm(op, record)
        if record and not cancelled and ((missing and record.get('sealed')) or status == 'failed'):
            if deadline - time.monotonic() > 0.12:
                self._retry(op, record, missing, allowed, deadline)
            return
        if status in {'completed', 'failed', 'not_found', *CANCELED}:
            if status == 'completed' and (meta.get('extraction_errors_count') or meta.get('unit_ids_count') == 0):
                self._event('extraction_warning', op)
            self._event('operation_' + status, op)
            self._clear(op)

    def check(self, allowed, deadline):
        # Rotate by marker mtime. At most two checks within the prompt hook budget.
        deadline = min(deadline, time.monotonic() + 1.65)
        if time.monotonic() + 0.55 > deadline:
            return
        for temp in self.queue.glob('*.tmp'):
            with contextlib.suppress(ValueError, OSError):
                if str(uuid.UUID(temp.stem)) == temp.stem and time.time() - temp.stat().st_mtime > TTL:
                    temp.unlink(missing_ok=True)
        age = {}
        for paths in (self.queue.glob('*.json'), self.pending.glob('????????-????-????-????-????????????')):
            with contextlib.suppress(OSError):
                for path in paths:
                    # One unreadable file or concurrent removal is local to this slot.
                    with contextlib.suppress(OSError):
                        info = path.stat()
                        if stat.S_ISREG(info.st_mode):
                            age[path.stem] = info.st_mtime
        checked = 0
        for op in sorted(age, key=age.get):
            if checked >= 2 or time.monotonic() + 0.55 > deadline:
                break
            try:
                if str(uuid.UUID(op)) != op:
                    continue
                with _claim(self.queue, op) as acquired:
                    if acquired:
                        checked += 1
                        self._process(op, allowed, deadline)
            except (ValueError, FileNotFoundError) as exc:
                self.log('tracking_error', self.bank, error=type(exc).__name__)
            except Exception as exc:
                self.log('tracking_error', self.bank, error=type(exc).__name__, status=getattr(exc, 'code', None))
