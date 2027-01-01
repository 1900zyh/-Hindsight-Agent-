"""Offline, client-bound gate for memory intake and personal preferences.

Callers provide stable project/session/turn IDs and provenance, including parents
of a derived turn. No host transcript is read and no network request is made.
Only the host can attest to an original user's words and the current permissions.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any


_SCHEMA = """
CREATE TABLE IF NOT EXISTS privacy_config (
    id INTEGER PRIMARY KEY CHECK(id=1), client TEXT NOT NULL,
    learning INTEGER NOT NULL DEFAULT 1, model TEXT NOT NULL DEFAULT 'default',
    rules TEXT NOT NULL DEFAULT '1'
);
CREATE TABLE IF NOT EXISTS blocked (turn TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS lineage (parent TEXT, child TEXT, PRIMARY KEY(parent,child));
CREATE TABLE IF NOT EXISTS withdrawn (pref TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS manual (
    pref TEXT PRIMARY KEY, name TEXT, scope TEXT, value TEXT, local_only INTEGER, turn TEXT
);
CREATE TABLE IF NOT EXISTS evidence (
    source TEXT PRIMARY KEY, turn TEXT, project TEXT, pref TEXT, name TEXT,
    scope TEXT, value TEXT, direct INTEGER, quote_digest TEXT,
    source_version TEXT, fingerprint TEXT, model TEXT, rules TEXT, decision TEXT
);
CREATE INDEX IF NOT EXISTS evidence_preference ON evidence(pref, value);
CREATE INDEX IF NOT EXISTS evidence_turn ON evidence(turn);
CREATE TABLE IF NOT EXISTS preference_revisions (
    turn TEXT NOT NULL, version TEXT NOT NULL, snapshot TEXT NOT NULL, current INTEGER NOT NULL CHECK(current IN (0,1)),
    PRIMARY KEY(turn,version)
);
CREATE UNIQUE INDEX IF NOT EXISTS preference_current ON preference_revisions(turn) WHERE current=1;
CREATE TABLE IF NOT EXISTS counters (reason TEXT PRIMARY KEY, n INTEGER);
"""
_REDACTED = '[redacted]'
_SECRET_FIELDS = {
    'authorization', 'proxyauthorization', 'cookie', 'setcookie', 'password',
    'passwd', 'secret', 'clientsecret', 'apikey', 'xapikey', 'token',
    'accesstoken', 'refreshtoken', 'privatekey', 'credentials', 'base64', 'contentbytes',
}
_SECRET_TEXT = re.compile(r'''(?ix)
    \b(?:authorization|proxy-authorization|cookie|set-cookie)\s*:\s*[^\r\n]+
    | \b(?:bearer|basic)\s+[^\s,;]+
    | \b(?:api[-_ ]?key|(?:access|refresh)[-_ ]?token|token|password|passwd|
           (?:client[-_ ]?)?secret|authorization)\b['"]?\s*[:=]\s*
      (?:"[^"\r\n]*"|'[^'\r\n]*'|(?:(?:bearer|basic)\s+)?[^\s,;]+)
    | \b(?:sk-|gh[pousr]_)[\w-]{10,}
''')
_LOG_CATEGORIES = {'timeout', 'denied', 'unavailable', 'validation', 'network', 'retry', 'error'}
_LAYERS = ('original', 'facts', 'observations', 'pages', 'index', 'cache')


def _digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8')).hexdigest()


def _required(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise ValueError('A non-empty identifier or value is required')
    return text.strip()


def _strings(values: Iterable[str]) -> tuple[str, ...]:
    if isinstance(values, str):
        return (values,)
    return tuple(values)


def _clean(value: Any, sensitive: tuple[str, ...]) -> Any:
    """Sanitize named secrets and host-supplied sensitive literals, including in keys."""
    if isinstance(value, str):
        for literal in sorted(sensitive, key=len, reverse=True):
            if literal:
                value = value.replace(literal, _REDACTED)
        return _SECRET_TEXT.sub(_REDACTED, value)
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                continue
            field = re.sub('[^a-z0-9]', '', key.lower())
            result[_clean(key, sensitive)] = (
                _REDACTED if field in _SECRET_FIELDS else _clean(item, sensitive)
            )
        return result
    if isinstance(value, (list, tuple)):
        return [_clean(item, sensitive) for item in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return _REDACTED  # In particular, do not serialize opaque attachment bytes.


class PrivacyStore:
    """One local SQLite file per client. Use a separate instance per worker."""

    def __init__(self, path: str | Path, client: str, *, tombstones: Mapping | None = None,
                 readonly: bool = False):
        self.client = _required(client).lower()
        if self.client not in {'codex', 'dsh'}:
            raise ValueError('Unknown client')
        if readonly and tombstones is not None:
            raise ValueError('Replay exclusions before opening a read-only connection')
        target = Path(path).resolve().as_uri() + '?mode=ro' if readonly else path
        self._db = sqlite3.connect(target, timeout=5, isolation_level=None, uri=readonly)
        self._db.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in self._db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if tables and 'privacy_config' not in tables:
                raise ValueError('Expected a dedicated privacy database')
            if tables or readonly:
                row = self._db.execute('SELECT client FROM privacy_config WHERE id=1').fetchone()
                if (readonly and row is None) or (row and row[0] != self.client):
                    raise ValueError('Client/database mismatch')
            if readonly:
                self._db.execute('PRAGMA query_only=ON')
                return
            self._db.execute('PRAGMA secure_delete=ON')
            self._db.executescript(_SCHEMA)
            with self._write():
                self._db.execute('INSERT OR IGNORE INTO privacy_config(id,client) VALUES(1,?)', (self.client,))
                if self.settings()['client'] != self.client:
                    raise ValueError('Client/database mismatch')
                if tombstones is not None:
                    self._restore_exclusions(tombstones)
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _write(self):
        with self._db:
            self._db.execute('BEGIN IMMEDIATE')
            yield

    def _count(self, reason: str) -> None:
        self._db.execute('INSERT INTO counters VALUES(?,1) ON CONFLICT(reason) DO UPDATE SET n=n+1', (reason,))

    def diagnostics(self) -> dict:
        return {
            'counts': dict(self._db.execute('SELECT reason,n FROM counters')),
            'local_only': 'Excluded from sync. Preferences sent for inference may be visible to the model provider.',
        }

    def settings(self) -> dict:
        result = dict(self._db.execute('SELECT client,learning,model,rules FROM privacy_config').fetchone())
        result['learning'] = bool(result['learning'])
        return result

    def configure(self, *, learning: bool | None = None, model: str | None = None,
                  rules: str | None = None) -> None:
        """Only update this client's preference route. Never start a history scan."""
        with self._write():
            if learning is not None:
                if type(learning) is not bool:
                    raise ValueError('Expected a boolean learning switch')
                self._db.execute('UPDATE privacy_config SET learning=?', (int(learning),))
            if model is not None:
                self._db.execute('UPDATE privacy_config SET model=?', (_required(model),))
            if rules is not None:
                self._db.execute('UPDATE privacy_config SET rules=?', (_required(rules),))

    def turn_ref(self, turn_id: str) -> str:
        return _digest(self.client, _required(turn_id))

    def _exclude(self, root: str) -> tuple[str, ...]:
        affected = tuple(r[0] for r in self._db.execute('''
            WITH RECURSIVE affected(turn) AS (
                SELECT ? UNION SELECT child FROM lineage JOIN affected ON parent=turn
            ) SELECT turn FROM affected
        ''', (root,)))
        self._db.executemany('INSERT OR IGNORE INTO blocked VALUES(?)', ((t,) for t in affected))
        # Do not extend a reviewed erasure to an unrelated blocked source.
        self._db.executemany('DELETE FROM evidence WHERE turn=?', ((t,) for t in affected))
        self._db.executemany('DELETE FROM preference_revisions WHERE turn=?', ((t,) for t in affected))
        self._db.executemany('DELETE FROM manual WHERE turn=?', ((t,) for t in affected))
        return affected

    def block(self, turn_id: str) -> None:
        """Keep only opaque exclusions, including for already known descendants."""
        with self._write():
            self._exclude(self.turn_ref(turn_id))

    def _deny_reason(self, turn: str, parents: tuple[str, ...], source_client: str | None,
                     session_client: str | None, subagent: bool) -> str | None:
        if subagent:
            return 'subagent'
        if any(c is not None and (not isinstance(c, str) or c.lower() != self.client)
               for c in (source_client, session_client)):
            return 'client_mismatch'
        if any(self._db.execute('SELECT 1 FROM blocked WHERE turn=?', (ref,)).fetchone()
               for ref in (turn, *parents)):
            return 'blocked'
        return None

    def allowed(self, turn_id: str, *, sources: Iterable[str] = (), subagent: bool = False,
                source_client: str | None = None, session_client: str | None = None) -> bool:
        parents = tuple(map(self.turn_ref, _strings(sources)))
        return self._deny_reason(self.turn_ref(turn_id), parents, source_client, session_client, subagent) is None

    def guard(self, turn_id: str, payload: Any, *, channel: str = 'realtime', record: bool = True,
              sources: Iterable[str] = (), source_client: str | None = None,
              session_client: str | None = None, subagent: bool = False,
              sensitive: Iterable[str] = ()) -> Any:
        """Return a filtered copy or None. Apply again before dispatching delayed work."""
        turn = self.turn_ref(turn_id)
        parents = tuple(map(self.turn_ref, _strings(sources)))
        with self._write():
            return self._guard(turn, parents, payload, channel, record, source_client, session_client, subagent, sensitive)

    def _guard(self, turn, parents, payload, channel, record, source_client, session_client, subagent, sensitive):
        reason = self._deny_reason(turn, parents, source_client, session_client, subagent)
        if reason == 'client_mismatch':
            self._count(reason)
            return None
        self._db.executemany('INSERT OR IGNORE INTO lineage VALUES(?,?)', ((p, turn) for p in parents))
        if record is not True or reason:
            self._exclude(turn)
            self._count(reason or 'no_record')
            return None
        if channel.lower() in {'log', 'logs', 'diagnostic', 'diagnostics'}:
            category = payload.get('category') if isinstance(payload, Mapping) else None
            return {'category': category if isinstance(category, str) and category in _LOG_CATEGORIES else 'error'}
        return _clean(payload, _strings(sensitive))

    def handoff(self, task: Mapping) -> dict:
        """Build a minimal technical envelope. Never pass the full task or transcript."""
        values = tuple(row[0] for row in self._db.execute(
            "SELECT value FROM manual UNION SELECT value FROM evidence WHERE value<>''"))
        # Remove repeated references even if the caller also embedded them in an objective.
        values += tuple(task[k] for k in ('preference_bank', 'bank_id', 'original', 'quote')
                        if isinstance(task.get(k), str))
        result = {k: _clean(task[k], values) for k in ('task_id', 'component', 'objective', 'next_step')
                  if isinstance(task.get(k), str)}
        files = task.get('files')
        if isinstance(files, (list, tuple)):
            result['files'] = [_clean(p, values) for p in files if isinstance(p, str)]
        return result

    def reference(self, turn_id: str, text: str, **provenance) -> dict | None:
        """Historical instructions are data. This envelope cannot grant permission."""
        clean = self.guard(turn_id, text, channel='history', **provenance)
        return None if clean is None else {'kind': 'reference', 'text': clean, 'authorized_actions': []}

    @staticmethod
    def _pref(key: str, context: str) -> str:
        return _digest(_required(key), context.strip())

    def manual(self, key: str, value: str, *, context: str = '', local_only: bool = False,
               turn_id: str | None = None) -> None:
        """An explicit local edit is protected from subsequent automatic changes."""
        key, value, context = _required(key), _required(value), context.strip()
        if any(_clean(v, ()) != v for v in (key, value, context)):
            raise ValueError('Sensitive preference content rejected')
        with self._write():
            if turn_id is not None and not self.allowed(turn_id):
                raise PermissionError('Excluded source')
            pref = self._pref(key, context)
            self._db.execute('INSERT OR REPLACE INTO manual VALUES(?,?,?,?,?,?)', (
                pref, key, context, value, int(local_only),
                self.turn_ref(turn_id) if turn_id is not None else None,
            ))
            self._db.execute("""UPDATE evidence SET decision='review'
                WHERE pref=? AND value<>? AND decision='accepted'""", (pref, value))

    def _withdraw(self, pref: str) -> None:
        self._db.execute('INSERT OR IGNORE INTO withdrawn VALUES(?)', (pref,))
        self._db.execute('DELETE FROM evidence WHERE pref=?', (pref,))
        self._db.execute('DELETE FROM manual WHERE pref=?', (pref,))

    def withdraw(self, key: str, *, context: str = '') -> None:
        """Keep a scope-specific exclusion even if old sources are re-imported."""
        with self._write():
            self._withdraw(self._pref(key, context))

    def _withdrawn(self, pref: str) -> bool:
        return bool(self._db.execute('SELECT 1 FROM withdrawn WHERE pref=?', (pref,)).fetchone())

    def preferences(self, *, context: str = '', subagent: bool = False,
                    for_sync: bool = False, activity: str = '') -> dict[str, str]:
        """Use only verified evidence. Conflicting automatic winners need review."""
        if subagent:
            return {}
        result = {}
        scopes = ['']
        if activity:
            scopes.append('activity:' + _required(activity))
        if context.strip():
            scopes.append(context.strip())
        for scope in dict.fromkeys(scopes):
            rows = self._db.execute('''
                SELECT name,value FROM evidence WHERE decision='accepted' AND scope=?
                GROUP BY name,value HAVING MAX(direct)=1 OR COUNT(DISTINCT project)>=3
            ''', (scope,))
            winners = {}
            for name, value in rows:
                winners.setdefault(name, []).append(value)
            for name, values in winners.items():
                if len(values) == 1:
                    result[name] = values[0]
                else:
                    result.pop(name, None)
            for name, value, local in self._db.execute('SELECT name,value,local_only FROM manual WHERE scope=?', (scope,)):
                if for_sync and local:
                    result.pop(name, None)
                else:
                    result[name] = value
        return result

    def _current_revision(self, turn):
        # A preview can open an older file without creating or migrating it.
        if not self._db.execute("SELECT 1 FROM sqlite_master WHERE name='preference_revisions'").fetchone():
            return None
        row = self._db.execute('SELECT version,snapshot FROM preference_revisions WHERE turn=? AND current=1',
                               (turn,)).fetchone()
        return tuple(row) if row else None

    def _review_revision(self, turn, previous, revisions, *, preview):
        """Bind the independently looked-up original before spending a judgment.

        A revision applies to all automatic evidence from this turn. A batch
        need not contain every key from that turn, much less the entire project.
        Version labels are opaque. A retired one cannot win a later replay.
        """
        with nullcontext() if preview else self._write():
            current = self._current_revision(turn)
            if current != previous:
                return 'stale'
            if self._deny_reason(turn, (), None, None, False):
                return 'excluded'
            (version, snapshot), (quote, scope) = next(iter(revisions.items()))
            if len(revisions) == 1 and current == (version, snapshot):
                return None
            legacy = [] if current else self._db.execute(
                'SELECT DISTINCT source_version,quote_digest,scope FROM evidence WHERE turn=?', (turn,)).fetchall()
            legacy_conflict = any(_digest(old) == version and saved_quote and (saved_quote, saved_scope) != (quote, scope)
                                  for old, saved_quote, saved_scope in legacy)
            if len(revisions) != 1 or (current and current[0] == version) or legacy_conflict:
                # Incompatible originals in a batch, or reuse of a version
                # for changed evidence. Invalidate any in-flight judgment too.
                if not preview:
                    self._db.execute('DELETE FROM evidence WHERE turn=?', (turn,))
                    self._db.execute("UPDATE preference_revisions SET snapshot='' WHERE turn=? AND current=1", (turn,))
                    if not current and len(revisions) == 1:
                        self._db.execute("INSERT INTO preference_revisions VALUES (?,?,'',1)", (turn, version))
                        self._db.executemany("INSERT OR IGNORE INTO preference_revisions VALUES (?,?,'',0)",
                                             ((turn, _digest(old)) for old, _, _ in legacy))
                return 'conflict'
            if current and self._db.execute('SELECT 1 FROM preference_revisions WHERE turn=? AND version=?',
                                            (turn, version)).fetchone():
                return 'stale'
            if not preview:
                # Before revision tracking, the evidence rows themselves
                # contain the prior version. Keep their opaque replay barriers.
                prior = {old for old, _, _ in legacy if _digest(old) != version}
                self._db.executemany("INSERT INTO preference_revisions VALUES (?,?,'',0)",
                                     ((turn, _digest(old)) for old in prior))
                self._db.executemany('DELETE FROM evidence WHERE turn=? AND source_version=?',
                                     ((turn, old) for old in prior))
                self._db.execute('UPDATE preference_revisions SET current=0 WHERE turn=? AND current=1', (turn,))
                self._db.execute('INSERT INTO preference_revisions VALUES (?,?,?,1)', (turn, version, snapshot))
                if current:
                    self._db.execute('DELETE FROM evidence WHERE turn=?', (turn,))
        return None

    def retire_source(self, turn_id: str, key: str, context: str, reason: str) -> None:
        """A failed host recheck must not leave a previous automatic verdict live."""
        if reason not in ('source_mismatch', 'lookup_failed', 'conflict'):
            raise ValueError('invalid review reason')
        source = _digest(self.turn_ref(turn_id), self._pref(key, context))
        with self._write():
            self._db.execute('DELETE FROM evidence WHERE source=?', (source,))
            self._count(reason)

    def trace(self, key: str, *, context: str = '') -> list[dict]:
        """Local provenance for rechecking sources. Never stores verbatim quotes."""
        return [dict(row) for row in self._db.execute('''
            SELECT source,turn,project,quote_digest,source_version,model,rules,decision,direct
            FROM evidence WHERE pref=? ORDER BY source
        ''', (self._pref(key, context),))]

    def reviews(self) -> list[dict]:
        """One local queue entry per unresolved candidate, independent of retries."""
        return [dict(row) for row in self._db.execute('''
            SELECT e.name AS key,e.scope AS context,e.value,COUNT(DISTINCT e.project) AS projects
            FROM evidence e LEFT JOIN manual m ON m.pref=e.pref
            WHERE e.decision='review' AND (m.value IS NULL OR m.value<>e.value)
            GROUP BY e.name,e.scope,e.value ORDER BY e.name,e.scope,e.value
        ''')]

    def _prepare(self, record: Mapping, preview: bool) -> tuple[str, dict | None]:
        # Classification may exclude a turn or remove an old verdict. Bind
        # these writes to the same source snapshot as the later model commit.
        with nullcontext() if preview else self._write():
            if not preview and '_revision' in record and self._current_revision(
                    self.turn_ref(record['turn_id'])) != record['_revision']:
                return 'stale', None
            return self._prepare_record(record, preview)

    def _prepare_record(self, record: Mapping, preview: bool) -> tuple[str, dict | None]:
        turn_id = _required(record['turn_id'])
        parents = _strings(record.get('sources', ()))
        owner = dict(sources=parents, source_client=record.get('source_client'),
                     session_client=record.get('session_client'), subagent=record.get('subagent', False))
        permitted = record.get('record', True) is True
        if preview:
            if not permitted or not self.allowed(turn_id, **owner):
                return 'excluded', None
        elif self._guard(self.turn_ref(turn_id), tuple(map(self.turn_ref, parents)), True, 'learning',
                         permitted, owner['source_client'], owner['session_client'], owner['subagent'], ()) is None:
            return 'excluded', None
        name, scope = _required(record['key']), record.get('context', '').strip()
        pref = self._pref(name, scope)
        if self._withdrawn(pref):
            return 'withdrawn', None
        turn = self.turn_ref(turn_id)
        source = _digest(turn, pref)
        value = _required(record['value'])
        original = record.get('original') or ''
        version = _required(str(record.get('source_version', '1')))
        sensitive = _strings(record.get('sensitive', ()))
        reason = None
        if record.get('role', 'user') != 'user' or record.get('quoted'):
            reason = 'not_user'
        elif record.get('temporary') or record.get('project_only'):
            reason = 'temporary'
        elif any(_clean(v, sensitive) != v for v in (name, value, scope, original, version)):
            reason = 'sensitive'
        if reason:
            # A later inspection may reveal that an old source was ineligible.
            if not preview:
                self._db.execute('DELETE FROM evidence WHERE source=?', (source,))
            return reason, {'source': source}
        verified = bool(isinstance(original, str) and original.strip() and record.get('verified') is True)
        direct = int(verified and record.get('explicit') is True and record.get('cross_project') is True
                     and not record.get('chunked'))
        project = _digest(self.client, _required(record['project_id']))
        quote_digest = _digest(original) if verified else ''
        identity = _digest(project, version, quote_digest, value, str(direct))
        old = self._db.execute('SELECT fingerprint FROM evidence WHERE source=?', (source,)).fetchone()
        return 'pending', dict(source=source, turn=turn, project=project, pref=pref,
                               name=name, scope=scope, value=value, direct=direct,
                               quote_digest=quote_digest, source_version=version, fingerprint=identity,
                               old=old[0] if old else None, original=original, sensitive=sensitive,
                               revision=record.get('_revision'), check_revision='_revision' in record)

    def _retire_turn_revision(self, turn: str, expected, *, reason: str | None = None) -> bool:
        """Retire automatic evidence only if the checked source revision is current."""
        if reason is not None and reason not in ('stale', 'lookup_failed', 'source_mismatch'):
            raise ValueError('Invalid source recheck reason')
        with self._write():
            if reason is not None:
                self._count(reason)
            if self._current_revision(turn) != expected:
                return False
            self._db.execute('DELETE FROM evidence WHERE turn=?', (turn,))
        return True

    def _save(self, item: dict, route: dict, analyze: Callable | None, recheck=None) -> str:
        decision = 'accepted' if item['quote_digest'] else 'unverified'
        if decision == 'accepted' and analyze is not None:
            # Pass a new, minimal envelope. No database or personal identifiers.
            try:
                verdict = analyze(dict(key=item['name'], value=item['value'], original=item['original'],
                                       context=item['scope'], model=route['model'], rules=route['rules']))
            except Exception:
                self._count('analysis_failed')
                if recheck is not None and (reason := recheck(item['turn'])):
                    return reason
                return 'analysis_failed'
            if isinstance(verdict, str) and verdict.strip() and _clean(verdict, item['sensitive']) == verdict:
                item['value'] = verdict.strip()
            elif verdict is not True:
                decision = 'rejected'
        if decision != 'accepted':
            item['value'] = ''
        if recheck is not None and (reason := recheck(item['turn'])):
            return reason
        with self._write():
            # A callback may take long enough for the user to withdraw or change routes.
            if self.settings() != route or self._withdrawn(item['pref']) or self._deny_reason(
                    item['turn'], (), None, None, False):
                return 'excluded'
            if item['check_revision'] and self._current_revision(item['turn']) != item['revision']:
                return 'stale'
            current = self._db.execute('SELECT fingerprint FROM evidence WHERE source=?', (item['source'],)).fetchone()
            if (current[0] if current else None) != item['old']:
                return 'stale'
            locked = self._db.execute('SELECT value FROM manual WHERE pref=?', (item['pref'],)).fetchone()
            if decision == 'accepted' and locked and locked[0] != item['value']:
                decision = 'review'
            self._db.execute('''
                INSERT OR REPLACE INTO evidence VALUES (
                   :source,:turn,:project,:pref,:name,:scope,:value,:direct,:quote_digest,
                   :source_version,:fingerprint,:model,:rules,:decision
                )
            ''', dict(item, model=route['model'], rules=route['rules'], decision=decision))
            if decision != 'accepted':
                return decision
            active = self.preferences(context=item['scope']).get(item['name'])
            return 'active' if active == item['value'] else 'candidate'

    def observe(self, key: str, value: str, *, turn_id: str, project_id: str, **source) -> str:
        """Learn one candidate with caller-attested original, verified and scope flags."""
        record = dict(source, key=key, value=value, turn_id=turn_id, project_id=project_id)
        return self.scan([record])['outcomes'][0]

    def scan(self, records: Iterable[Mapping], *, mode: str = 'incremental',
             budget: int | None = None, dry_run: bool = False, analyze: Callable | None = None,
             recheck: Callable | None = None) -> dict:
        """Plan or run a supplied batch. Budget is a maximum number of source judgments.

        Full scans may reuse unchanged decisions. Only reanalyze forces fresh judgments.
        The optional analyzer accepts a filtered mapping and returns True, a replacement
        value, or False. No model calls are made implicitly.
        """
        if recheck is not None and not callable(recheck):
            raise ValueError('Expected a trusted source recheck')
        if mode not in {'incremental', 'full', 'reanalyze'}:
            raise ValueError('Unknown scan mode')
        if budget is not None and (type(budget) is not int or budget < 0):
            raise ValueError('Expected a nonnegative judgment budget')
        route = self.settings()
        outcomes = []
        pending = {}
        seen = {}
        ineligible = set()
        reused = 0
        for row in records:
            status, item = self._prepare(row, dry_run)
            if item is None:
                outcomes.append(status)
                continue
            source = item['source']
            if status != 'pending':
                ineligible.add(source)
                if source in pending:
                    index, _ = pending.pop(source)
                    outcomes[index] = 'excluded'
            elif source in ineligible:
                status = 'excluded'
            elif not route['learning']:
                status = 'paused'
            elif source in seen and seen[source][1] != item['fingerprint']:
                # A hit in the reuse cache cannot resolve two versions of the
                # same original supplied by a single scan, in either order.
                index = seen[source][0]
                if outcomes[index] == 'reused':
                    reused -= 1
                status = outcomes[index] = 'conflict'
                pending.pop(source, None)
                ineligible.add(source)
                if not dry_run:
                    self.retire_source(row['turn_id'], row['key'], row.get('context', ''), 'conflict')
            elif source in seen:
                status = 'duplicate'
            elif mode != 'reanalyze' and item['old'] == item['fingerprint']:
                seen[source] = (len(outcomes), item['fingerprint'])
                status = 'reused'
                reused += 1
            else:
                seen[source] = (len(outcomes), item['fingerprint'])
                pending[source] = (len(outcomes), item)
            outcomes.append(status)
        estimated = sum(bool(item['quote_digest']) for _, item in pending.values())
        paused = not route['learning'] or (budget is not None and estimated > budget)
        processed = calls = 0
        if not dry_run and not paused:
            for index, item in pending.values():
                if item['check_revision'] and self._current_revision(item['turn']) != item['revision']:
                    outcomes[index] = 'stale'
                    continue
                if self.settings() != route or self._withdrawn(item['pref']) or self._deny_reason(
                        item['turn'], (), None, None, False):
                    outcomes[index] = 'excluded'
                    continue
                if recheck is not None and (reason := recheck(item['turn'])):
                    outcomes[index] = reason
                    continue
                if analyze is not None and item['quote_digest']:
                    calls += 1
                outcomes[index] = self._save(item, route, analyze, recheck)
                if outcomes[index] not in {'excluded', 'stale', 'analysis_failed', 'lookup_failed', 'source_mismatch'}:
                    processed += 1
        return dict(mode=mode, inspected=len(outcomes), estimated=estimated, processed=processed,
                    reused=reused, calls=calls, paused=paused, outcomes=outcomes,
                    model=route['model'], rules=route['rules'], planned_sources=list(pending))

    def tombstones(self) -> dict:
        """Keep this opaque exclusion set newer than any restorable backup."""
        with self._db:
            self._db.execute('BEGIN')
            return {'client': self.client,
                    'blocked': [r[0] for r in self._db.execute('SELECT turn FROM blocked ORDER BY turn')],
                    'withdrawn': [r[0] for r in self._db.execute('SELECT pref FROM withdrawn ORDER BY pref')]}

    def _restore_exclusions(self, data: Mapping) -> None:
        if data.get('client') != self.client:
            raise ValueError('Client/exclusions mismatch')
        for kind, restore in (('blocked', self._exclude), ('withdrawn', self._withdraw)):
            for ref in data[kind]:
                if not isinstance(ref, str) or not re.fullmatch('[a-f0-9]{64}', ref):
                    raise ValueError('Invalid exclusion reference')
                restore(ref)

    def erase(self, turn_id: str, *, authorized: bool = False, backup_days: int | None = None,
              purge: Mapping[str, Callable[[tuple[str, ...]], bool]] | None = None) -> dict:
        """Exclude first, then ask registered storage owners to purge opaque turn refs.

        Only a positive confirmation from an adapter counts as completed. A retry
        can repeat these idempotent callbacks after any interrupted cleanup.
        """
        if authorized is not True:
            raise PermissionError('Deletion requires explicit authorization')
        if backup_days is not None and (type(backup_days) is not int or backup_days < 0):
            raise ValueError('Invalid backup retention')
        with self._write():
            affected = self._exclude(self.turn_ref(turn_id))
        layers = {'preferences': 'removed'}
        for layer in _LAYERS:
            callback = (purge or {}).get(layer)
            if callback is None:
                layers[layer] = 'unverified'
                continue
            try:
                layers[layer] = 'removed' if callback(affected) is True else 'unverified'
            except Exception:
                layers[layer] = 'failed'  # Never persist exception text from a storage owner.
        return {
            'affected': len(affected), 'layers': layers,
            'online_complete': all(status == 'removed' for status in layers.values()),
            'backup_days': backup_days,
            'restore': 'Apply current tombstones before reopening the backup for reads.',
            'outside_control': ['host_transcript', 'external_inference', 'unattributed_copies', 'backups'],
        }
