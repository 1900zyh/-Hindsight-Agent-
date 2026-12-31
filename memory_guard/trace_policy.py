"""Database-side trace minimization for a disposable Hindsight 1.4.1 copy.

Only an operator of a stopped, fresh single-bank test database should call the
installer. Approval binds to the reviewed database lifetime and known policy.
This covers persisted normal recorder rows, including unassigned rows. It does
not protect application memory, logs, provider calls, preexisting copies, or
intentional encodings in retained technical identifiers and counters. Model and
provider pseudonyms allow grouping and can be matched against known names.
"""
from dataclasses import asdict, dataclass
import re

from .ledger import fingerprint


@dataclass(frozen=True)
class TracePolicyReview:
    bank: str
    database: str
    policy: str


_TEST_DB = re.compile(r'test_[0-9a-f]{32}')
_BANK = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')
_UUID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
_PSEUDONYM = 'sha256:[0-9a-f]{64}'
_ENUMS = {
    'status': ('success', 'error'),
    'operation': ('recall', 'retain', 'reflect', 'consolidation', 'consolidation_dedup',
                  'mental_model_delta_ops', 'mental_model_write', 'refresh_mental_model'),
    'scope': ('embedding_document', 'embedding_query', 'rerank', 'decision_recall_dedup',
              'decision_recall_rerank', 'decision_consolidation_triage', 'retain_extract_facts',
              'reflect', 'reflect_structured', 'reflect_tool_call', 'final_rewrite', 'memory_think',
              'consolidation_dedup', 'mental_model_delta_ops', 'mental_model_retraction_ops', 'verification'),
}
_PATTERNS = {key: _UUID for key in ('trace_id', 'span_id', 'parent_span_id')} | {
    key: _PSEUDONYM for key in ('provider', 'model')}
_COLUMNS = {
    'id': ('uuid', True), 'bank_id': ('text', False), 'operation': ('text', False),
    'scope': ('text', False), 'trace_id': ('text', False), 'span_id': ('text', False),
    'parent_span_id': ('text', False), 'provider': ('text', False), 'model': ('text', False),
    'status': ('text', True), 'started_at': ('timestamp with time zone', True),
    'ended_at': ('timestamp with time zone', False), 'duration_ms': ('integer', False),
    'input_tokens': ('integer', False), 'output_tokens': ('integer', False),
    'cached_tokens': ('integer', False), 'thoughts_tokens': ('integer', False),
    'total_tokens': ('integer', False), 'input': ('jsonb', False), 'output': ('jsonb', False),
    'error': ('text', False), 'llm_info': ('jsonb', False), 'metadata': ('jsonb', False),
}
_NAME = 'hindsight_guard_trace_v1'
_JSON = _NAME + '_json'
_TRIGGER = _NAME + '_scrub'
_CHECK = _NAME + '_checked'
_BANK_CHECK = _NAME + '_bank'


def _require(valid, reason):
    if not valid:
        raise ValueError(reason)


# Keep only the associations that the engine needs for linked deletion.
# Preserve UUID order and do not truncate the valid identifiers of a batch.
_JSON_BODY = f"""DECLARE
    cleaned jsonb := '{{}}'::jsonb;
    field text;
    refs jsonb;
BEGIN
    IF jsonb_typeof(raw) IS DISTINCT FROM 'object' THEN
        RETURN cleaned;
    END IF;
    IF links THEN
        IF jsonb_typeof(raw->'document_id') = 'string' AND
           (raw->>'document_id') COLLATE "C" ~ '^(turn-[0-9a-f]{{64}}|{_UUID})$' THEN
            cleaned := jsonb_build_object('document_id', raw->'document_id');
        END IF;
        IF jsonb_typeof(raw->'operation_id') = 'string' AND
           (raw->>'operation_id') COLLATE "C" ~ '^{_UUID}$' THEN
            cleaned := cleaned || jsonb_build_object('operation_id', raw->'operation_id');
        END IF;
        FOREACH field IN ARRAY ARRAY['memory_ids', 'source_memory_ids'] LOOP
            IF jsonb_typeof(raw->field) = 'array' THEN
                SELECT coalesce(jsonb_agg(entry ORDER BY position), '[]'::jsonb) INTO refs
                FROM jsonb_array_elements(raw->field) WITH ORDINALITY AS a(entry, position)
                WHERE jsonb_typeof(entry) = 'string' AND (entry #>> '{{}}') COLLATE "C" ~ '^{_UUID}$';
                cleaned := cleaned || jsonb_build_object(field, refs);
            END IF;
        END LOOP;
    ELSIF jsonb_typeof(raw->'input_count') = 'number' AND
          (raw->>'input_count') COLLATE "C" ~ '^[0-9]{{1,10}}$' THEN
        cleaned := jsonb_build_object('input_count', raw->'input_count');
    END IF;
    RETURN cleaned;
END;"""


def _in(field, choices):
    return field + ' IN (' + ', '.join(repr(choice) for choice in choices) + ')'


def _pseudonym(field):
    # Metadata-only UPDATEs from attach_memory_ids must preserve the grouping.
    # A supplied hash value is never trusted just because it looks canonical.
    return (f"CASE WHEN TG_OP = 'UPDATE' AND NEW.{field} IS NOT DISTINCT FROM OLD.{field} "
            f"AND OLD.{field} COLLATE \"C\" ~ '^{_PSEUDONYM}$' THEN OLD.{field} "
            f"ELSE 'sha256:' || encode(sha256(convert_to(NEW.{field}, 'UTF8')), 'hex') END")


_UPDATE = (
    [('input', 'NULL'), ('output', 'NULL'), ('error', 'NULL'),
     ('llm_info', f'public.{_JSON}(NEW.llm_info, false)'),
     ('metadata', f'public.{_JSON}(NEW.metadata, true)')]
    + [(key, f"CASE WHEN NEW.{key} COLLATE \"C\" ~ '^{_UUID}$' THEN NEW.{key} END")
       for key in ('trace_id', 'span_id', 'parent_span_id')]
    + [(key, _pseudonym(key)) for key in ('provider', 'model')]
    + [(key, f"CASE WHEN {_in('NEW.' + key, choices)} THEN NEW.{key}"
             + (" ELSE 'error' END" if key == 'status' else ' END')) for key, choices in _ENUMS.items()]
)
_TRIGGER_BODY = '\n'.join(['BEGIN', *(f'    NEW.{key} := {value};' for key, value in _UPDATE),
                           '    RETURN NEW;', 'END;'])
_CONDITIONS = [
    'input IS NULL', 'output IS NULL', 'error IS NULL',
    f'llm_info IS NOT DISTINCT FROM public.{_JSON}(llm_info, false)',
    f'metadata IS NOT DISTINCT FROM public.{_JSON}(metadata, true)',
] + [_in(key, choices) for key, choices in _ENUMS.items()] + [
    f"{key} COLLATE \"C\" ~ '^{pattern}$'" for key, pattern in _PATTERNS.items()]
_CHECK_BODY = ' AND '.join(f'({condition})' for condition in _CONDITIONS)
_POLICY_ID = fingerprint([_JSON_BODY, _TRIGGER_BODY, _CHECK_BODY, _BANK_CHECK, _COLUMNS])


async def _identity(conn, bank):
    _require(type(bank) is str and _BANK.fullmatch(bank), 'invalid bank')
    row = await conn.fetchrow('''SELECT current_database(),
        host(inet_server_addr()), host(inet_client_addr()), current_setting('listen_addresses'),
        'public.llm_requests'::regclass::oid, 'public.banks'::regclass::oid,
        (pg_control_system()).system_identifier, current_setting('data_directory'),
        extract(epoch FROM pg_postmaster_start_time())::text,
        ARRAY(SELECT bank_id FROM public.banks ORDER BY bank_id),
        (SELECT oid FROM pg_database WHERE datname = current_database()),
        (SELECT internal_id::text FROM public.banks WHERE bank_id = $1)''', bank)
    _require(_TEST_DB.fullmatch(row[0]) and tuple(row[1:4]) == ('127.0.0.1',) * 3,
             'requires disposable loopback-only database')
    _require(row[9] == [bank] and row[11] and re.fullmatch(_UUID, row[11]),
             'requires dedicated single-bank database')
    return fingerprint(list(row))


async def _catalog(conn):
    relation = await conn.fetchrow('''SELECT relkind, relrowsecurity, relforcerowsecurity, relispartition,
        relpersistence, relhassubclass, NOT EXISTS (SELECT FROM pg_rewrite WHERE ev_class = c.oid),
        NOT EXISTS (SELECT FROM pg_policy WHERE polrelid = c.oid),
        NOT EXISTS (SELECT FROM pg_inherits WHERE inhrelid = c.oid)
        FROM pg_class c WHERE oid = 'public.llm_requests'::regclass''')
    _require(tuple(relation) == (b'r', False, False, False, b'p', False, True, True, True),
             'unexpected trace table kind or rewrite policy')
    columns = await conn.fetch('''SELECT attname::text, format_type(atttypid, atttypmod), attnotnull,
        attgenerated, attidentity FROM pg_attribute WHERE attrelid='public.llm_requests'::regclass
        AND attnum > 0 AND NOT attisdropped''')
    _require({x[0]: (x[1], x[2]) for x in columns} == _COLUMNS and
             all(x[3] == x[4] == b'\x00' for x in columns), 'unexpected trace columns')
    constraints = await conn.fetch('''SELECT conname::text, contype, convalidated, connoinherit,
        pg_get_expr(conbin,conrelid), pg_get_constraintdef(oid,false)
        FROM pg_constraint WHERE conrelid='public.llm_requests'::regclass AND contype <> 'n' ORDER BY conname''')
    triggers = await conn.fetch('''SELECT tgname::text, tgenabled, tgtype, p.proname::text, n.nspname::text,
        tgisinternal, tgqual IS NULL, tgnargs, tgconstraint, tgattr::text, tgparentid,
        tgoldtable, tgnewtable FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE tgrelid = 'public.llm_requests'::regclass ORDER BY tgname''')
    routines = await conn.fetch('''SELECT p.proname::text, p.prosrc, pg_get_function_arguments(p.oid),
        format_type(p.prorettype,NULL), l.lanname::text, p.provolatile, p.prosecdef, p.proisstrict,
        p.proconfig, p.prokind, p.proretset, p.proparallel FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace JOIN pg_language l ON l.oid = p.prolang
        WHERE n.nspname = 'public' AND p.proname::text = ANY($1::text[]) ORDER BY p.proname''',
        [_JSON, _TRIGGER])
    return [tuple(c) for c in constraints], [tuple(t) for t in triggers], [tuple(r) for r in routines]


def _primary(constraints):
    return [c for c in constraints if c[1] == b'p'] == [
        ('llm_requests_pkey', b'p', True, True, None, 'PRIMARY KEY (id)')]


async def _unprotected(conn):
    constraints, triggers, routines = await _catalog(conn)
    _require(len(constraints) == 1 and _primary(constraints) and not triggers and not routines,
             'unexpected existing trace policy')
    _require(await conn.fetchval('SELECT NOT EXISTS (SELECT FROM public.llm_requests)'),
             'requires trace table before its first write')


async def review_policy(conn, bank, *, offline=False):
    """Review an isolated copy before its first trace. Does not modify the catalog."""
    if offline is not True:
        raise PermissionError('stop the test writers before review')
    _require(not conn.is_in_transaction(), 'separate transaction required')
    _require(await conn.fetchval('SHOW transaction_read_only') == 'on', 'requires read-only review')
    async with conn.transaction(readonly=True, isolation='repeatable_read'):
        await conn.execute('SET LOCAL search_path = pg_catalog')
        reviewed = await _identity(conn, bank)
        await _unprotected(conn)
    return TracePolicyReview(bank, reviewed, _POLICY_ID)


def _expected_check(bank):
    # pg_get_expr's canonical form under search_path=pg_catalog. Keep the
    # association with the approved public routine and the exact bank visible.
    conditions = [
        '(input IS NULL)', '(output IS NULL)', '(error IS NULL)',
        f'(NOT (llm_info IS DISTINCT FROM public.{_JSON}(llm_info, false)))',
        f'(NOT (metadata IS DISTINCT FROM public.{_JSON}(metadata, true)))',
    ]
    for key, choices in _ENUMS.items():
        options = ', '.join(f"{choice!r}::text" for choice in choices)
        conditions.append(f'({key} = ANY (ARRAY[{options}]))')
    conditions.extend(f"(({key} COLLATE \"C\") ~ '^{pattern}$'::text)" for key, pattern in _PATTERNS.items())
    return '(' + ' AND '.join(conditions) + ')', f"((bank_id IS NULL) OR (bank_id = '{bank}'::text))"


async def _verify(conn, bank):
    identity = await _identity(conn, bank)
    constraints, triggers, routines = await _catalog(conn)
    expected = dict(zip((_CHECK, _BANK_CHECK), _expected_check(bank), strict=True))
    checks = {c[0]: c[4] for c in constraints if c[1:4] == (b'c', True, False)}
    _require(len(constraints) == 3 and _primary(constraints) and checks == expected,
             'trace constraints differ')
    _require(triggers == [(_TRIGGER, b'A', 23, _TRIGGER, 'public', False, True, 0, 0, '', 0, None, None)],
             'trace trigger differs')
    tail = (False, False, ['search_path=pg_catalog'], b'f', False, b'u')
    _require(routines == [
        (_JSON, _JSON_BODY, 'raw jsonb, links boolean', 'jsonb', 'plpgsql', b'i', *tail),
        (_TRIGGER, _TRIGGER_BODY, '', 'trigger', 'plpgsql', b'v', *tail),
    ], 'trace policy functions differ')
    return identity


async def verify_policy(conn, bank):
    """Check the exact installed policy. A logical restore may be a different database."""
    _require(not conn.is_in_transaction(), 'separate transaction required')
    async with conn.transaction(readonly=True, isolation='repeatable_read'):
        await conn.execute('SET LOCAL search_path = pg_catalog')
        await conn.execute('LOCK TABLE public.llm_requests IN ACCESS SHARE MODE NOWAIT')
        await _verify(conn, bank)
        # Check actual rows too. A function could have temporarily changed
        # between writes even if the current catalog matches the policy.
        _require(await conn.fetchval(f'''SELECT NOT EXISTS (
            SELECT FROM public.llm_requests WHERE ({_CHECK_BODY}) IS FALSE
            OR (bank_id IS NOT NULL AND bank_id <> $1))''', bank), 'noncompliant trace row')


async def install_policy(conn, review, *, approved=None, offline=False):
    """Install exactly the reviewed policy in a single locked transaction."""
    if (offline is not True or type(review) is not TracePolicyReview or review.policy != _POLICY_ID
            or type(approved) is not str or approved != fingerprint(asdict(review))):
        raise PermissionError('explicit approval of this offline review required')
    _require(not conn.is_in_transaction(), 'separate transaction required')
    async with conn.transaction():
        await conn.execute('SET LOCAL search_path = pg_catalog')
        _require(await _identity(conn, review.bank) == review.database, 'database changed since review')
        await conn.execute('LOCK TABLE public.banks IN SHARE MODE NOWAIT')
        await conn.execute('LOCK TABLE public.llm_requests IN ACCESS EXCLUSIVE MODE NOWAIT')
        _require(await _identity(conn, review.bank) == review.database, 'database changed since review')
        await _unprotected(conn)
        await conn.execute(f'''CREATE FUNCTION public.{_JSON}(raw jsonb, links boolean) RETURNS jsonb
            IMMUTABLE LANGUAGE plpgsql SET search_path TO pg_catalog AS $policy${_JSON_BODY}$policy$''')
        await conn.execute(f'''CREATE FUNCTION public.{_TRIGGER}() RETURNS trigger
            LANGUAGE plpgsql SET search_path TO pg_catalog AS $policy${_TRIGGER_BODY}$policy$''')
        await conn.execute(f'''CREATE TRIGGER {_TRIGGER} BEFORE INSERT OR UPDATE ON public.llm_requests
            FOR EACH ROW EXECUTE FUNCTION public.{_TRIGGER}()''')
        # The bank has passed the ASCII identifier check above. Neither raw SQL
        # nor an arbitrary identifier/connection string is accepted by this API.
        await conn.execute(f'''ALTER TABLE public.llm_requests ENABLE ALWAYS TRIGGER {_TRIGGER},
            ADD CONSTRAINT {_CHECK} CHECK ({_CHECK_BODY}),
            ADD CONSTRAINT {_BANK_CHECK} CHECK (bank_id IS NULL OR bank_id = '{review.bank}')''')
        _require(await _verify(conn, review.bank) == review.database, 'database changed during install')
