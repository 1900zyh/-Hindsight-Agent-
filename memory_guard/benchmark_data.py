"""Offline, content-minimizing indexing for external LongMemEval V2 data.

Original files stay untouched. The private SQLite index stores identifiers,
byte ranges and split metadata, never question, answer or trajectory bodies.
Source checksums identify an exact local snapshot, not its trustworthiness.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3


class DatasetValidationError(ValueError):
    """A schema-only diagnostic which never includes source field values."""


def _fail(role, code, row=None):
    suffix = '' if row is None else f' at record {row}'
    raise DatasetValidationError(f'{role}: {code}{suffix}') from None


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate object key')
        result[key] = value
    return result


def _decode(raw, role, row=None):
    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError('nonfinite number')
        return result

    try:
        return json.loads(raw, object_pairs_hook=_object,
                          parse_float=finite_float,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        _fail(role, 'invalid JSON', row)


def _rows(path, role, limit):
    with path.open('rb') as source:
        row = 0
        while True:
            offset = source.tell()
            raw = source.readline(limit + 1)
            if not raw:
                break
            row += 1
            if len(raw) > limit:
                _fail(role, 'record exceeds byte limit', row)
            if not raw.strip():
                _fail(role, 'blank record', row)
            value = _decode(raw, role, row)
            if not isinstance(value, dict):
                _fail(role, 'record must be an object', row)
            yield row, offset, len(raw), value


def _strings(value, fields, role, row):
    if any(not isinstance(value.get(field), str) or not value[field]
           for field in fields):
        _fail(role, 'missing or invalid string field', row)


def _inventory(path):
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            size += len(block)
            digest.update(block)
    return {'sha256': digest.hexdigest(), 'bytes': size,
            'path_sha256': hashlib.sha256(os.fsencode(str(path.resolve()))).hexdigest()}


def prepare_dataset(*, questions_path, trajectories_path, haystack_path, output_dir,
                    seed=0, development_fraction=0.5, max_record_bytes=64 * 1024 * 1024,
                    provenance=None):
    """Validate and privately index a local snapshot into a NEW directory.

    ``seed`` is an integer. Fractions 0 and 1 intentionally keep every component
    in one partition. Interior fractions split whole connected components, so
    questions sharing any trajectory can never cross partitions. The index
    contains questions, trajectories, haystacks and components tables. Offsets
    and lengths refer to original bytes including the JSONL newline.

    ``provenance`` may contain public acquisition metadata only. No source text
    is read by any model, executed, ingested, evaluated, or copied to outputs.
    Private files inherit the local host security boundary. POSIX permissions
    are restricted where supported, and Windows ACLs are inherited.
    """
    if type(seed) is not int:
        raise ValueError('seed must be an integer')
    if (type(development_fraction) not in (float, int) or
            not math.isfinite(development_fraction) or
            not 0 <= development_fraction <= 1):
        raise ValueError('development_fraction must be between zero and one')
    if type(max_record_bytes) is not int or max_record_bytes < 1:
        raise ValueError('max_record_bytes must be positive')
    if provenance is not None and not isinstance(provenance, dict):
        raise ValueError('provenance must be a public metadata object')
    paths = {'questions': Path(questions_path), 'trajectories': Path(trajectories_path),
             'haystack': Path(haystack_path)}
    output = Path(output_dir)
    # Exclusive creation prevents replacing any existing output or source.
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    db = None
    try:
        before = {role: _inventory(path) for role, path in paths.items()}
        db = sqlite3.connect(output / 'index.sqlite3')
        db.executescript('''
            PRAGMA journal_mode=DELETE;
            CREATE TABLE questions(
                qid TEXT PRIMARY KEY, byte_offset INTEGER NOT NULL,
                byte_length INTEGER NOT NULL, domain TEXT NOT NULL,
                environment TEXT NOT NULL, question_type TEXT NOT NULL,
                has_image INTEGER NOT NULL, component_id TEXT, partition TEXT);
            CREATE TABLE trajectories(
                tid TEXT PRIMARY KEY, byte_offset INTEGER NOT NULL,
                byte_length INTEGER NOT NULL, domain TEXT NOT NULL,
                environment TEXT NOT NULL);
            CREATE TABLE haystacks(
                qid TEXT NOT NULL, tid TEXT NOT NULL,
                PRIMARY KEY(qid, tid));
            CREATE INDEX trajectory_questions ON haystacks(tid);
            CREATE TABLE components(
                component_id TEXT PRIMARY KEY, question_count INTEGER NOT NULL,
                partition TEXT NOT NULL);
        ''')
        for row, offset, length, value in _rows(paths['questions'], 'questions', max_record_bytes):
            _strings(value, ('id', 'domain', 'environment', 'question_type',
                             'question', 'eval_function'), 'questions', row)
            if value['domain'] not in ('web', 'enterprise'):
                _fail('questions', 'invalid domain', row)
            if ('image' not in value or value['image'] is not None and
                    not isinstance(value['image'], str)):
                _fail('questions', 'invalid image field', row)
            if 'answer' not in value or value['answer'] is None:
                _fail('questions', 'missing or null answer field', row)
            try:
                db.execute('INSERT INTO questions VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)',
                           (value['id'], offset, length, value['domain'],
                            value['environment'], value['question_type'], int(value['image'] is not None)))
            except sqlite3.IntegrityError:
                _fail('questions', 'duplicate ID', row)
        # Only the current trajectory body is resident, with a fixed byte cap.
        for row, offset, length, value in _rows(paths['trajectories'], 'trajectories', max_record_bytes):
            _strings(value, ('id', 'domain', 'environment', 'goal', 'outcome',
                             'start_url'), 'trajectories', row)
            if value['domain'] not in ('web', 'enterprise'):
                _fail('trajectories', 'invalid domain', row)
            if value['outcome'] not in ('success', 'failure'):
                _fail('trajectories', 'invalid outcome', row)
            if (not isinstance(value.get('states'), list) or
                    any(not isinstance(state, dict) for state in value['states'])):
                _fail('trajectories', 'invalid states field', row)
            try:
                db.execute('INSERT INTO trajectories VALUES (?, ?, ?, ?, ?)',
                           (value['id'], offset, length, value['domain'], value['environment']))
            except sqlite3.IntegrityError:
                _fail('trajectories', 'duplicate ID', row)
        with paths['haystack'].open('rb') as source:
            haystack = _decode(source.read(), 'haystack')
        if not isinstance(haystack, dict):
            _fail('haystack', 'must be an object')
        for qid, tids in haystack.items():
            if not isinstance(qid, str) or not qid or not isinstance(tids, list) or not tids:
                _fail('haystack', 'invalid mapping field')
            question = db.execute('SELECT domain FROM questions WHERE qid=?', (qid,)).fetchone()
            if question is None:
                _fail('haystack', 'unresolved question reference')
            for tid in tids:
                if not isinstance(tid, str) or not tid:
                    _fail('haystack', 'invalid trajectory reference')
                trajectory = db.execute('SELECT domain FROM trajectories WHERE tid=?', (tid,)).fetchone()
                if trajectory is None:
                    _fail('haystack', 'unresolved trajectory reference')
                if trajectory[0] != question[0]:
                    _fail('haystack', 'domain mismatch')
                try:
                    db.execute('INSERT INTO haystacks VALUES (?, ?)', (qid, tid))
                except sqlite3.IntegrityError:
                    _fail('haystack', 'duplicate trajectory reference')
        del haystack
        if db.execute('SELECT 1 FROM questions q WHERE NOT EXISTS '
                      '(SELECT 1 FROM haystacks h WHERE h.qid=q.qid) LIMIT 1').fetchone():
            _fail('haystack', 'missing question mapping')
        qids = [r[0] for r in db.execute('SELECT qid FROM questions ORDER BY qid')]
        if not qids:
            _fail('questions', 'empty dataset')
        parent = {qid: qid for qid in qids}

        def find(qid):
            while parent[qid] != qid:
                parent[qid] = parent[parent[qid]]
                qid = parent[qid]
            return qid

        previous_tid = previous_qid = None
        for tid, qid in db.execute('SELECT tid, qid FROM haystacks ORDER BY tid, qid'):
            if tid == previous_tid:
                left, right = find(qid), find(previous_qid)
                parent[max(left, right)] = min(left, right)
            previous_tid, previous_qid = tid, qid
        groups = {}
        for qid in qids:
            groups.setdefault(find(qid), []).append(qid)
        components = []
        for members in groups.values():
            component_id = hashlib.sha256(json.dumps(members, ensure_ascii=True,
                                                     separators=(',', ':')).encode()).hexdigest()
            ordering = hashlib.sha256(f'{seed}:{component_id}'.encode()).hexdigest()
            components.append((ordering, component_id, members))
        components.sort()
        target = development_fraction * len(qids)
        development_count = 0
        partitions = []
        for _, component_id, members in components:
            choose = abs(development_count + len(members) - target) < abs(development_count - target)
            partition = 'development' if choose else 'holdout'
            if choose:
                development_count += len(members)
            partitions.append([component_id, members, partition])
        # Interior fractions use both partitions when source-disjoint groups exist.
        if 0 < development_fraction < 1 and len(partitions) > 1:
            if len({p[2] for p in partitions}) == 1:
                selected = min(partitions, key=lambda p: (len(p[1]), p[0]))
                selected[2] = 'development' if selected[2] == 'holdout' else 'holdout'
        for component_id, members, partition in partitions:
            db.execute('INSERT INTO components VALUES (?, ?, ?)',
                       (component_id, len(members), partition))
            db.executemany('UPDATE questions SET component_id=?, partition=? WHERE qid=?',
                           ((component_id, partition, qid) for qid in members))
        count = lambda table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
        sizes = [r[0] for r in db.execute('SELECT COUNT(*) FROM haystacks GROUP BY qid')]
        overlap = db.execute('SELECT COUNT(*) FROM (SELECT tid FROM haystacks '
                             'GROUP BY tid HAVING COUNT(*) > 1)').fetchone()[0]
        crossings = db.execute('SELECT COUNT(*) FROM (SELECT h.tid FROM haystacks h '
                               'JOIN questions q USING(qid) GROUP BY h.tid '
                               'HAVING COUNT(DISTINCT q.partition) > 1)').fetchone()[0]
        warnings = ['public training contamination is unknown']
        if len(components) <= 2:
            warnings.append(f'only {len(components)} source-overlap components')
        if development_fraction in (0, 1):
            warnings.append('all components intentionally assigned to one partition')
        summary = {
            'format_version': 1, 'dataset': 'LongMemEval V2',
            'formal': False, 'iid': False, 'training_contamination': 'unknown',
            'seed': seed, 'development_fraction': development_fraction,
            'provenance': provenance or {}, 'source_inventory': before,
            'questions': count('questions'), 'trajectories': count('trajectories'),
            'haystack_references': count('haystacks'),
            'question_types': dict(db.execute('SELECT question_type, COUNT(*) FROM questions '
                                             'GROUP BY question_type ORDER BY question_type')),
            'images': db.execute('SELECT SUM(has_image) FROM questions').fetchone()[0],
            'requires_question_image': bool(db.execute(
                'SELECT SUM(has_image) FROM questions').fetchone()[0]),
            'trajectory_screenshots_available': False, 'multimodal_ready': False,
            'haystack_size': {'min': min(sizes), 'max': max(sizes)},
            'components': len(components),
            'component_sizes': sorted(len(c[2]) for c in components),
            'shared_trajectories': overlap, 'cross_partition_trajectories': crossings,
            'partitions': dict(db.execute('SELECT partition, COUNT(*) FROM questions '
                                         'GROUP BY partition ORDER BY partition')),
            'warnings': warnings,
        }
        after = {role: _inventory(path) for role, path in paths.items()}
        if before != after:
            _fail('sources', 'changed during preparation')
        db.commit()
        db.close()
        db = None
        (output / 'summary.json').write_text(json.dumps(summary, indent=2, ensure_ascii=True) + '\n',
                                             encoding='utf-8')
        for file in output.iterdir():
            file.chmod(0o600)
        return summary
    except BaseException:
        if db is not None:
            db.close()
        shutil.rmtree(output)
        raise
