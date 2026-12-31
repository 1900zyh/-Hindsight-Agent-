"""Narrow, offline remediation for previously captured Hindsight 1.4.1 embeddings.

A trusted operator supplies the stopped, dedicated single-bank copy, the original
reviewed source and the exact trace IDs attributed to that source. No connection
string, discovery by keyword, shared tenant, prompt or tool entry point. Null-bank
rows require separate provenance captured by the host. Keep only hashes for review.
The caller must check all other layers and unaccounted traces independently.
"""
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from uuid import UUID, uuid4

from .hindsight import SourceSpec
from .ledger import Ledger, fingerprint
from .privacy import PrivacyStore
from .turns import turn_key


@dataclass(frozen=True)
class TraceReview:
    source: str
    scope: str
    turn: str
    bank: str
    database: str
    rows: tuple[tuple[str, str, str], ...]
    unassigned: tuple[str, ...]
    authority: str
    previous: str
    nonce: str


def _check(test, reason):
    if not test:
        raise ValueError(reason)


def _ids(values):
    keys = tuple(sorted(str(UUID(str(k))) for k in values))
    _check(len(keys) == len(set(keys)) and len(keys) <= 500, 'invalid trace selection')
    return keys


async def _identity(conn, spec):
    # This restricted adapter is for an offline copy with one public schema.
    # Physical clones share system identifiers and relation OIDs. Bind approval
    # to this server lifetime and directory, retaining only the final digest.
    row = await conn.fetchrow('''SELECT current_database(), current_schema(),
        'public.llm_requests'::regclass::oid, (pg_control_system()).system_identifier,
        ARRAY(SELECT bank_id FROM public.banks ORDER BY bank_id),
        current_setting('data_directory'), extract(epoch FROM pg_postmaster_start_time())::text''')
    _check(row[1] == 'public' and row[4] == [spec.bank_id], 'requires dedicated project copy')
    return fingerprint(list(row))


_WHEN = re.compile(r' \(happened in (?:January|February|March|April|May|June|July|August|'
                   r'September|October|November|December) [0-9]{4}\)')


def _redact(text, spec, record):
    """Recognize whole embedded records, including the engine's bounded wrappers."""
    line = spec.line
    if line not in text:
        return text
    if text == line:
        return '[withdrawn]'
    # A timestamp can be appended to a retained document. An arbitrary suffix
    # (e.g. a different edition of the same build) is not an exact match.
    if (record['scope'] == 'embedding_document' and record['metadata'].get('document_id') == spec.document_id
            and text.startswith(line) and _WHEN.fullmatch(text[len(line):])):
        return '[withdrawn]' + text[len(line):]
    if (record['scope'] == 'embedding_document' and
            record.get('operation') in ('mental_model_write', 'refresh_mental_model')):
        # A page title is part of the reviewed input. Never accept an arbitrary
        # prefix, such as another component whose name ends in this subject.
        for lead in (spec.document_id + ' ', spec.document_id + ' Previous '):
            if text in (lead + line, lead + line + '\n', lead + line + '\r\n'):
                return lead + '[withdrawn]' + text[len(lead + line):]
    # A consolidation embedding can concatenate several canonical statements.
    # Only support complete, unambiguous sentences and keep siblings intact.
    if (record['scope'] == 'embedding_document' and not record.get('operation')
            and text.endswith('.') and '. ' not in line and len(text.splitlines()) == 1):
        parts = text[:-1].split('. ')
        if (len(parts) > 1 and line in parts and all(s.count(' = ') == 1
                and ' / ' in s.partition(' = ')[0] and s.partition(' = ')[2] for s in parts)):
            return '. '.join('[withdrawn]' if s == line else s for s in parts) + '.'
    raise ValueError('no exact source fragment')


def _change(row, spec, unassigned):
    bank, key = row['bank_id'], str(row['id'])
    _check((bank == spec.bank_id and key not in unassigned) or
           (bank is None and key in unassigned), 'unreviewed provenance')
    _check(row['scope'] in ('embedding_document', 'embedding_query'), 'unsupported trace kind')
    record = json.loads(row['body'])
    _check(isinstance(record, dict) and record.get('scope') == row['scope'] and
           record.get('bank_id') == bank and record.get('id') == key, 'trace identity mismatch')
    metadata = record.get('metadata')
    scope = dict(document_id=spec.document_id, revision=spec.revision, client=spec.scope.client,
                 source_client=spec.scope.client, project_id=spec.scope.project,
                 project=spec.scope.project, bank_id=spec.bank_id)
    _check(isinstance(metadata, dict) and all(metadata.get(k, v) == v for k, v in scope.items()),
           'different document or scope')
    payload = record.get('input')
    _check(isinstance(payload, dict) and set(payload) == {'texts'} and isinstance(payload['texts'], list)
           and all(isinstance(s, str) for s in payload['texts']), 'unsupported trace input')
    _check(sum(text.count(spec.line) for text in payload['texts']) <= 1, 'ambiguous repeated source')
    values = [_redact(text, spec, record) for text in payload['texts']]
    _check(payload['texts'] != values, 'no exact source fragment')
    changed = {**record, 'input': {'texts': values}}
    escaped = json.dumps(spec.line, ensure_ascii=False)[1:-1]
    _check(escaped not in json.dumps(changed, ensure_ascii=False), 'unhandled source occurrence')
    return changed['input'], (key, fingerprint(record), fingerprint(changed))


async def _rows(conn, keys, *, lock=False):
    statement = '''SELECT id,bank_id,scope,to_jsonb(r)::text AS body
        FROM public.llm_requests r WHERE id=ANY($1::uuid[]) ORDER BY id'''
    rows = await conn.fetch(statement + (' FOR UPDATE' if lock else ''), [UUID(k) for k in keys])
    _check(tuple(str(r['id']) for r in rows) == keys, 'trace set changed')
    return rows


def _binding(ledger: Ledger, spec, privacy, turn_id, *, excluded):
    _check(ledger.scope == spec.scope and privacy.client == spec.scope.client, 'wrong project')
    path = ledger.directory.parent / 'privacy.sqlite3'
    opened = next(r[2] for r in privacy._db.execute('PRAGMA database_list') if r[1] == 'main')
    _check(path.resolve(strict=True) == path == Path(opened).resolve(strict=True), 'wrong privacy authority')
    identities = [(p.stat().st_dev, p.stat().st_ino) for p in (ledger.path, path)]
    _check(all(inode for _, inode in identities), 'unknown local authority')
    ref = privacy.turn_ref(turn_key(spec.scope.project, turn_id))
    with ledger.connect() as db:
        refs = db.execute('''SELECT DISTINCT claim,json_extract(payload,'$.turn_ref') FROM events
            WHERE json_extract(payload,'$.source')=?''', (spec.source,))
        _check([tuple(r) for r in refs] == [(spec.claim.key, ref)], 'ambiguous or missing source owner')
        if excluded and not db.execute('SELECT blocked(?)', (ref,)).fetchone()[0]:
            raise PermissionError('local exclusion missing')
        if excluded and not db.execute('SELECT 1 FROM privacy.blocked WHERE turn=?', (ref,)).fetchone():
            raise PermissionError('exclusion not committed')
    return ref, fingerprint(identities)


def _last_review(db, source):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='trace_reviews'").fetchone():
        return ''
    row = db.execute('SELECT receipt FROM trace_reviews WHERE source=?', (source,)).fetchone()
    return row[0] if row else ''


def _consume(privacy, review, approved):
    # Commit independently before dispatch. A failed or interrupted PostgreSQL
    # write needs another review. A lost success permits a read-only retry.
    with privacy._write():
        db = privacy._db
        _check(db.execute('SELECT 1 FROM blocked WHERE turn=?', (review.turn,)).fetchone(), 'exclusion lost')
        if _last_review(db, review.source) != review.previous:
            raise PermissionError('trace approval already used or superseded')
        db.execute('CREATE TABLE IF NOT EXISTS trace_reviews(source TEXT PRIMARY KEY, receipt TEXT NOT NULL)')
        db.execute('INSERT OR REPLACE INTO trace_reviews VALUES(?,?)', (review.source, approved))


async def _unaccounted(conn, spec, keys):
    # A residual outside the reviewed set stops this operation. Never expand
    # its scope by matching text. Do not read out unrelated rows or identifiers.
    escaped = json.dumps(spec.line, ensure_ascii=False)[1:-1]
    return await conn.fetchval('''SELECT EXISTS (SELECT FROM public.llm_requests r
        WHERE NOT (r.id=ANY($1::uuid[])) AND strpos(to_jsonb(r)::text, $2)>0)''',
                               [UUID(k) for k in keys], escaped)


async def review_traces(conn, spec: SourceSpec, privacy: PrivacyStore, turn_id, keys, *, ledger, unassigned=()):
    """Prepare opaque before/after receipts on a read-only connection for approval."""
    keys, extra = _ids(keys), _ids(unassigned)
    _check(keys and set(extra) <= set(keys) and privacy.client == spec.scope.client, 'invalid scope')
    _check(spec.line == f'{spec.claim.label()} = {spec.value}', 'requires an exact canonical record')
    _check(all(' / ' not in s and ' = ' not in s for s in asdict(spec.claim).values()),
           'ambiguous claim label')
    ref, authority = _binding(ledger, spec, privacy, turn_id, excluded=False)
    previous = _last_review(privacy._db, spec.source)
    _check(await conn.fetchval('SHOW transaction_read_only') == 'on', 'requires a read-only review')
    database = await _identity(conn, spec)
    rows = tuple(_change(r, spec, extra)[1] for r in await _rows(conn, keys))
    _check(previous == _last_review(privacy._db, spec.source), 'another review was used')
    return TraceReview(spec.source, spec.scope.client, ref, spec.bank_id, database, rows, extra,
                       authority, previous, uuid4().hex)


async def apply_review(conn, spec: SourceSpec, privacy: PrivacyStore, turn_id, review: TraceReview, *,
                       ledger, approved=None, offline=False):
    """Apply only the reviewed change to an already excluded turn. Retry is idempotent.

    The trusted host, not a model, must authorize fingerprint(asdict(review)).
    A receipt here proves only the selected rows. It never certifies erasure.
    """
    if (offline is not True or not isinstance(review, TraceReview) or type(approved) is not str
            or approved != fingerprint(asdict(review))):
        raise PermissionError('explicit approval of this offline review required')
    key = turn_key(spec.scope.project, turn_id)
    if (privacy.client != spec.scope.client or privacy.allowed(key)
            or (spec.source, spec.scope.client, privacy.turn_ref(key), spec.bank_id) != (
                review.source, review.scope, review.turn, review.bank)):
        raise PermissionError('scope or exclusion changed')
    _, authority = _binding(ledger, spec, privacy, turn_id, excluded=True)
    _check(authority == review.authority, 'local authority changed')
    return await _apply_rows(conn, spec, privacy, review)


async def _cascade_rows(conn, bank, keys):
    # These exact, independently reviewed rows belong to the engine's pending
    # document cascade. They must stay unmodified until that transaction.
    if not keys:
        return ()
    rows = await _rows(conn, keys)
    _check(all(row['bank_id'] == bank for row in rows), 'different bank')
    return tuple((str(r['id']), fingerprint(json.loads(r['body']))) for r in rows)


async def _apply_rows(conn, spec, privacy, review, *, cascade=(), before_edit=None):
    """One transaction, entered only after verification of the host's approval."""
    keys = _ids(k for k, _, _ in review.rows)
    reserved = _ids(k for k, _ in cascade)
    _check(not set(reserved).intersection(keys), 'overlapping trace plans')
    approved = fingerprint(asdict(review))
    _check(keys and not conn.is_in_transaction(), 'separate transaction required')
    count = 0
    async with conn.transaction():
        await conn.execute('LOCK TABLE public.banks IN SHARE MODE NOWAIT')
        await conn.execute('LOCK TABLE public.llm_requests IN SHARE ROW EXCLUSIVE MODE NOWAIT')
        _check(await _identity(conn, spec) == review.database, 'database changed')
        _check(await _cascade_rows(conn, spec.bank_id, reserved) == cascade, 'cascade changed')
        _check(await _unaccounted(conn, spec, keys + reserved) is False, 'unreviewed trace remains')
        records = await _rows(conn, keys, lock=True)
        if before_edit is not None:
            # Joint review preflights every row under the table lock before
            # committing even the local exclusion. No partial plan may start.
            for row, signature in zip(records, review.rows, strict=True):
                _check(_change(row, spec, review.unassigned)[1] == signature, 'trace changed since review')
            before_edit()
        for row, signature in zip(records, review.rows, strict=True):
            current = fingerprint(json.loads(row['body']))
            if current == signature[2]:
                continue
            _check(current == signature[1], 'trace changed since review')
            payload, pair = _change(row, spec, review.unassigned)
            _check(pair == signature, 'different trace edit')
            if not count:
                _consume(privacy, review, approved)
            status = await conn.execute('''UPDATE public.llm_requests SET input=$1::jsonb
                WHERE id=$2 AND bank_id IS NOT DISTINCT FROM $3''',
                                        json.dumps(payload, ensure_ascii=False), row['id'], row['bank_id'])
            _check(status == 'UPDATE 1', 'trace update failed')
            count += 1
        for row, signature in zip(await _rows(conn, keys), review.rows, strict=True):
            _check(fingerprint(json.loads(row['body'])) == signature[2], 'trace verification failed')
        _check(await _cascade_rows(conn, spec.bank_id, reserved) == cascade, 'cascade changed')
        _check(await _unaccounted(conn, spec, reserved) is False, 'trace verification failed')
    return dict(reviewed=len(keys), changed=count, already_redacted=len(keys) - count,
                unassigned=len(review.unassigned), requires_independent_scan=True)
