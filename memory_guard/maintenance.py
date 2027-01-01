"""An opt-in, single-bank maintenance step. No daemon or default network client."""
import sqlite3
import uuid
from contextlib import closing, ExitStack
from dataclasses import replace

from .ledger import fingerprint, identifier
from .pages import Pages, Snapshot


_NO_READBACK = object()


class CrossProjectPublication(ValueError):
    """A candidate, write receipt or independent readback identifies another project."""


class Maintenance:
    def __init__(self, ledger, *, daily_limit, per_refresh, lease=300, active_pages=None):
        if any(type(n) is not int or n <= 0 for n in (daily_limit, per_refresh, lease)):
            raise ValueError('positive limits required')
        self.pages = Pages(ledger)
        self.db = ledger
        self.daily = daily_limit
        self.maximum = per_refresh
        self.lease = lease
        if active_pages is not None and not callable(active_pages):
            raise ValueError('expected a host activity lookup')
        self._active_pages = active_pages

    def _ordered(self, jobs):
        # The host owns task-to-page attribution. It is a scheduling hint,
        # never permission to add a page, bypass its due time or read a task.
        if self._active_pages is None:
            return jobs
        try:
            active = self._active_pages()
            if type(active) is not tuple:
                raise ValueError('expected an immutable page list')
            active = {identifier(page) for page in active}
        except Exception:
            # Activity is only a ranking hint. Its absence must not disable
            # ordinary authorized maintenance or change read-time guards.
            return jobs
        urgent = set()
        with self.db.connect() as db:
            for job in jobs:
                if job['page'] not in active:
                    continue
                # A correction in obsolete history cannot raise priority.
                # Read-time invalidation still protects unpublishable pages.
                facts = self.pages._project(db, job['page'])
                if any(row['status'] == 'verified' and row.get('action') == 'correct' for row in facts):
                    urgent.add(job['page'])
        # Stable sort preserves Pages' existing due/revision order per group.
        return sorted(jobs, key=lambda job: job['page'] not in urgent)

    def usage(self):
        with self.db.connect() as db:
            day = int(self.db.clock() // 86400)
            return dict(db.execute('''SELECT coalesce(sum(tokens),0) AS charged,
                       count(*) AS requests, coalesce(sum(1-settled),0) AS uncertain
                       FROM usage WHERE day=?''', (day,)).fetchone())

    def paused(self):
        with self.db.connect() as db:
            return bool(db.execute("SELECT 1 FROM worker WHERE slot=0").fetchone())

    def _stop(self, reason):
        with self.db.connect(write=True) as db:
            db.execute('INSERT OR REPLACE INTO worker VALUES(0,?,0)', (reason,))

    def _legacy_lock(self, resources, legacy):
        # An old callback can still write after its lease expires. A separate
        # empty SQLite file keeps that writer exclusive without blocking user
        # corrections. The OS releases this lock even on abrupt process death.
        # The ledger write transaction serializes first use with every claim.
        path = self.db.directory / 'maintenance-writer.sqlite3'
        if not legacy and not path.exists():
            return True
        lock = resources.enter_context(closing(sqlite3.connect(path, timeout=0)))
        try:
            lock.execute('BEGIN IMMEDIATE')
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return False
        if not legacy:
            lock.rollback()  # Preparation can overlap another preparation.
        return True

    def _check(self, db, draft, job, *, ticket=None):
        if db.execute('SELECT 1 FROM worker WHERE slot=0').fetchone():
            return 'paused'
        if not db.execute("SELECT 1 FROM jobs WHERE page=? AND rev=? AND state='pending'",
                          (draft.page, job['rev'])).fetchone():
            return 'superseded'
        facts = self.pages._project(db, draft.page)
        if (not facts or any(x['status'] != 'verified' for x in facts)
                or draft.content != '\n'.join(self.pages.statement(x) for x in facts)
                or draft.references != tuple(sorted({s for x in facts for s in x['evidence']}))):
            return 'evidence_changed'
        if ticket and not db.execute('SELECT 1 FROM worker WHERE slot=1 AND ticket=? AND expires>?',
                                     (ticket, self.db.clock())).fetchone():
            return 'expired'

    def _settle(self, day, ticket, tokens):
        # A count outside SQLite's signed integer range cannot be settled.
        if type(tokens) is not int or not 0 <= tokens < 2**63:
            self._stop('unverified_usage')
            raise ValueError('unverified usage')
        with self.db.connect(write=True) as db:
            db.execute('UPDATE usage SET tokens=?,settled=1 WHERE day=? AND job=?', (tokens, day, ticket))
            if tokens > self.maximum:
                db.execute("INSERT OR REPLACE INTO worker VALUES(0,'over_budget',0)")
        if tokens > self.maximum:
            raise ValueError('provider exceeded refresh budget')

    def _scope(self, draft, written, readback=_NO_READBACK, *, usage=None):
        # A malformed write receipt must not hide a foreign independent readback.
        incident = None
        for stage, item in (('publication', written), ('readback', readback)):
            if isinstance(item, Snapshot) and (item.client, item.project) != (draft.client, draft.project):
                incident = CrossProjectPublication(f'{stage} scope mismatch')
                break
        # Settle once even for rejected results. Keep the billing pause and
        # its cause, but let the trial latch a concurrent safety incident.
        if usage is not None:
            try:
                self._settle(*usage)
            except Exception as error:
                if incident is not None:
                    raise incident from error
                raise
        if incident is not None:
            self._stop('wrong_scope')
            raise incident
        if not isinstance(written, Snapshot) or (written.page, written.revision, written.name) != (
                draft.page, draft.revision, draft.name):
            self._stop('wrong_scope')
            raise ValueError('publication scope mismatch')
        if readback is not _NO_READBACK and (not isinstance(readback, Snapshot) or readback.page != draft.page):
            self._stop('wrong_scope')
            raise ValueError('readback scope mismatch')

    def step(self, publish=None, *, name='项目状态', prepare=None, commit=None):
        """Run one job. Choose one of these two host protocols.

        prepare(draft, maximum_tokens, key) returns (candidate, total_tokens)
        without writing the page. commit(candidate, key) runs only after a
        fresh check under the ledger write lock. It must be short, synchronous,
        non-reentrant, idempotent and return (written, independent_readback).
        Never schedule a deferred write. An external service with additional
        writers must enforce its own conditional write at the destination.

        The legacy publish(draft, maximum_tokens, key) returns (written,
        independent_readback, total_tokens). It cannot cancel an in-flight
        write, so use it only for simulations or revision-aware destinations.
        Both protocols must enforce the cap. Missing usage keeps the reservation.
        """
        if publish is None:
            if not callable(prepare) or not callable(commit):
                raise ValueError('expected both prepare and commit')
        elif not callable(publish) or prepare is not None or commit is not None:
            raise ValueError('choose one publication protocol')
        if self.paused():
            return 'paused'
        jobs = self.pages.pending(due_only=True)
        if not jobs:
            return 'idle'
        jobs = self._ordered(jobs)
        for job in jobs:
            draft = self.pages.draft(job['page'], name)
            if draft:
                break
        else:
            return 'missing_evidence'
        from .validator import check_candidate
        if check_candidate(draft.name, draft.content):
            return 'contradiction'
        with ExitStack() as resources:
            return self._run(job, draft, publish, prepare, commit, resources)

    def _run(self, job, draft, publish, prepare, commit, resources):
        ticket = uuid.uuid4().hex
        key = fingerprint([draft.client, draft.project, draft.page, job['rev'], draft.content, draft.references])
        with self.db.connect(write=True) as db:
            now = self.db.clock()
            day = int(now // 86400)
            previous = db.execute('SELECT expires FROM worker WHERE slot=1').fetchone()
            if previous and previous[0] > now:
                return 'busy'
            if reason := self._check(db, draft, job):
                return reason
            usage = db.execute('SELECT coalesce(sum(tokens),0) FROM usage WHERE day=?', (day,)).fetchone()[0]
            if usage + self.maximum > self.daily:
                return 'deferred'
            if (publish is not None or previous) and not self._legacy_lock(resources, publish is not None):
                return 'busy'
            db.execute('INSERT OR REPLACE INTO worker VALUES(1,?,?)', (ticket, now + self.lease))
            db.execute('INSERT INTO usage VALUES(?,?,?,0)', (day, ticket, self.maximum))
            # Persist the pending state before any operation that might change
            # the remote page, including one interrupted by process death.
            db.execute("UPDATE pages SET status='stale' WHERE page=?", (draft.page,))
        result = 'interrupted'
        try:
            if publish is not None:
                written, readback, tokens = publish(draft, self.maximum, key)
                self._scope(draft, written, readback, usage=(day, ticket, tokens))
            else:
                candidate, tokens = prepare(draft, self.maximum, key)
                self._scope(draft, candidate, usage=(day, ticket, tokens))
                if replace(candidate, refreshed='') != draft:
                    result = 'unverified_text'
                    return result
                with self.db.connect(write=True) as db:
                    result = self._check(db, draft, job, ticket=ticket)
                    if result:
                        return result
                    written, readback = commit(candidate, key)
                self._scope(draft, written, readback)
            result = self.pages.verify(written, readback, ticket=ticket)
            return result
        except BaseException as error:
            result = type(error).__name__
            raise
        finally:
            with self.db.connect(write=True) as db:
                if result != 'verified' and publish is not None:
                    # A late legacy callback could have written over a newer
                    # snapshot. Repair the latest job, never revive the old one.
                    db.execute("UPDATE pages SET status='stale' WHERE page=?", (draft.page,))
                    db.execute("UPDATE jobs SET state='pending',reason=?,due=min(due,?) WHERE page=? "
                               "AND rev=(SELECT max(rev) FROM jobs WHERE page=?)",
                               (result, self.db.clock(), draft.page, draft.page))
                elif result != 'verified':
                    db.execute("UPDATE jobs SET reason=? WHERE page=? AND rev=? AND state='pending' "
                               "AND EXISTS(SELECT 1 FROM worker WHERE slot=1 AND ticket=?)",
                               (result, draft.page, job['rev'], ticket))
                db.execute('DELETE FROM worker WHERE ticket=?', (ticket,))
