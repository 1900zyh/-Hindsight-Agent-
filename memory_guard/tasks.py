"""Project-scoped checkpoints and host-side action guards. Python 3.11, SQLite.

The host supplies stable client/project IDs and already-filtered technical fields.
Only the host may set allowed_actions or attest live replies, probes and receipts.
No prompt, process command or executable is read from a checkpoint. resume() is
read-only. Only execute_once() calls a host callback, with an idempotency key.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from subprocess import TimeoutExpired


_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_events (
    scope TEXT, task TEXT, event TEXT, base INTEGER, revision INTEGER,
    session TEXT, patch TEXT, snapshot TEXT, conflicts TEXT, recorded REAL,
    PRIMARY KEY(scope,event), UNIQUE(scope,task,revision)
);
CREATE TABLE IF NOT EXISTS task_origins (
    scope TEXT, task TEXT, event TEXT, ref TEXT, PRIMARY KEY(scope,event)
);
CREATE INDEX IF NOT EXISTS task_refs ON task_origins(scope,task,ref);
CREATE TABLE IF NOT EXISTS task_leases (
    scope TEXT, task TEXT, owner TEXT, token TEXT, expires REAL,
    PRIMARY KEY(scope,task)
);
CREATE TABLE IF NOT EXISTS task_plans (
    version INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT, task TEXT, action TEXT, revision INTEGER, session TEXT, turn TEXT,
    item TEXT, state TEXT, source TEXT, revoked_by TEXT
);
CREATE INDEX IF NOT EXISTS task_actions ON task_plans(scope,task,action,state);
CREATE UNIQUE INDEX IF NOT EXISTS task_replies ON task_plans(scope,source);
CREATE TABLE IF NOT EXISTS task_receipts (
    scope TEXT, operation TEXT, task TEXT, action TEXT, version INTEGER,
    state TEXT, evidence TEXT, PRIMARY KEY(scope,operation), UNIQUE(scope,version)
);
CREATE TABLE IF NOT EXISTS task_experiences (
    id INTEGER PRIMARY KEY, scope TEXT, issue TEXT, component TEXT, version TEXT,
    environment TEXT, direction TEXT, attempt TEXT, result TEXT, verification TEXT,
    evidence TEXT, origin TEXT, invalid_when TEXT
);
CREATE INDEX IF NOT EXISTS task_issues ON task_experiences(scope,issue);
"""
_FIELDS = frozenset('title goal scope phase progress next_step constraints evidence '
                    'authorization_source environment status allowed_actions risk run '
                    'test deployment branch'.split())
_STATES = ('active', 'paused', 'planned', 'completed')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _check(*values):
    if any(not isinstance(v, str) or not v.strip() or not v.isprintable() or len(v) > 512 for v in values):
        raise ValueError('expected nonempty identifiers or evidence references')


def _snapshot(row):
    if row is not None:
        data = json.loads(row['snapshot']) if row['snapshot'] else None
        if not isinstance(data, dict) or data.get('status') not in _STATES:
            raise sqlite3.DatabaseError('invalid checkpoint')
        return dict(data, task_id=row['task'], revision=row['revision'], recorded_at=row['recorded'])


def _excluded(db, scope, task):
    # Each snapshot inherits the earlier patches. Never drop a constraint or
    # silently fall back to an older revision when a source becomes unavailable.
    return db.execute('''SELECT 1 FROM task_origins WHERE scope=? AND task=?
        AND excluded(ref) LIMIT 1''', (scope, task)).fetchone() is not None


def _current(db, scope, task):
    if _excluded(db, scope, task):
        return None
    return _snapshot(db.execute('''SELECT * FROM task_events WHERE scope=? AND task=?
        AND revision IS NOT NULL ORDER BY revision DESC LIMIT 1''', (scope, task)).fetchone())


def _lease(db, scope, task):
    return db.execute('SELECT * FROM task_leases WHERE scope=? AND task=? AND expires>?',
                      (scope, task, time.time())).fetchone()


def _uncertain(db, scope, task, action):
    return db.execute('''SELECT 1 FROM task_receipts WHERE scope=? AND task=?
        AND action=? AND state='unknown' ''', (scope, task, action)).fetchone() is not None


def _environment(task):
    saved = dict(task.get('environment', {}))
    if task.get('branch'):
        saved['branch'] = task['branch']
    elif not saved.get('branch'):
        saved.pop('branch', None)
    return saved


def _summary(task):
    # The reader falls back to an explicit full-checkpoint warning if these do
    # not fit. A partial constraint or evidence identifier is unsafe to quote.
    required = ('scope', 'constraints', 'risk', 'evidence', 'authorization_source')
    result = {key: task[key] for key in required if task.get(key)}
    for key, size in (('title', 50), ('phase', 30), ('goal', 85), ('progress', 70), ('next_step', 70)):
        if task.get(key):
            value = str(task[key])
            result[key] = value if len(value) <= size else value[:size - 1] + '…'
    result.update(task_id=task['task_id'], revision=task['revision'])
    branch = task.get('branch') or task.get('environment', {}).get('branch')
    if branch:
        result['branch'] = branch
    return result


_FIELD = r'(?:阶段|进度|目标|任务号|任务编号|下一步|范围|限制|约束|证据编号|依据编号|修订号|来源编号)'
_REQUEST = re.compile(r'[，,。\s]*(?:只|仅)(?:填|答|写|返回|输出|给出)' + _FIELD + r'$')
_QUESTION = re.compile(r'[，,。\s]*(?:目前|现在|当前)?的?' + _FIELD + r'(?:[、和与及]' + _FIELD + r')*'
                       r'(?:分别)?(?:是什么|是啥|如何|怎样|怎么样|呢)?$')
_NUMBER = re.compile(r'[a-z][a-z0-9_]*-[0-9]+[a-z0-9_-]*', re.I)


def _matching_tasks(tasks, query):
    # Strip only recognized leading/trailing requests. Words in the middle of
    # a task title or ID are significant, as are unknown qualifiers.
    raw = query.strip().rstrip('？?。！!').strip()
    exact = [t for t in tasks if t['task_id'] == raw]
    if exact:
        return exact
    text = re.sub(r'^(?:(?:continue|resume)\s+|(?:请)?(?:继续|恢复|接着做)\s*)', '', raw, flags=re.I)
    # Only an otherwise empty continuation can precede a second sentence.
    # Do not discard a different identifier or requested action in the lead.
    text = re.sub(r'^(?:之前|上次)(?:的)?(?:事|任务|工作)[。，,]\s*', '', text)
    text = re.sub(r'^(?:上次|上个)(?:的)?\s*', '', text)
    phrase = _QUESTION.sub('', _REQUEST.sub('', text).strip().rstrip('。？?!！')).strip()
    phrase = re.sub(r'^(?:任务|检查点)\s*(?=[a-z0-9])', '', phrase, flags=re.I)
    phrase = re.sub(r'(?:任务|工作|检查点)$', '', phrase.removesuffix('的').strip()).strip()
    if phrase.casefold() in ('', 'continue', 'resume', '正在做什么', '现在在做什么', '在忙什么', '按原限制做'):
        return tasks
    # Resolve the ID before eligibility checks. A missing ID must not match
    # a different task that merely mentions it in its goal or scope.
    exact = [t for t in tasks if t['task_id'] == phrase]
    if not exact:
        exact = [t for t in tasks if t['task_id'].casefold() == phrase.casefold()]
    if exact or _NUMBER.search(phrase):
        return exact
    term = re.escape(phrase)
    if re.match(r'[a-z0-9]', phrase, re.I):
        term = r'(?<![a-z0-9])' + term
    if re.search(r'[a-z0-9]$', phrase, re.I):
        term += r'(?![a-z0-9])'
    return [t for t in tasks if any(re.search(term, t.get(k, ''), re.I) for k in ('title', 'goal', 'scope'))]


def _degraded():
    return dict(status='degraded', read_only=True, requires_verification=True,
                notice='任务记录暂不可用，已降级为只读。恢复后须重新核验，未核验的步骤不会执行。')


def _has_evidence(record):
    refs = record.get('evidence')
    if not isinstance(refs, list):
        refs = [refs]
    return bool(refs) and all(isinstance(ref, str) and ref.strip() for ref in refs)


def _proof(record, env, *, deployment=False):
    """A previous successful test is neither a deployment nor a current proof."""
    origins = ('runtime', 'user') if deployment else ('test', 'user')
    if not record or not _has_evidence(record) or record.get('origin', origins[0]) not in origins:
        return 'unknown'
    keys = {'build', 'environment'} if deployment else {'build', 'attempt'}
    keys.update(k for k in ('branch', 'environment') if record.get(k))
    if any(record.get(k) in ('', None) or env.get(k) in ('', None) for k in keys):
        return 'unknown'
    if any(record[k] != env[k] for k in keys):
        return 'recheck'
    if record.get('status') in (('deployed', 'running') if deployment else ('passed',)):
        return 'verified'
    return 'failed' if record.get('status') == 'failed' else 'unknown'


def _run_status(run, probe):
    if not run:
        return None
    fields = ('id', 'build', 'attempt')
    if any(run.get(k) in (None, '') for k in fields):
        return 'verify'
    if run.get('status') in ('passed', 'failed', 'exited') and _has_evidence(run):
        return None
    if probe is None:
        return 'verify'
    try:
        result = probe(dict(run))
    except (OSError, TimeoutExpired, ValueError):
        return 'verify'
    if not isinstance(result, dict) or any(result.get(k) != run[k] for k in fields):
        return 'verify'
    if result.get('status') == 'running':
        return 'track'
    if result.get('status') in ('exited', 'passed', 'failed') and _has_evidence(result):
        return 'read_result'
    return 'verify'


class TaskStore:
    """Each operation owns its connection. Different scopes may share one file.

    Checkpoints with a turn_ref use the same client privacy authority as Ledger,
    one level above the project directory. Unattributed standalone tasks do not
    require a privacy database.
    """

    def __init__(self, path, client, project):
        _check(client, project)
        if client not in ('codex', 'dsh'):
            raise ValueError('unsupported client')
        self.path = Path(path).absolute()
        self.client = client
        self.scope = _json([client, project])
        self._last = None

    @contextmanager
    def _privacy(self, *, write=False):
        # Hold the writer reservation through dispatch, including for WAL stores.
        # This connection never creates a missing authority or writes to it.
        path = self.path.parent.parent / 'privacy.sqlite3'
        mode = 'rw' if write else 'ro'
        policy = blocked = None
        try:
            try:
                policy = sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True, timeout=3)
                policy.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                if policy.execute('SELECT client FROM privacy_config WHERE id=1').fetchone() == (self.client,):
                    blocked = {r[0] for r in policy.execute('SELECT turn FROM blocked')}
            except (OSError, sqlite3.Error):
                pass  # An unknown policy excludes all attributed tasks.
            yield blocked
        finally:
            if policy is not None:
                policy.close()

    def _visible(self, refs):
        if not refs:
            return True
        with self._privacy() as blocked:
            return blocked is not None and blocked.isdisjoint(refs)

    @contextmanager
    def _db(self, *, write=False, create=True, turn_ref=None):
        if write and create:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        mode = ('rwc' if create else 'rw') if write else 'ro'
        uri = self.path.as_uri() + '?mode=' + mode
        db = sqlite3.connect(uri, uri=True, timeout=3, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            if write and create:
                db.executescript(_SCHEMA)
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            linked = turn_ref is not None or db.execute(
                'SELECT 1 FROM task_origins WHERE scope=? LIMIT 1', (self.scope,)).fetchone()
            with self._privacy(write=write) if linked else nullcontext(None) as blocked:
                db.create_function('excluded', 1, lambda ref: blocked is None or ref in blocked)
                yield db
                db.commit()
        finally:
            db.close()  # Uncommitted writes roll back, including on callback failure.

    def checkpoint(self, task_id, changes, *, expected_revision, event_id, session='', turn_ref=None):
        """Create from revision zero, or submit a partial update against a known base.

        A disjoint stale delta can be rebased within unchanged task boundaries.
        Conflicts remain in history without replacing the winning snapshot.
        Schedule follow-up work only on saved/merged, never on duplicate delivery.
        """
        _check(task_id, event_id)
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError('expected_revision must be a nonnegative integer')
        if not isinstance(changes, dict) or not changes or changes.keys() - _FIELDS:
            raise ValueError('unsupported or empty checkpoint fields')
        if changes.get('status', 'active') not in _STATES:
            raise ValueError('unsupported task status')
        for key in ('environment', 'run', 'test', 'deployment'):
            if not isinstance(changes.get(key, {}), dict):
                raise ValueError(f'{key} requires a mapping')
        for key in ('goal', 'title', 'scope', 'branch'):
            if not isinstance(changes.get(key, ''), str):
                raise ValueError(f'{key} requires text')
        if not isinstance(changes.get('environment', {}).get('branch', ''), str):
            raise ValueError('environment branch requires text')
        actions = changes.get('allowed_actions', [])
        if not isinstance(actions, list):
            raise ValueError('allowed_actions must be a list')
        _check(*actions)
        patch = _json(changes)
        if len(patch.encode()) > 16384:
            raise ValueError('checkpoint exceeds 16 KiB of text')
        if turn_ref is not None and (not isinstance(turn_ref, str) or not re.fullmatch('[a-f0-9]{64}', turn_ref)):
            raise ValueError('expected an opaque turn reference')
        with self._db(write=True, turn_ref=turn_ref) as db:
            key = self.scope, task_id
            if _excluded(db, *key) or (turn_ref and db.execute('SELECT excluded(?)', (turn_ref,)).fetchone()[0]):
                self._last = None
                return dict(status='excluded')
            prior = db.execute('SELECT * FROM task_events WHERE scope=? AND event=?',
                               (self.scope, event_id)).fetchone()
            latest = _current(db, *key)
            revision = latest['revision'] if latest else 0
            if prior:
                if (prior['task'], prior['patch'], prior['base']) != (task_id, patch, expected_revision):
                    raise ValueError('event ID reused for a different update')
                return dict(status='duplicate', revision=revision, task=latest,
                            applied_revision=prior['revision'], conflicts=json.loads(prior['conflicts']))
            lock = _lease(db, *key)
            if lock and lock['owner'] != session:
                return dict(status='track', revision=revision, task=latest)
            if expected_revision > revision:
                raise ValueError('unknown base revision')
            conflicts = []
            if expected_revision != revision:
                base = db.execute('SELECT snapshot FROM task_events WHERE scope=? AND task=? AND revision=?',
                                  (*key, expected_revision)).fetchone()
                initial = json.loads(base[0]) if base else {}
                # Changing the task boundary can make otherwise independent
                # stale deltas unsafe, e.g. a result for a superseded build.
                boundaries = ('goal', 'scope', 'status', 'constraints', 'risk', 'authorization_source',
                              'allowed_actions', 'branch', 'environment', 'run')
                conflicts = [k for k, v in changes.items() if not base or
                             (initial.get(k) != latest.get(k) and latest.get(k) != v)]
                if base:
                    conflicts.extend(k for k in boundaries if k not in conflicts and (
                        initial.get(k) != latest.get(k) or k in changes and changes[k] != latest.get(k)))
            data = {k: v for k, v in (latest or {'status': 'active'}).items() if k in _FIELDS}
            data.update(changes)
            if not conflicts:
                # Keep branch binding independent of replaceable build metadata.
                branch = data.get('environment', {}).get('branch', data.get('branch', ''))
                previous = _environment(latest or {}).get('branch')
                if data.get('branch', branch) != branch or (previous and previous != branch):
                    raise ValueError('inconsistent branch')
                if branch:
                    data['branch'] = branch
            now = time.time()
            db.execute('INSERT INTO task_events VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (*key, event_id, expected_revision, None if conflicts else revision + 1,
                        session, patch, None if conflicts else _json(data), _json(conflicts), now))
            if turn_ref:
                db.execute('INSERT INTO task_origins VALUES (?,?,?,?)', (*key, event_id, turn_ref))
            if conflicts:
                return dict(status='conflict', revision=revision, task=latest, conflicts=conflicts)
            if data['status'] != 'active':
                db.execute('DELETE FROM task_leases WHERE scope=? AND task=?', key)
            db.execute("UPDATE task_plans SET state='stale' WHERE scope=? AND task=? AND state='pending'", key)
            self._last = None
            return dict(status='saved' if expected_revision == revision else 'merged',
                        revision=revision + 1, task=_current(db, *key))

    def history(self, task_id):
        """Return original event deltas with conflicting entries left unapplied."""
        with self._db() as db:
            if _excluded(db, self.scope, task_id):
                return []
            rows = db.execute('''SELECT event,base,revision,session,patch,conflicts,recorded
                FROM task_events WHERE scope=? AND task=? ORDER BY rowid''', (self.scope, task_id))
            return [dict(r, patch=json.loads(r['patch']), conflicts=json.loads(r['conflicts'])) for r in rows]

    def resume(self, query='', *, task_id=None, session='', environment=None, probe=None, activity_window=None):
        """Read candidates or one checkpoint. A probe only observes an existing run.

        environment is a live mapping with branch/build/attempt/environment.
        Use branch='' for a public-only projection. Explicit task_id selects a
        historical checkpoint directly and reports environment changes.
        A host-selected activity_window filters current tasks by the presence
        of a committed checkpoint in the half-open interval [start, end).
        probe(run) must echo id/build/attempt, with status and a result reference.
        No status grants permission to execute. Transient failure can return a
        stale copy for the same task with the last successful read time.
        """
        out = dict(status='missing', task=None, candidates=[], execute=False)
        live = environment if environment is not None else {}
        if not isinstance(live, dict):
            raise ValueError('environment requires a mapping')
        if activity_window is not None and (task_id is not None or not isinstance(activity_window, tuple)
                or len(activity_window) != 2 or not all(type(v) in (int, float) and math.isfinite(v)
                                                        for v in activity_window)
                or activity_window[0] >= activity_window[1]):
            raise ValueError('expected a finite activity interval for task selection')
        lookup = hashlib.sha256(_json([task_id, query, session, live, activity_window]).encode()).digest()
        try:
            if not self.path.exists() and self._last is None:
                return out
            with self._db() as db:
                if task_id is not None:
                    task = _current(db, self.scope, task_id)
                else:
                    rows = db.execute('''SELECT * FROM task_events WHERE scope=? AND rowid IN (
                        SELECT MAX(rowid) FROM task_events WHERE scope=? AND revision IS NOT NULL
                        GROUP BY task) ORDER BY task''', (self.scope, self.scope))
                    # Resolve a named ID first. A paused or out-of-branch task
                    # must not redirect the request to a similarly named sibling.
                    matches = _matching_tasks([_snapshot(r) for r in rows], query)
                    tasks = [t for t in matches if t['status'] == 'active'
                             and not _excluded(db, self.scope, t['task_id'])]
                    if 'branch' in live:
                        tasks = [t for t in tasks if t.get('branch', t.get('environment', {}).get('branch', ''))
                                 in ('', live['branch'])]
                    if activity_window is not None:
                        changed = {r[0] for r in db.execute('''SELECT DISTINCT task FROM task_events
                            WHERE scope=? AND revision IS NOT NULL AND recorded>=? AND recorded<?''',
                                                           (self.scope, *activity_window))}
                        tasks = [t for t in tasks if t['task_id'] in changed]
                    if len(tasks) > 1:
                        self._last = None
                        return dict(out, status='choose', candidates=[_summary(t) for t in tasks])
                    task = tasks[0] if tasks else None
                if task is None:
                    self._last = None
                    return out
                lock = _lease(db, self.scope, task['task_id'])
                refs = tuple(r[0] for r in db.execute('SELECT ref FROM task_origins WHERE scope=? AND task=?',
                                                       (self.scope, task['task_id'])))
        except (sqlite3.Error, OSError, json.JSONDecodeError):
            out.update(_degraded(), test='unknown', deployment='unknown')
            cached = self._last
            if cached and lookup == cached[0] and self._visible(cached[3]):
                out.update(task=json.loads(cached[1]), last_verified_at=cached[2])
                stamp = datetime.fromtimestamp(cached[2], timezone.utc).isoformat(timespec='seconds')
                out['notice'] += f'仅供参考的副本最后核验于 {stamp}。'
            return out
        self._last = lookup, _json(task), time.time(), refs
        previous = _environment(task)
        changed = sorted(k for k in live.keys() & previous.keys() if live[k] != previous[k])
        unchecked = sorted(previous.keys() - live.keys())
        status = task['status']
        if status == 'active':
            if changed or unchecked:
                status = 'verify'
            elif lock:
                status = 'track'
                out['lease'] = dict(mine=lock['owner'] == session, expires=lock['expires'])
            else:
                status = _run_status(task.get('run'), probe) or 'ready'
        test = _proof(task.get('test'), live)
        deployment = _proof(task.get('deployment'), live, deployment=True)
        if changed or unchecked:
            reason = '任务环境已变更' if changed else '任务环境尚未核实'
            out.update(changed_fields=changed, unchecked_fields=unchecked, requires_verification=True,
                       notice=reason + '，请重新核验当前版本和已有结果。')
            if task.get('test'):
                test = 'recheck'
            if task.get('deployment') and (set(changed + unchecked) - {'attempt'}):
                deployment = 'recheck'
        if probe is not None and not self._visible(refs):
            self._last = None
            return dict(status='missing', task=None, candidates=[], execute=False)
        return dict(out, task=task, status=status, summary=_summary(task), environment_changed=bool(changed),
                    environment_unchecked=bool(unchecked), test=test, deployment=deployment)

    def claim(self, task_id, session, ttl=60, *, lease_id=None):
        """Acquire a time-limited lease. Renew with the current owner's token."""
        _check(task_id, session)
        if not math.isfinite(ttl) or not 0 < ttl <= 86400:
            raise ValueError('invalid lease lifetime')
        with self._db(write=True) as db:
            key = self.scope, task_id
            task = _current(db, *key)
            if not task or task['status'] != 'active':
                return dict(status='blocked')
            lock = _lease(db, *key)
            if lock and (session, lease_id) != (lock['owner'], lock['token']):
                return dict(status='track', expires=lock['expires'])
            if lease_id and not lock:
                return dict(status='expired')
            if _run_status(task.get('run'), None) and not lock:
                return dict(status='verify')
            token, expires = lease_id or uuid.uuid4().hex, time.time() + ttl
            db.execute('INSERT OR REPLACE INTO task_leases VALUES (?,?,?,?,?)',
                       (*key, session, token, expires))
            return dict(status='claimed', lease_id=token, expires=expires)

    def release(self, task_id, session, lease_id):
        with self._db(write=True) as db:
            return bool(db.execute('''DELETE FROM task_leases WHERE scope=? AND task=?
                AND owner=? AND token=?''', (self.scope, task_id, session, lease_id)).rowcount)

    def propose(self, task_id, action, *, session, turn, expected_revision, item='1'):
        """Register a host proposal for an exact action/target within the task scope.

        The turn is the host's current reply-to identifier, never inferred from
        quoted text. The next round supersedes pending questions in this session.
        """
        _check(task_id, action, session, turn, item)
        if type(expected_revision) is not int or not re.fullmatch('[1-9][0-9]*', item):
            raise ValueError('invalid proposal revision or item')
        with self._db(write=True) as db:
            task = _current(db, self.scope, task_id)
            if not task or task['status'] != 'active' or task['revision'] != expected_revision:
                return dict(status='stale')
            if action not in task.get('allowed_actions', []):
                return dict(status='blocked')
            if _uncertain(db, self.scope, task_id, action):
                return dict(status='verify')
            db.execute('''UPDATE task_plans SET state='stale' WHERE scope=? AND state='pending'
                AND ((session=? AND turn<>?) OR (task=? AND action=?))''',
                       (self.scope, session, turn, task_id, action))
            plan = db.execute('''INSERT INTO task_plans
                (scope,task,action,revision,session,turn,item,state) VALUES (?,?,?,?,?,?,?,'pending')''',
                              (self.scope, task_id, action, expected_revision, session, turn, item))
            return dict(status='pending', version=plan.lastrowid, revision=expected_revision)

    def confirm(self, task_id, action, *, session, turn, version, reply, source, origin=''):
        """Bind a fresh, host-attested user reply to exactly one pending item.

        source is a unique user event reference. Archive text and summaries are
        never attestations. Caller must verify the live reply-to turn at ingress.
        """
        _check(session, turn, source)
        if origin != 'live_user' or type(version) is not int:
            return dict(status='blocked')
        match = re.fullmatch(r'(?:开始|确认)(?:第([1-9][0-9]*)项)?[。！!]?', reply.strip())
        if not match:
            return dict(status='blocked')
        with self._db(write=True) as db:
            if db.execute('SELECT 1 FROM task_plans WHERE scope=? AND source=?',
                          (self.scope, source)).fetchone():
                return dict(status='duplicate')
            # Use the choices the user was shown. A concurrent checkpoint can
            # invalidate an item, but cannot turn an ambiguous reply into consent.
            rows = db.execute('''SELECT * FROM task_plans WHERE scope=? AND session=? AND turn=?''',
                              (self.scope, session, turn)).fetchall()
            choices = [r for r in rows if not match[1] or r['item'] == match[1]]
            if not any(r['state'] == 'pending' for r in choices):
                return dict(status='stale')
            if len(choices) != 1:
                return dict(status='choose')
            selected = choices[0]
            task = _current(db, self.scope, task_id)
            if (selected['state'] != 'pending' or not task or task['status'] != 'active' or selected['task'] != task_id
                    or selected['action'] != action or selected['version'] != version
                    or selected['revision'] != task['revision']):
                return dict(status='stale')
            if _uncertain(db, self.scope, task_id, action):
                return dict(status='verify')
            db.execute('''UPDATE task_plans SET state='superseded' WHERE scope=? AND task=?
                AND action=? AND state='approved' ''', (self.scope, task_id, action))
            db.execute("UPDATE task_plans SET state='approved',source=? WHERE version=?", (source, version))
            return dict(status='approved', version=version, revision=task['revision'])

    def end_turn(self, session, turn):
        """Expire unanswered proposals when the host moves past this question."""
        _check(session, turn)
        with self._db(write=True) as db:
            return db.execute('''UPDATE task_plans SET state='stale' WHERE scope=? AND session=?
                AND turn=? AND state='pending' ''', (self.scope, session, turn)).rowcount

    def revoke(self, task_id, action, *, source):
        """Retire the approval and any pending proposal, with no older fallback."""
        _check(task_id, action, source)
        with self._db(write=True) as db:
            count = db.execute('''UPDATE task_plans SET state='revoked',revoked_by=? WHERE scope=?
                AND task=? AND action=? AND state IN ('pending','approved')''',
                               (source, self.scope, task_id, action)).rowcount
            return dict(status='revoked', count=count)

    def _grant(self, db, task_id, action):
        row = db.execute('''SELECT * FROM task_plans WHERE scope=? AND task=? AND action=?
            AND state='approved' ''', (self.scope, task_id, action)).fetchone()
        task = _current(db, self.scope, task_id)
        if not row or not task or task['status'] != 'active' or row['revision'] != task['revision']:
            return None
        return row

    def authorization(self, task_id, action):
        """Report a valid unused approval, never presume consent from a proposal."""
        if not self.path.exists():
            return dict(status='blocked')
        with self._db() as db:
            grant = self._grant(db, task_id, action)
            if not grant:
                return dict(status='blocked')
            used = db.execute('SELECT 1 FROM task_receipts WHERE scope=? AND version=?',
                              (self.scope, grant['version'])).fetchone()
            return dict(status='used' if used else 'approved', version=grant['version'],
                        source=grant['source'], revision=grant['revision'])

    def receipt(self, operation_id):
        if not self.path.exists():
            return None
        with self._db() as db:
            row = db.execute('''SELECT operation,task,action,version,state AS status,evidence
                FROM task_receipts WHERE scope=? AND operation=?''', (self.scope, operation_id)).fetchone()
            return dict(row) if row and not _excluded(db, self.scope, row['task']) else None

    def reconcile(self, operation_id, evidence):
        """Attach independently verified success evidence after an interrupted call."""
        _check(operation_id, evidence)
        with self._db(write=True) as db:
            row = db.execute('SELECT task FROM task_receipts WHERE scope=? AND operation=?',
                             (self.scope, operation_id)).fetchone()
            if not row or _excluded(db, self.scope, row['task']):
                return False
            return bool(db.execute('''UPDATE task_receipts SET state='succeeded',evidence=?
                WHERE scope=? AND operation=? AND state='unknown' ''',
                                   (evidence, self.scope, operation_id)).rowcount)

    def execute_once(self, task_id, action, *, version, operation_id, run, session='', lease_id='',
                     environment=None):
        """Consume one approval for one action. run(operation_id) returns a receipt ID.

        Reserve durably before dispatch. A crash or lost response leaves an
        unknown receipt that must be reconciled, never retried blindly. Keep
        the trusted callback short and non-reentrant. The final write transaction
        serializes dispatch with revocation, checkpoint updates and lease handoff.
        For asynchronous operations submit once, return None, and later call
        reconcile with the same stable operation ID and verified evidence.
        Pass current environment values for every stored branch/build constraint.
        """
        _check(task_id, action, operation_id)
        if type(version) is not int or not callable(run) or inspect.iscoroutinefunction(run):
            raise ValueError('invalid approval version or callback')
        key = self.scope, task_id

        def permitted(db):
            grant = self._grant(db, task_id, action)
            if not grant or grant['version'] != version:
                return False
            task = _current(db, *key)
            saved = _environment(task)
            if saved and (not isinstance(environment, dict) or any(
                    k not in environment or environment[k] != v for k, v in saved.items())):
                return False
            if _run_status(task.get('run'), None):
                return False
            lock = _lease(db, *key)
            if lock:
                return (lock['owner'], lock['token']) == (session, lease_id)
            return not lease_id

        dispatched = False
        try:
            # A missing or inaccessible store is not a new, empty operation log.
            with self._db(write=True, create=False) as db:
                if _excluded(db, *key):
                    return dict(status='blocked', executed=False)
                row = db.execute('''SELECT * FROM task_receipts WHERE scope=? AND
                    (operation=? OR version=?)''', (self.scope, operation_id, version)).fetchone()
                if row:
                    if (row['task'], row['action'], row['version'], row['operation']) != (
                            task_id, action, version, operation_id):
                        return dict(status='blocked', executed=False)
                    return dict(status=row['state'], evidence=row['evidence'], executed=False)
                if _uncertain(db, *key, action) or not permitted(db):
                    return dict(status='blocked', executed=False)
                db.execute("INSERT INTO task_receipts VALUES (?,?,?,?,?,'unknown',NULL)",
                           (self.scope, operation_id, task_id, action, version))
            with self._db(write=True, create=False) as db:
                op = self.scope, operation_id
                row = db.execute('SELECT * FROM task_receipts WHERE scope=? AND operation=?', op).fetchone()
                if not row or (row['state'], row['task'], row['action'], row['version']) != (
                        'unknown', task_id, action, version):
                    return dict(status='blocked', executed=False)
                if not permitted(db):
                    db.execute("UPDATE task_receipts SET state='blocked' WHERE scope=? AND operation=?", op)
                    return dict(status='blocked', executed=False)
                try:
                    dispatched = True
                    evidence = run(operation_id)
                    if evidence is None:
                        return dict(status='unknown', executed=None)
                    _check(evidence)
                except Exception:
                    return dict(status='unknown', executed=None)
                db.execute("UPDATE task_receipts SET state='succeeded',evidence=? WHERE scope=? AND operation=?",
                           (evidence, *op))
                return dict(status='succeeded', evidence=evidence, executed=True)
        except (sqlite3.Error, OSError, json.JSONDecodeError):
            if dispatched:
                # The callback may have succeeded but its evidence did not commit.
                return dict(status='unknown', executed=None, requires_verification=True,
                            notice='执行回执未能核验，请核对原操作后再继续。')
            return dict(_degraded(), executed=False)

    def record_experience(self, issue, *, component, version, direction, attempt, result,
                          verification='', evidence='', origin='suggestion', environment=None, invalid_when=''):
        """Store one technical observation. Only tests or user confirmation count as proof."""
        _check(issue, component, version, direction, attempt)
        if environment is not None and not isinstance(environment, dict):
            raise ValueError('environment requires a mapping')
        if result not in ('success', 'failure', 'unknown'):
            raise ValueError('invalid result')
        with self._db(write=True) as db:
            return db.execute('''INSERT INTO task_experiences
                (scope,issue,component,version,environment,direction,attempt,result,
                 verification,evidence,origin,invalid_when) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                              (self.scope, issue, component, version, _json(environment or {}), direction,
                               attempt, result, verification, evidence, origin, invalid_when)).lastrowid

    def experiences(self, issue, *, component='', version='', environment=None, limit=5):
        """Rank verified matches first. Expose only diagnostics outside the tested scope."""
        if not self.path.exists():
            return []
        env = _json(environment or {})
        with self._db() as db:
            rows = db.execute('''SELECT * FROM task_experiences WHERE scope=? AND issue=?
                ORDER BY id DESC''', (self.scope, issue))
            found, seen = [], set()
            for r in rows:
                exact = (component, version, env) == (r['component'], r['version'], r['environment'])
                if any(not value or value.casefold() in ('unknown', '?', '未知', '待核实')
                       for value in (component, version)):
                    exact = False
                proof = bool(r['origin'] in ('test', 'user') and r['verification'] and r['evidence']
                             and r['result'] != 'unknown')
                key = (r['component'], r['version'], r['environment'], r['attempt'])
                latest = key not in seen
                if proof:
                    seen.add(key)
                applicable = exact and proof and latest and r['result'] == 'success'
                item = dict(id=r['id'], issue=issue, direction=r['direction'], component=r['component'],
                            version=r['version'], applicable=applicable, execute=False, requires_authorization=True,
                            result=r['result'] if proof else 'unverified', evidence=r['evidence'] if proof else '')
                if exact and proof and latest:
                    item.update(attempt=r['attempt'], verification=r['verification'], invalid_when=r['invalid_when'])
                    item['复测结果'] = '成功' if r['result'] == 'success' else '失败'
                if not proof and r['origin'] == 'assistant':
                    item['说明'] = '仅有助手自述，缺少测试记录或用户确认，结果待核验。'
                found.append(((exact and proof and latest, proof, r['id']), item))
        return [item for _, item in sorted(found, reverse=True)[:max(0, limit)]]
