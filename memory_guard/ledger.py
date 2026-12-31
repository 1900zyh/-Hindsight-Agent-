"""Scoped append-only evidence. Derived pages never decide current status."""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def erased_payload(data, start):
    """Retain opaque provenance and an expired revision barrier, never the body."""
    original = json.loads(data)
    return encode(dict(source=original['source'], turn_ref=original['turn_ref'], kind=original['kind'],
                       value=None, fragment='', aliases=[], via='', reason=None, links=[], until=start))


def instant(value):
    if isinstance(value, str):
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise ValueError('timestamp requires an explicit time zone')
        return dt.timestamp()
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError('invalid timestamp')
    return float(value)


def identifier(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or not value.isprintable():
        raise ValueError('invalid identifier')
    return value


@dataclass(frozen=True)
class Scope:
    client: str
    project: str

    def __post_init__(self):
        if self.client not in ('codex', 'dsh'):
            raise ValueError('unsupported client')
        identifier(self.project)
        if self.project != self.project.strip() or self.project.startswith('activity:'):
            raise ValueError('project identifier must not alias a preference context')

    def directory(self, home):
        return Path(home).resolve() / self.client / fingerprint(self.project)


@dataclass(frozen=True)
class Claim:
    subject: str
    attribute: str
    environment: str = ''
    branch: str = ''
    build: str = ''
    attempt: str = ''

    def __post_init__(self):
        identifier(self.subject)
        identifier(self.attribute)
        for value in (self.environment, self.branch, self.build, self.attempt):
            if value != '':
                identifier(value)

    @property
    def key(self):
        return encode(asdict(self))

    def label(self):
        return ' / '.join(v for v in asdict(self).values() if v)


REQUIRED = {'initiative': 'registration', 'deployment': 'runtime', 'acceptance': 'test',
            'decision': 'decision', 'configuration': 'configuration', 'code': 'commit'}
SOURCES = set(REQUIRED.values()) | {'world', 'experience', 'user', 'failure'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS identity(scope TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS events(
 rev INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, claim TEXT NOT NULL, action TEXT NOT NULL,
 payload TEXT NOT NULL, effective REAL NOT NULL, recorded REAL NOT NULL, request TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS by_claim ON events(claim, effective, recorded);
CREATE TABLE IF NOT EXISTS jobs(
 page TEXT NOT NULL, rev INTEGER NOT NULL, due REAL NOT NULL, state TEXT NOT NULL,
 reason TEXT NOT NULL DEFAULT '', PRIMARY KEY(page,rev));
CREATE TABLE IF NOT EXISTS usage(day INTEGER, job TEXT, tokens INTEGER, settled INTEGER,
 PRIMARY KEY(day,job));
CREATE TABLE IF NOT EXISTS worker(slot INTEGER PRIMARY KEY, ticket TEXT, expires REAL);
CREATE TABLE IF NOT EXISTS source_holds(source TEXT PRIMARY KEY, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bindings(page TEXT, claim TEXT, PRIMARY KEY(page,claim));
CREATE TABLE IF NOT EXISTS pages(page TEXT PRIMARY KEY, rev INTEGER, digest TEXT, stamp TEXT,
 evidence TEXT, status TEXT);
'''


class Ledger:
    """One file per bank. Check scope even when a file was misplaced."""
    def __init__(self, home, scope: Scope, *, create=False, clock=time.time):
        self.scope, self.clock = scope, clock
        self.directory = scope.directory(home)
        self.path = self.directory / 'ledger.sqlite3'
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
            if not self.path.exists():
                # Publish a complete database atomically, even on concurrent first use.
                with tempfile.TemporaryDirectory(dir=self.directory) as folder:
                    initial = Path(folder) / 'init.sqlite3'
                    db = sqlite3.connect(initial)
                    try:
                        with db:
                            db.executescript(SCHEMA)
                            db.execute('INSERT INTO identity VALUES (?)', (encode(asdict(scope)),))
                    finally:
                        db.close()
                    try:
                        os.link(initial, self.path)
                    except FileExistsError:
                        pass
        with self.connect():
            pass

    def _validate(self, db):
        if [r[0] for r in db.execute('SELECT scope FROM identity')] != [encode(asdict(self.scope))]:
            raise ValueError('scope mismatch')

    @contextmanager
    def connect(self, *, write=False):
        mode = 'rw' if write else 'ro'
        db = sqlite3.connect(self.path.as_uri() + '?mode=' + mode, uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                self._validate(db)
                rules = self.directory.parent / 'privacy.sqlite3'
                if rules.is_file():
                    db.execute('ATTACH DATABASE ? AS privacy', (rules.as_uri() + '?mode=ro',))
                    if db.execute('SELECT client FROM privacy.privacy_config').fetchone()[0] != self.scope.client:
                        raise ValueError('privacy scope mismatch')
                    blocked = {r[0] for r in db.execute('SELECT turn FROM privacy.blocked')}
                else:
                    blocked = None
                db.create_function('blocked', 1, lambda ref: bool(ref and (blocked is None or ref in blocked)))
                yield db
        finally:
            db.close()

    @staticmethod
    def _revision(db):
        return db.execute('SELECT coalesce(max(rev),0) FROM events').fetchone()[0]

    @property
    def revision(self):
        with self.connect() as db:
            return self._revision(db)

    def record(self, claim: Claim, *, event_id, source, kind, value=None, action='fact',
               effective=None, until=None, expected=None, reason=None, aliases=(),
               source_scope=None, fragment='', links=(), delay=0, turn_ref=None, via=''):
        """Trusted ingestion of normalized evidence, never unreviewed chat.
        source is the stable document, fragment its locator, event_id the delivery key.
        """
        if source_scope is not None and source_scope != self.scope:
            raise ValueError('source scope mismatch')
        identifier(event_id)
        identifier(source)
        if expected is not None and (type(expected) is not int or expected < 0):
            raise ValueError('invalid revision')
        if not isinstance(fragment, str) or not isinstance(reason, (str, type(None))):
            raise ValueError('invalid provenance')
        if type(delay) not in (int, float) or not math.isfinite(delay) or delay < 0:
            raise ValueError('invalid delay')
        if action not in ('fact', 'change', 'correct', 'withdraw', 'remove_source'):
            raise ValueError('invalid action')
        if kind not in SOURCES or (action in ('withdraw', 'remove_source') and kind != 'user'):
            raise ValueError('unverified source')
        if action in ('withdraw', 'remove_source'):
            if value is not None:
                raise ValueError('revocation cannot carry a replacement')
        else:
            if not isinstance(value, str) or not value.strip() or len(value) > 4096:
                raise ValueError('missing or invalid fact')
            if kind != REQUIRED.get(claim.attribute, kind):
                raise ValueError('wrong evidence type')
            if kind == 'runtime' and not claim.environment:
                raise ValueError('runtime needs an environment')
            if kind == 'test' and not (claim.build and claim.attempt):
                raise ValueError('test needs build and attempt')
        if action in ('change', 'correct', 'withdraw') and expected is None:
            raise ValueError('revision required')
        if action in ('correct', 'withdraw', 'remove_source') and until is not None:
            raise ValueError('revocation cannot silently expire')
        payload = dict(source=source, fragment=fragment, kind=kind, value=value, reason=reason,
                       via=identifier(via) if via != '' else '',
                       turn_ref=turn_ref,
                       aliases=[identifier(x) for x in aliases], links=[x.key for x in links],
                       until=None if until is None else instant(until))
        signature = fingerprint([claim.key, action, payload, effective])
        with self.connect(write=True) as db:
            prior = db.execute('SELECT rev,request FROM events WHERE id=?', (event_id,)).fetchone()
            if prior:
                if signature != prior['request']:
                    raise ValueError('event id reused for different data')
                return prior['rev']
            head = self._revision(db)
            if expected is not None and head != expected:
                raise ValueError('stale revision')
            now = instant(self.clock())
            start = now if effective is None else instant(effective)
            if action in ('correct', 'remove_source') and start > now:
                raise ValueError('use change for a future decision')
            if until is not None and instant(until) <= start:
                raise ValueError('empty time interval')
            rows = self._events(db, claim)
            if turn_ref and db.execute('SELECT blocked(?)', (turn_ref,)).fetchone()[0]:
                raise PermissionError('excluded source')
            if action not in ('remove_source', 'withdraw') and any(
                    r['action'] == 'remove_source' and r['source'] == source for r in rows):
                raise ValueError('withdrawn source')
            if action == 'fact':
                # Backdated extraction may otherwise re-create a fictitious
                # history after a correction has removed that very value.
                correction = next((r for r in reversed(rows) if r['action'] == 'correct'), None)
                if correction and start < correction['effective'] and correction['value'] != value:
                    raise ValueError('review pre-correction evidence explicitly')
                # Reprocessing cannot supersede a user revision. Select by business
                # time, then revision, even when a future change was registered early.
                controls = [r for r in rows if r['action'] in ('correct', 'withdraw', 'change')
                            and r['effective'] <= start]
                cutoff = max((r['rev'] for r in controls if r['action'] in ('correct', 'withdraw')), default=0)
                protected = max((r for r in controls if r['rev'] >= cutoff),
                                key=lambda r: (r['effective'], r['rev']), default=None)
                if protected and protected['value'] != value:
                    raise ValueError('explicit revision required after correction or withdrawal')
            rev = head + 1
            db.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?,?)',
                       (rev, event_id, claim.key, action, encode(payload), start, now, signature))
            for row in db.execute('SELECT page FROM bindings WHERE claim=?', (claim.key,)):
                self._enqueue(db, row[0], rev, now + (instant(delay) if action == 'fact' else 0))
            return rev

    @staticmethod
    def _enqueue(db, page, rev, due):
        db.execute("UPDATE jobs SET state='superseded' WHERE page=? AND state='pending' AND rev<?",
                   (page, rev))
        db.execute("INSERT OR IGNORE INTO jobs(page,rev,due,state) VALUES (?,?,?,'pending')",
                   (page, rev, due))

    @staticmethod
    def _events(db, claim):
        rows = db.execute("SELECT *, (blocked(json_extract(payload,'$.turn_ref')) OR "
                          "json_extract(payload,'$.source') IN (SELECT source FROM source_holds)) AS excluded "
                          'FROM events WHERE claim=? ORDER BY rev', (claim.key,))
        return [{**dict(row), **json.loads(row['payload'])} for row in rows]

    def excluded_source(self, source):
        """Check turn exclusions before following an external source pointer."""
        with self.connect() as db:
            return bool(db.execute('''SELECT 1 FROM events WHERE json_extract(payload, '$.source')=?
                    AND (blocked(json_extract(payload, '$.turn_ref')) OR action='remove_source') LIMIT 1''',
                                   (source,)).fetchone())

    def _resolve(self, db, claim, at, known, *, checked=None):
        all_rows = self._events(db, claim)
        rows = [r for r in all_rows if r['recorded'] <= known]
        missing = {'status': 'unverified', 'claim': asdict(claim), 'evidence': [],
                   'required': REQUIRED.get(claim.attribute, 'source')}
        # Corrections discard erroneous history. Changes preserve earlier intervals.
        cutoff = max((r['rev'] for r in rows if r['action'] == 'correct'
                      or (r['action'] == 'withdraw' and r['effective'] <= at)), default=0)
        # A withdrawn source must not reappear by backdating a knowledge query.
        removed = {r['source'] for r in all_rows if r['action'] == 'remove_source'}
        rows = sorted((r for r in rows if r['rev'] >= cutoff and r['action'] != 'remove_source'),
                      key=lambda r: (r['effective'], r['rev']))
        past = [r for r in rows if r['effective'] <= at]
        if not past:
            return missing
        latest = past[-1]['effective']
        current = [r for r in past if r['effective'] == latest]
        explicit = [r for r in current if r['action'] != 'fact']
        if explicit:
            current = [explicit[-1]]
        if current[0]['action'] == 'withdraw' and current[0]['excluded']:
            return missing
        if current[0]['action'] == 'withdraw':
            return {**missing, 'status': 'withdrawn', 'event': current[0]['id']}
        def active(r):
            return (not r['excluded'] and r['source'] not in removed
                    and (r['until'] is None or at < r['until']))

        def can_cite(r):
            return (checked is None or not r['source'].startswith('hs-')
                    or checked.get(r['source']) == (claim.key, r['value'], r['kind']))

        # A short result list or a temporary lookup failure cannot settle a
        # known disagreement. Only verified pointers may enter the read trace.
        live = [r for r in current if active(r)]
        values = {r['value'] for r in live}
        if len(values) > 1:
            refs = sorted({r['source'] for r in live if can_cite(r)})
            return {**missing, 'status': 'conflict', 'evidence': refs}
        # Merge older independent support only for the surviving value. Never
        # select a superseded value by the order of an expired or removed tie.
        if not values:
            values = {r['value'] for r in current}
            if len(values) != 1:
                return missing
        for older in reversed(past):
            if older['effective'] >= latest:
                continue
            if older['value'] not in values or older['action'] == 'withdraw':
                break
            if active(older):
                live.insert(0, older)
        valid = [r for r in live if can_cite(r)]
        if not valid:
            return missing
        row = valid[-1]
        # Surviving evidence for the same decision value does not re-register
        # a nickname or relationship from a superseded or unavailable event.
        metadata = claim.attribute != 'decision' or row['id'] == current[-1]['id']
        # Preserve the correction receipt when a second source corroborates it.
        control = next((r for r in reversed(valid) if r['action'] in ('change', 'correct')), row)
        end = next((r['effective'] for r in rows if r['effective'] > at), None)
        if row['until'] is not None:
            end = min(row['until'], end) if end is not None else row['until']
        return dict(status='verified', claim=asdict(claim), value=row['value'],
                    reason=control['reason'] if metadata else None,
                    effective=row['effective'], until=end, recorded=row['recorded'], event=row['id'],
                    evidence=sorted({r['source'] for r in valid}), revision=row['rev'],
                    aliases=row['aliases'] if metadata else [], links=row['links'] if metadata else [],
                    kind=row['kind'], action=control['action'],
                    via=sorted({r['via'] for r in valid if r.get('via')}), authority=control['id'])

    def _for_delivery(self, db, claim, at, known, now, *, checked=None):
        """Keep audit history separate from text eligible for a new answer.

        A past knowledge cutoff cannot undo a subsequent correction or
        withdrawal. Ordinary changes still allow a retrospective comparison.
        """
        if at < now or known < now:
            for row in self._events(db, claim):
                withdrawn = (row['action'] == 'withdraw' and row['effective'] <= now
                             and (at <= row['effective'] or known < row['recorded']))
                corrected = row['action'] == 'correct' and known < row['recorded'] <= now
                if withdrawn or corrected:
                    return dict(status='withdrawn' if withdrawn and not row['excluded'] else 'unverified',
                                claim=asdict(claim), evidence=[], required=REQUIRED.get(claim.attribute, 'source'))
        return self._resolve(db, claim, at, known, checked=checked)

    def resolve(self, claim, *, at=None, known=None):
        with self.connect() as db:
            now = self.clock()
            return self._resolve(db, claim, now if at is None else instant(at),
                                 now if known is None else instant(known))

    def backup(self, target):
        path = Path(target)
        with path.open('xb'):
            pass
        dest = sqlite3.connect(path)
        try:
            with self.connect() as db:
                db.backup(dest)
        finally:
            dest.close()

    @staticmethod
    def _replay_events(current, archive=None, *, allow_erased=False):
        """Yield only current, privacy-filtered rows. The archive proves the prefix.

        A pre-erasure snapshot may differ only where the current event is an
        approved, excluded tombstone. Never import a replacement from backup.
        """
        query = "SELECT *, blocked(json_extract(payload,'$.turn_ref')) FROM events ORDER BY rev"
        old = archive.execute('SELECT * FROM events ORDER BY rev') if archive is not None else iter(())
        for index, row in enumerate(current.execute(query), 1):
            if row['rev'] != index:
                raise ValueError('noncontiguous event history')
            event, blocked = tuple(row[:-1]), row[-1]
            rev, key, claim, action, payload, start, stamp, request = event
            filtered = erased_payload(payload, start) if blocked else payload
            prior = next(old, None)
            if prior is not None and prior != event:
                if not (allow_erased and blocked and payload == filtered and len(prior) == len(event)
                        and prior[:4] == event[:4] and prior[5:] == event[5:]
                        and erased_payload(prior[4], start) == filtered):
                    raise ValueError('divergent backup')
            yield rev, key, claim, action, filtered, start, stamp, request
        if next(old, None) is not None:
            raise ValueError('divergent backup')

    def restore(self, backup, new_home, *, expected, erased_backup_sha256=None):
        """Recover into a new bank only. Publish identity last in the same
        transaction as replay, using this independent authoritative ledger.

        For a pre-erasure backup the host must supply the byte digest recorded
        when the backup was sealed. Default recovery requires exact equality.
        """
        directory = self.scope.directory(new_home)
        directory.mkdir(parents=True, exist_ok=False)
        target = directory / 'ledger.sqlite3'
        path = Path(backup).resolve(strict=True)
        if erased_backup_sha256 is not None:
            # Inspect exactly the sealed bytes, not a later file replacement
            # or records from a sidecar WAL. Keep the old bodies off disk.
            data = path.read_bytes()
            if type(erased_backup_sha256) is not str or hashlib.sha256(data).hexdigest() != erased_backup_sha256:
                raise ValueError('unverified backup digest')
            old = sqlite3.connect(':memory:')
        else:
            old = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
        dest = sqlite3.connect(target)
        try:
            if erased_backup_sha256 is not None:
                old.deserialize(data)
                old.execute('PRAGMA query_only=ON')
            dest.executescript(SCHEMA)
            with self.connect(write=True) as db, old, dest:
                old.execute('BEGIN')
                self._validate(old)
                if expected != self._revision(db) or self._revision(old) > expected:
                    raise ValueError('unknown recovery head')
                dest.execute('BEGIN IMMEDIATE')
                dest.executemany('INSERT INTO events VALUES (?,?,?,?,?,?,?,?)', self._replay_events(
                    db, old, allow_erased=erased_backup_sha256 is not None))
                dest.executemany('INSERT INTO source_holds VALUES (?,?)', db.execute('SELECT * FROM source_holds'))
                dest.executemany('INSERT INTO usage VALUES (?,?,?,?)', db.execute('SELECT * FROM usage'))
                dest.executemany('INSERT INTO worker VALUES (?,?,?)', db.execute('SELECT * FROM worker WHERE slot=0'))
                dest.executemany('INSERT INTO bindings VALUES (?,?)', db.execute('SELECT * FROM bindings'))
                for page, in db.execute('SELECT DISTINCT page FROM bindings'):
                    self._enqueue(dest, page, expected, self.clock())
                dest.execute('INSERT INTO identity VALUES (?)', (encode(asdict(self.scope)),))
        finally:
            old.close()
            dest.close()
        return Ledger(new_home, self.scope, clock=self.clock)
