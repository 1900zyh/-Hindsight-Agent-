"""Post-write verification for materialized Hindsight mental models.

Only the structured projection, never arbitrary prose, is eligible for injection.
The host must supply an independent readback, not a candidate preview.
"""
from dataclasses import asdict, dataclass
import json

from .ledger import Claim, fingerprint, identifier


@dataclass(frozen=True)
class Snapshot:
    client: str
    project: str
    page: str
    revision: int
    name: str
    content: str
    refreshed: str
    references: tuple[str, ...]


class Pages:
    def __init__(self, ledger):
        self.ledger = ledger

    def register(self, page, claims):
        identifier(page)
        keys = {claim.key for claim in claims}
        if not keys:
            raise ValueError('page needs required evidence')
        with self.ledger.connect(write=True) as db:
            previous = set(self._keys(db, page))
            if previous and keys != previous:
                raise ValueError('different claim set requires a new page identity')
            db.executemany('INSERT OR IGNORE INTO bindings VALUES (?,?)', [(page, k) for k in keys])
            self.ledger._enqueue(db, page, self.ledger._revision(db), self.ledger.clock())

    @staticmethod
    def _keys(db, page):
        return [r[0] for r in db.execute('SELECT claim FROM bindings WHERE page=? ORDER BY claim', (page,))]

    def _scheduled(self, page):
        """Restrict maintenance side effects without relaxing read-time invalidation."""
        return True

    def reconcile(self):
        # A scheduled change, expiration or removal can invalidate a previously
        # published projection even when no new event was delivered.
        with self.ledger.connect(write=True) as db:
            for row in db.execute("SELECT page,evidence FROM pages WHERE status='verified'").fetchall():
                page = row['page']
                if not self._scheduled(page):
                    continue
                if row['evidence'] != fingerprint(self._project(db, page)):
                    db.execute("UPDATE pages SET status='stale' WHERE page=?", (page,))
                    db.execute("UPDATE jobs SET state='pending',reason='evidence_changed' "
                               "WHERE page=? AND state='verified' AND rev="
                               "(SELECT max(rev) FROM jobs WHERE page=?)", (page, page))

    def pending(self, *, due_only=False):
        self.reconcile()
        with self.ledger.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM jobs WHERE state='pending' ORDER BY due,rev")
                    if self._scheduled(r['page']) and (not due_only or r['due'] <= self.ledger.clock())]

    def _project(self, db, page):
        now = self.ledger.clock()
        return [self.ledger._resolve(db, Claim(**json.loads(k)), now, now) for k in self._keys(db, page)]

    @staticmethod
    def statement(item):
        return Claim(**item['claim']).label() + ' = ' + item['value']

    def draft(self, page, name):
        """Generate verifiable statements. Pending claims are not publishable."""
        return self.draft_with_facts(page, name)[0]

    def draft_with_facts(self, page, name):
        """Give the bound validator the same local projection used to render the draft."""
        with self.ledger.connect() as db:
            facts = self._project(db, page)
            if not facts or any(x['status'] != 'verified' for x in facts):
                return None, ()
            draft = Snapshot(**asdict(self.ledger.scope), page=page, name=name,
                             revision=self.ledger._revision(db), refreshed='',
                             content='\n'.join(self.statement(x) for x in facts),
                             references=tuple(sorted({src for x in facts for src in x['evidence']})))
            return draft, facts

    def invalidate(self, snapshot, reason, *, sources=()):
        """Quarantine disputed sources even for reads outside the page cache."""
        if (snapshot.client, snapshot.project) != (self.ledger.scope.client, self.ledger.scope.project):
            raise ValueError('wrong bank')
        identifier(reason)
        with self.ledger.connect(write=True) as db:
            latest = db.execute('SELECT max(rev) FROM jobs WHERE page=?', (snapshot.page,)).fetchone()[0]
            prior = db.execute('SELECT rev FROM pages WHERE page=?', (snapshot.page,)).fetchone()
            if latest is None:
                raise ValueError('unregistered page')
            if (snapshot.revision < latest or snapshot.revision > self.ledger._revision(db)
                    or prior and snapshot.revision < prior[0]):
                return 'superseded'
            for source in sources:
                db.execute('''INSERT OR REPLACE INTO source_holds SELECT ?,? WHERE EXISTS (
                    SELECT 1 FROM bindings b JOIN events e USING(claim)
                    WHERE b.page=? AND json_extract(e.payload,'$.source')=?)''',
                           (identifier(source), reason, snapshot.page, source))
            db.execute("UPDATE pages SET status='stale' WHERE page=?", (snapshot.page,))
            db.execute("UPDATE jobs SET state='pending',reason=? WHERE page=? AND rev=?",
                       (reason, snapshot.page, latest))
            return reason

    def verify(self, draft, readback, *, observations=None, rechecked=(), ticket=None):
        """Compare canonical content, server timestamp and same-bank references.
        observations is a resolver returning original source IDs within this bank.
        """
        # Avoid importing the optional Hindsight service and initializing its
        # process-wide configuration when using a read-only client.
        from .validator import check_candidate
        if (draft.client, draft.project) != (self.ledger.scope.client, self.ledger.scope.project):
            raise ValueError('wrong bank')
        if draft.page != readback.page or (readback.client, readback.project) != (draft.client, draft.project):
            raise ValueError('wrong readback')
        sources = set()
        for ref in readback.references:
            originals = tuple(observations(self.ledger.scope, ref)) if observations else ()
            sources.update(originals or (ref,))
        rechecked = set(rechecked)
        if rechecked - sources:
            raise ValueError('unreferenced evidence')
        with self.ledger.connect(write=True) as db:
            if ticket is not None and not db.execute('SELECT 1 FROM worker WHERE slot=1 AND ticket=? AND expires>?',
                                                     (ticket, self.ledger.clock())).fetchone():
                return 'expired'
            if not self._keys(db, draft.page):
                raise ValueError('unregistered page')
            latest = db.execute('SELECT max(rev) FROM jobs WHERE page=?', (draft.page,)).fetchone()[0]
            prior = db.execute('SELECT rev FROM pages WHERE page=?', (draft.page,)).fetchone()
            if (draft.revision < latest or draft.revision > self.ledger._revision(db)
                    or prior and draft.revision < prior[0]):
                return 'superseded'
            db.execute('SAVEPOINT recheck')
            db.executemany('DELETE FROM source_holds WHERE source=?', ((ref,) for ref in rechecked))
            facts = self._project(db, draft.page)
            reason = ''
            if not draft.refreshed or draft != readback:
                reason = 'readback_mismatch'
            elif any(x['status'] != 'verified' for x in facts):
                reason = 'missing_evidence'
            elif (any(not sources.intersection(x['evidence']) for x in facts)
                  or sources - {s for x in facts for s in x['evidence']}):
                reason = 'invalid_reference'
            elif check_candidate(draft.name, draft.content, facts=facts):
                reason = 'contradiction'
            elif draft.content.strip() != '\n'.join(self.statement(x) for x in facts):
                reason = 'unverified_text'
            if reason:
                db.execute('ROLLBACK TO recheck')
                db.execute("UPDATE jobs SET state='pending',reason=? WHERE page=? AND rev=?",
                           (reason, draft.page, latest))
                db.execute("UPDATE pages SET status='stale' WHERE page=?", (draft.page,))
                return reason
            db.execute('INSERT OR REPLACE INTO pages VALUES (?,?,?,?,?,?)',
                       (draft.page, draft.revision, fingerprint(asdict(readback)), draft.refreshed,
                        fingerprint(facts), 'verified'))
            db.execute("UPDATE jobs SET state='verified',reason='' WHERE page=? AND rev=?",
                       (draft.page, latest))
            return 'verified'

    def current(self, snapshot):
        """A changed page or missing source falls back to the live facts only."""
        from .validator import check_candidate

        if (snapshot.client, snapshot.project) != (self.ledger.scope.client, self.ledger.scope.project):
            raise ValueError('wrong bank')
        with self.ledger.connect() as db:
            facts = self._project(db, snapshot.page)
            row = db.execute('SELECT * FROM pages WHERE page=?', (snapshot.page,)).fetchone()
            valid = bool(row and row['status'] == 'verified' and row['digest'] == fingerprint(asdict(snapshot))
                         and row['evidence'] == fingerprint(facts)
                         and not check_candidate(snapshot.name, snapshot.content, facts=facts))
            return {'verified': valid, 'facts': facts,
                    'context': '\n'.join(self.statement(x) for x in facts if x['status'] == 'verified')}

    def progress(self, event_id):
        self.reconcile()
        with self.ledger.connect() as db:
            event = db.execute('SELECT * FROM events WHERE id=?', (event_id,)).fetchone()
            if event is None:
                raise KeyError('missing event')
            jobs = [dict(r) for r in db.execute('''SELECT j.* FROM jobs j JOIN bindings b ON j.page=b.page
                WHERE b.claim=? AND j.rev>=? AND j.rev=(SELECT max(rev) FROM jobs WHERE page=j.page)
                ORDER BY j.rev''',
                                               (event['claim'], event['rev']))]
            fact = self.ledger._resolve(db, Claim(**json.loads(event['claim'])),
                                        self.ledger.clock(), self.ledger.clock())
            # An absent replacement does not bring back the superseded value.
            # Report availability and effective invalidation independently.
            return {'saved': True, 'old_disabled': event['action'] in ('correct', 'withdraw')
                    and event['effective'] <= self.ledger.clock(), 'current_status': fact['status'],
                    'pages_verified': bool(jobs) and all(j['state'] == 'verified' for j in jobs), 'jobs': jobs}
