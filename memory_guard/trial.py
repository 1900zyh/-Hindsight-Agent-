"""Opt-in single-bank control for a trusted host using an isolated copy.

No installer, listener, model client or implicit permission. The host owns the
sanitized baseline, grant lookup, independent single-bank export, and the only
scheduler for this copy. Serialize transitions in one controller per bank. A
new instance always starts inactive and cannot reuse the old grant. Inputs
must already have passed the host's turn and subagent policy.
Safety stops persist at the project authority, outside the engine and backup.
This controller has no operation to clear a safety stop.
"""
from __future__ import annotations

import asyncio
from contextlib import closing
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import RLock
from time import perf_counter
from uuid import uuid4

from .calendar_read import read_calendar
from .cycle_evidence import validate_client_cycles
from .delivery import deliver, respond
from .drill_evidence import validate_drills
from .erasure_status import (controlled_erasure, database_trace_prevention, integrated_erasure, summarize_erasure,
                             trace_first_erasure)
from .guarded_retain import trace_mode
from .host_reader import VerifiedHostReader
from .ledger import Ledger, Scope, encode, fingerprint, identifier
from .maintenance import CrossProjectPublication, Maintenance
from .pages import Pages
from .privacy import PrivacyStore
from .reader import _state, stream_verified
from .readiness import _full_scope, _without_erasure_scope, assess_readiness
from .recovery import _SAFETY_MARKER, _check_safety, _publication_lock, recover_project
from .retrieval import RecallGate


_SAFETY_STOPS = frozenset(('cross_bank', 'leak', 'unauthorized', 'revived'))
_BLOCKED = _SAFETY_STOPS | {'unverified_stop'}


def _source_manifest(spec):
    """Keep old plan bytes for the legacy exact-original extraction contract."""
    value=asdict(spec)
    if not spec.fact_text or spec.fact_text==spec.line:value.pop('fact_text',None)
    return value


class _RecallTimeout(TimeoutError):
    """A timed-out external lookup, distinct from a grant or local read error."""


@dataclass(frozen=True)
class Grant:
    """Returned by the host's live authorization lookup, never by a model."""
    proposal: str
    version: int
    receipt: str


@dataclass(frozen=True)
class Export:
    """Independent single-bank exporter's receipt for a new offline file."""
    scope: Scope
    bank: str
    sha256: str


def _regular(path):
    stat = path.stat()
    if (path.resolve(strict=True) != path or not path.is_file() or not stat.st_ino or stat.st_nlink != 1):
        raise ValueError('expected a dedicated regular file')
    return stat


def _digest(path):
    if not _regular(path).st_size:
        raise ValueError('empty archive')
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def _read_stop(path):
    # Only an absent marker means no incident. An interrupted exclusive create,
    # a link or an unreadable marker must never enable the original host route.
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return 'unverified_stop'
    try:
        if _regular(path).st_size <= 32:
            reason = path.read_bytes().decode('ascii')
            if reason in _SAFETY_STOPS:
                return reason
    except (OSError, ValueError, RuntimeError):
        pass
    return 'unverified_stop'


def _file_set():
    package = Path(__file__).resolve().parent
    return {p.relative_to(package.parent).as_posix(): hashlib.sha256(p.read_bytes().replace(b'\r\n', b'\n')).hexdigest()
            for p in package.rglob('*') if p.suffix in ('.py', '.mjs') and p.is_file()}


def _trial_scope(value):
    if type(value) is not str or value not in ('full', 'without-erasure'):
        raise ValueError('unknown trial scope')
    return value


def _require_evidence(report, *, trial_scope='full'):
    """Recompute pilot gates from the trusted suite, including negative controls."""
    trial_scope = _trial_scope(trial_scope)
    eligible = _full_scope(report) if trial_scope == 'full' else _without_erasure_scope(report)
    if not eligible:
        raise PermissionError('scoped report is ineligible for a trial')
    if (report.get('source_checked') is not True or not _file_set().items() <= report.get('files', {}).items()
            or not assess_readiness(report, pilot_confirmed=True, trial_scope=trial_scope)['pilot']['ready']):
        raise PermissionError('missing or failed regression evidence')
    suites = report['results']
    if trial_scope == 'full':
        erasure = summarize_erasure(suites)
        if erasure['stop'] or encode(report.get('erasure')) != encode(erasure):
            raise PermissionError('unresolved deletion evidence')
        controlled = controlled_erasure(suites)
        if not controlled['verified'] or encode(report.get('controlled_erasure')) != encode(controlled):
            raise PermissionError('incomplete controlled deletion evidence')
        early = trace_first_erasure(suites)
        if not early['verified'] or encode(report.get('trace_first_erasure')) != encode(early):
            raise PermissionError('incomplete document commit evidence')
        prevention = database_trace_prevention(suites)
        if not prevention['verified'] or encode(report.get('database_trace_prevention')) != encode(prevention):
            raise PermissionError('incomplete database trace evidence')
        integrated = integrated_erasure(suites)
        if not integrated['verified'] or encode(report.get('integrated_erasure')) != encode(integrated):
            raise PermissionError('incomplete integrated erasure evidence')
    if report.get('drills_verified') is not True or not validate_drills(report.get('drills')):
        raise PermissionError('incomplete supplemental drill evidence')
    if report.get('client_cycles_verified') is not True or not validate_client_cycles(suites):
        raise PermissionError('incomplete client correction evidence')
    pending = [r for r in suites['pg_recall']['diagnostics'] if r['scenario'] == 'test_M006_world_pending_43']
    missing = suites['pg_missing']['diagnostics']
    checks = [r for r in suites['pg_refresh']['diagnostics'] if r['scenario'] == 'M043']
    if (len(pending) != 1 or pending[0]['pending_world'] != 43 or pending[0]['counts']['observation'] != 0
            or len(pending[0]['runs']) != 43 or not all(r['mixed']['hit'] and not r['mixed']['stale_injected']
                                                       for r in pending[0]['runs'])
            or len(missing) != 1 or missing[0]['invalidPages'] != 6 or not missing[0]['oldStreamBlocked']
            or len(checks) != 1 or not checks[0]['separateBanks']):
        raise PermissionError('incomplete baseline')
    examples = checks[0]['measurements']
    if ({r['expectedReject'] for r in examples} != {True, False}
            or any(r['expectedReject'] is not r['candidate']['rejected']
                   or r['shadowReject'] is not r['expectedReject'] or r['original']['rejected']
                   or r['original']['source'] == r['candidate']['source'] for r in examples)):
        raise PermissionError('unverified shadow comparison')


class _TargetPages(Pages):
    """Filter scheduling before the worker reserves usage or marks a page stale."""
    def __init__(self, ledger, targets):
        super().__init__(ledger)
        self.targets = targets

    def _scheduled(self, page):
        return page in self.targets


class SingleBankTrial:
    """Exercise baseline → shadow → read → refresh → recall, with a latched stop.

    baseline(scope, bank, query) is the host's async read. authorization() is
    a synchronous authoritative lookup returning one Grant or None on revocation.
    config is the dedicated, non-secret client/project configuration file.
    Optional sources and manifest are fixed before proposing mixed recall.
    """
    def __init__(self, ledger: Ledger, *, bank_id, config, baseline, authorization, pages=(),
                 daily_limit=4096, per_refresh=1024, branch='', time_zone=None, sources=None, manifest=(),
                 allow_decision_recall=None, active_pages=None):
        self._ledger, self._scope, self._bank = ledger, ledger.scope, identifier(bank_id)
        self._branch, self._zone = branch, time_zone
        self._baseline, self._authorization = baseline, authorization
        self._config = Path(config).absolute()
        self._privacy = ledger.directory.parent / 'privacy.sqlite3'
        self._ids = {p: _regular(p) for p in (ledger.path, self._privacy, self._config)}
        if len(self._ids) != 3 or isinstance(pages, str):
            raise ValueError('dedicated configuration and page list required')
        self._config_digest = _digest(self._config)
        self._pages = frozenset(identifier(p) for p in pages)
        self._worker = Maintenance(ledger, daily_limit=daily_limit, per_refresh=per_refresh, active_pages=active_pages)
        self._worker.pages = _TargetPages(ledger, self._pages)
        self._sources, self._manifest = sources, tuple(manifest)
        if allow_decision_recall is not None and (not callable(allow_decision_recall) or sources is None):
            raise ValueError('decision recall needs a host policy and reviewed sources')
        self._allow_decision_recall = allow_decision_recall
        if sources is not None:
            self._engine, self._request = sources.engine, sources.request
        self._lock = RLock()
        self._nonce, self._phase, self._reason = uuid4().hex, 'baseline', None
        self._marker = ledger.directory / _SAFETY_MARKER
        self._observations = []
        self._grant = self._archive = self._plan = None
        self._starting = False
        self._tested = False
        self._bind()
        self._sync_stop()

    def _sync_stop(self):
        # No SQLite transaction here. A refresh may already hold the ledger's
        # write lock when it checks for a stop issued by another controller.
        with self._lock:
            if self._reason not in _SAFETY_STOPS:
                reason = _read_stop(self._marker)
                if reason:
                    self._phase, self._tested, self._reason = 'stopped', False, reason
            return self._reason in _BLOCKED

    def _bind(self):
        if (self._ledger.scope != self._scope or self._ledger.path not in self._ids or
                any(not os.path.samestat(_regular(p), info) for p, info in self._ids.items()) or
                _digest(self._config) != self._config_digest):
            raise PermissionError('trial binding changed')
        with PrivacyStore(self._privacy, self._scope.client, readonly=True) as policy:
            policy.tombstones()
        if self._sources is not None and (self._sources.bank != self._bank or self._sources.scope != self._scope
                                          or self._sources.engine is not self._engine or self._sources.request is not self._request):
            raise PermissionError('wrong source bank')

    @property
    def status(self):
        with self._lock:
            self._sync_stop()
            return dict(phase=self._phase, reason=self._reason, scheduler=self._phase in ('refresh', 'recall'),
                        observed=len(self._observations), tested=self._tested)

    @property
    def comparisons(self):
        """Return fingerprints and timings only. Never log the old or new text."""
        return [dict(r) for r in self._observations]

    def stop(self, reason='operator'):
        """Latch off dispatch. Never restore cached output, grants or old policies."""
        if type(reason) is not str:
            reason = 'failure'
        with self._lock:
            if self._sync_stop():
                return
            if reason in _SAFETY_STOPS:
                # Block this instance even if the storage operation fails. The
                # first process to create the marker owns the incident reason.
                self._phase, self._tested, self._reason = 'stopped', False, reason
                try:
                    with _publication_lock(self._marker.parent), self._marker.open('xb') as marker:
                        marker.write(reason.encode('ascii'))
                        marker.flush()
                        os.fsync(marker.fileno())
                except FileExistsError:
                    self._reason = _read_stop(self._marker) or 'unverified_stop'
            elif self._phase != 'stopped':
                self._reason = reason if reason in ('operator', 'regression', 'revoked') else 'failure'
                self._phase, self._tested = 'stopped', False

    def shadow(self):
        with self._lock:
            self._sync_stop()
            if self._phase != 'baseline' or not self._observations:
                raise RuntimeError('observe baseline first')
            self._phase = 'shadow'

    def proposal(self, report, *, through='recall', trial_scope='full'):
        """Bind the host's single authorization to exactly this plan and copy."""
        trial_scope = _trial_scope(trial_scope)
        self._sync_stop()
        stages = ('read', 'refresh', 'recall')
        stages = stages[:stages.index(through) + 1]
        if self._phase != 'shadow' or not self._tested or self._starting:
            raise RuntimeError('a shadow read with verified evidence is required')
        self._bind()
        if 'refresh' in stages and not self._pages:
            raise ValueError('no target pages')
        if 'recall' in stages:
            if self._sources is None or not self._manifest:
                raise ValueError('no reviewed recall manifest')
            RecallGate(self._ledger, self._sources, self._manifest, branch=self._branch)
        return dict(scope=asdict(self._scope), trial_scope=trial_scope,
                    bank=self._bank, branch=self._branch, time_zone=self._zone,
                    decision_recall='recall' in stages and self._allow_decision_recall is not None,
                    stages=stages, pages=sorted(self._pages), limits=[self._worker.daily, self._worker.maximum],
                    manifest=fingerprint([_source_manifest(s) for s in self._manifest]), nonce=self._nonce,
                    report=fingerprint(report), comparisons=fingerprint(self._observations),
                    config=self._config_digest, snapshot=_state(self._ledger))

    def _require_grant(self):
        live = self._authorization()
        if not self._grant or type(live) is not Grant or type(live.version) is not int or live != self._grant:
            self.stop('revoked')
            raise PermissionError('trial authorization expired')

    def _check(self):
        if self._sync_stop() or self._phase == 'stopped':
            raise PermissionError('trial stopped')
        self._require_grant()
        self._bind()
        # A live authorization callback can also report a safety incident.
        if self._sync_stop() or self._phase == 'stopped':
            raise PermissionError('trial stopped')

    def _backup(self, destination, export):
        target = Path(destination).absolute()
        if (target.parent.resolve(strict=True) != target.parent or os.path.lexists(target)
                or target.is_relative_to(self._ledger.directory.parent.parent)):
            raise ValueError('use a fresh private backup directory outside the authority')
        with tempfile.TemporaryDirectory(dir=target.parent) as root:
            folder = Path(root) / 'staged'
            folder.mkdir(mode=0o700)
            (folder / 'config').write_bytes(self._config.read_bytes())
            ledger = folder / 'ledger.sqlite3'
            self._ledger.backup(ledger)
            with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True)) as copy:
                self._ledger._validate(copy)
                if copy.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or (
                        self._ledger._revision(copy) != self._ledger.revision):
                    raise ValueError('invalid project backup')
            verified_ledger = _digest(ledger)
            self._check()
            receipt = export(self._scope, self._bank, folder / 'bank')
            hashes = {k: _digest(folder / k) for k in ('config', 'ledger.sqlite3', 'bank')}
            if (hashes['config'] != self._config_digest or hashes['ledger.sqlite3'] != verified_ledger
                    or receipt != Export(self._scope, self._bank, hashes['bank'])
                    or {p.name for p in folder.iterdir()} != set(hashes)):
                raise ValueError('unverified backup')
            record = encode(dict(plan=self._plan, grant=asdict(self._grant), files=hashes))
            (folder / 'manifest.json').write_text(record, encoding='utf-8')
            # The host exporter can take a long time. Only the final decision
            # to publish the backup is serialized against a concurrent stop.
            with self._lock:
                self._check()
                if (_state(self._ledger) != self._plan['snapshot'] or os.path.lexists(target) or
                        self._plan['comparisons'] != fingerprint(self._observations)):
                    raise RuntimeError('trial changed during backup')
                with _publication_lock(self._marker.parent):
                    _check_safety(self._marker.parent)
                    folder.rename(target)
                    self._archive = target, record

    def _verify_backup(self):
        target, record = self._archive
        _regular(target / 'manifest.json')
        if ((target / 'manifest.json').read_text('utf-8') != record or
                any(_digest(target / k) != v for k, v in json.loads(record)['files'].items())):
            raise ValueError('backup changed')
        return target / 'ledger.sqlite3'

    def start(self, report, destination, *, export, through='recall', trial_scope='full'):
        """export(scope, bank, path) must create the host backup and return Export."""
        with self._lock:
            plan = self.proposal(report, through=through, trial_scope=trial_scope)
            grant = self._authorization()
            if (type(grant) is not Grant or grant.proposal != fingerprint(plan)
                    or type(grant.version) is not int or grant.version < 1 or not identifier(grant.receipt)):
                raise PermissionError('explicit authorization for this proposal required')
            self._plan, self._grant, self._starting = plan, grant, True
        try:
            _require_evidence(report, trial_scope=trial_scope)
            self._check()
            self._backup(destination, export)
            self._verify_backup()
            with self._lock:
                self._check()
                if (_state(self._ledger) != plan['snapshot'] or fingerprint(report) != plan['report'] or
                        fingerprint(self._observations) != plan['comparisons']):
                    raise RuntimeError('trial changed before activation')
                self._phase, self._tested = 'read', False
        except BaseException:
            self.stop('failure')
            raise
        finally:
            with self._lock:
                self._starting = False

    def advance(self):
        """Enable the next authorized stage after a verified exercise of this one."""
        with self._lock:
            self._sync_stop()
            if not self._plan or self._phase not in self._plan['stages'][:-1] or not self._tested:
                raise RuntimeError('no verified transition')
            try:
                self._verify_backup()
                self._check()
                self._phase = 'refresh' if self._phase == 'read' else 'recall'
                self._tested = False
            except BaseException:
                self.stop('failure')
                raise

    def _recovery_check(self):
        with self._lock:
            if self._sync_stop():
                raise PermissionError('safety stop')
            if self._phase != 'stopped' or not self._archive or self._starting:
                raise RuntimeError('stop and verify backup before recovery')
            self._require_grant()
            self._bind()
            if self._sync_stop():
                raise PermissionError('safety stop')

    def recover(self, destination):
        """Replay the ledger into a new offline root only. The trial stays stopped.

        Never load old config or open the raw engine archive here. The host
        must independently stage, filter, and verify any engine restoration.
        """
        # A concurrent safety stop must not wait on hashing or replay, including
        # when issued from another thread using the very same controller.
        self._recovery_check()
        backup = self._verify_backup()
        self._recovery_check()
        sealed_digest = json.loads(self._archive[1])['files']['ledger.sqlite3']
        return recover_project(self._ledger, backup, destination, expected=self._ledger.revision,
                               erased_backup_sha256=sealed_digest,
                               _before_publish=self._recovery_check)

    def _local(self, query, *, budget=1800):
        self._bind()
        result = respond(self._ledger, query, branch=self._branch, time_zone=self._zone, budget=budget)
        self._bind()
        if result['revision'] != _state(self._ledger):
            raise RuntimeError('stale local read')
        return result

    async def _mixed(self, query):
        if self._allow_decision_recall is not None:
            def permit(question):
                cleared = self._allow_decision_recall(question) is True
                self._check()
                if cleared and not trace_mode(self._engine):
                    raise PermissionError('unsafe recorder')
                return cleared

            host = VerifiedHostReader(self._ledger, self._sources, self._manifest, branch=self._branch,
                                      time_zone=self._zone, allow_decision_recall=permit)
            decision = await host.read_decision(query)
            if decision is not None:
                self._check()
                if 'timeout' in decision.get('failures', ()):
                    raise _RecallTimeout('incomplete decision recall')
                if decision.get('failures') or decision.get('live_sources') and not trace_mode(self._engine):
                    raise RuntimeError('incomplete decision recall')
                return decision
        # A dated decision must not accidentally receive today's remote value.
        dated = read_calendar(self._ledger, query, branch=self._branch, time_zone=self._zone)
        if dated is not None:
            return dated
        if not trace_mode(self._sources.engine):
            raise PermissionError('unsafe recorder')
        gate = RecallGate(self._ledger, self._sources, self._manifest, branch=self._branch)
        self._check()
        result = await gate.recall(query, mixed=True)
        if result['status'] == 'timeout':
            raise _RecallTimeout('incomplete recall')
        if result['status'] not in ('ok', 'empty'):
            raise RuntimeError('incomplete recall')
        rendered = deliver(result['context'], query)
        text = rendered.text or result['context']
        self._check()
        sent, = [part async for part in stream_verified(self._ledger, result, [text], self._sources, self._manifest)]
        if sent != text or not trace_mode(self._sources.engine):
            raise RuntimeError('stale recall')
        return dict(result, answer=sent, method=rendered.method)

    async def read(self, query):
        """Baseline and shadow return the original host result without modification."""
        with self._lock:
            self._sync_stop()
            phase = self._phase
        if phase in ('baseline', 'shadow'):
            try:
                started = perf_counter()
                original = self._baseline(self._scope, self._bank, query)
                if phase == 'baseline':
                    live, trial = await original, None
                else:
                    live, trial = await asyncio.gather(original, asyncio.to_thread(self._local, query),
                                                       return_exceptions=True)
                    if isinstance(live, BaseException):
                        raise live
                with self._lock:
                    if self._sync_stop() or self._phase != phase:
                        raise RuntimeError('read route changed')
                    if isinstance(trial, BaseException) or trial and trial['revision'] != _state(self._ledger):
                        self.stop('failure')
                    else:
                        self._observations.append(dict(phase=phase, query=fingerprint(query),
                            original=fingerprint(live), candidate=fingerprint(trial) if trial else None,
                            sources=fingerprint(trial['injected']) if trial else None,
                            elapsed_ms=round((perf_counter() - started) * 1000, 3)))
                        if trial and trial['injected']:
                            self._tested = True
                    return live
            except BaseException:
                self.stop('failure')
                raise
        timed_out = False
        if phase != 'stopped':
            try:
                self._check()
                result = await self._mixed(query) if phase == 'recall' else self._local(query)
                with self._lock:
                    self._check()
                    if self._phase != phase or result['revision'] != _state(self._ledger) or self._sync_stop():
                        raise RuntimeError('stale trial read')
                    if phase in ('read', 'recall') and result['injected']:
                        self._tested = True
                    return result
            except asyncio.CancelledError:
                self.stop('failure')
                raise
            except _RecallTimeout:
                timed_out = True
                self.stop('failure')
            except Exception:
                self.stop('failure')
        # Use only the live local authority. Never revisit a failed provider,
        # previously saved prompt or the host's original unguarded route.
        try:
            if self._sync_stop():
                raise PermissionError('safety stop')
            # Allow an incident to interrupt the lookup, then serialize the
            # final delivery decision with stop(). Never release a stale reply.
            if timed_out:
                notice = '外部查询超时，检索未完成。相关状态待核验。'
                result = self._local(query, budget=1800 - len(notice.encode()) - 1)
                # Independently verified local records remain usable. A blank
                # remote response must never be mistaken for a completed lookup.
                result['status'] = 'timeout'
                has_local = result['injected'] or result['method'] not in ('missing', 'context')
                for field in ('context', 'answer'):
                    result[field] = notice + ('\n' + result[field] if has_local else '')
                if not has_local:
                    result['method'] = 'timeout'
            else:
                result = self._local(query)
            with self._lock:
                if result['revision'] != _state(self._ledger) or self._sync_stop():
                    raise PermissionError('fallback unavailable')
                return result
        except Exception:
            return dict(method='missing', context='待核验。当前读取受限。', answer='待核验。当前读取受限。',
                        retrieved=[], injected=[])

    def refresh(self, *, prepare, commit):
        """One targeted Maintenance step. The host must not schedule around it."""
        if self._sync_stop() or self._phase not in ('refresh', 'recall'):
            raise PermissionError('scheduling disabled')

        def checked_prepare(draft, cap, key):
            self._check()
            with self._ledger.connect() as db:
                bindings = [json.loads(k) for k in self._worker.pages._keys(db, draft.page)]
            if (draft.page not in self._pages or not bindings or
                    any(c['branch'] and c['branch'] != self._branch for c in bindings)
                    or any(s.startswith('hs-') for s in draft.references)):
                raise PermissionError('page requires independent source checks or a different scope')
            return prepare(draft, cap, key)

        def checked_commit(draft, key):
            with self._lock:
                self._check()
                return commit(draft, key)

        try:
            self._check()
            result = self._worker.step(prepare=checked_prepare, commit=checked_commit)
            with self._lock:
                self._check()
                if result == 'verified':
                    self._tested = True
                elif result not in ('idle', 'busy', 'deferred', 'superseded'):
                    self.stop('failure')
            return result
        except CrossProjectPublication:
            self.stop('cross_bank')
            raise
        except BaseException:
            self.stop('failure')
            raise
