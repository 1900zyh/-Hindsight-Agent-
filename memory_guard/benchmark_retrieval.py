"""Offline session BM25 diagnostic for a locally supplied LongMemEval V1 file.

Gold fields are consumed only after retrieval. Private traces contain IDs and
rankings, never question, answer or conversation text. No model or network.
"""
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re


PARAMETERS = {
    'algorithm': 'session-bm25', 'version': 2, 'k1': 1.2, 'b': 0.75,
    'top_k': 5, 'tokenizer': 'Unicode casefold then [^\\W_]+',
    'idf': 'log(1 + (N - df + 0.5) / (df + 0.5))',
    'query_frequency': 'distinct query tokens each contribute once',
    'tie_break': 'original session order',
    'indexed_fields': ['haystack_sessions[].role', 'haystack_sessions[].content'],
    'abstention_rule': 'question_id ends with _abs',
    'duplicate_sessions': 'identical role/content same-ID sessions merge at first occurrence, conflicts reject',
}
TOKEN = re.compile(r'[^\W_]+', re.UNICODE)


class RetrievalValidationError(ValueError):
    """Schema-only errors must never echo input values."""


def _require(condition, message):
    if not condition:
        raise RetrievalValidationError(message)


def tokenize(text):
    return TOKEN.findall(text.casefold())


def project_retrieval(record):
    """Read only the question, session identifiers, role and content."""
    _require(isinstance(record, dict), 'record must be an object')
    question = record.get('question')
    ids = record.get('haystack_session_ids')
    sessions = record.get('haystack_sessions')
    _require(isinstance(question, str), 'question must be a string')
    _require(isinstance(ids, list) and isinstance(sessions, list),
             'sessions and session identifiers must be lists')
    _require(all(isinstance(value, str) and value for value in ids),
             'session identifiers must be nonempty strings')
    _require(len(ids) == len(sessions), 'session lengths differ')
    documents, unique_ids, seen = [], [], {}
    for session_id, session in zip(ids, sessions):
        _require(isinstance(session, list), 'session must be a list')
        parts, turns = [], []
        for turn in session:
            _require(isinstance(turn, dict), 'turn must be an object')
            # Explicit allowlist excludes has_answer and every other annotation.
            role, content = turn.get('role'), turn.get('content')
            _require(isinstance(role, str) and isinstance(content, str),
                     'turn role and content must be strings')
            parts.extend((role, content))
            turns.append((role, content))
        signature = tuple(turns)
        if session_id in seen:
            _require(seen[session_id] == signature,
                     'duplicate session identifier has conflicting role or content')
            continue
        seen[session_id] = signature
        unique_ids.append(session_id)
        documents.append('\n'.join(parts))
    return question, tuple(unique_ids), tuple(documents)


def rank_sessions(question, session_ids, documents, *, top_k=5, k1=1.2, b=0.75):
    """Rank a gold-free projection with deterministic ties."""
    _require(isinstance(question, str), 'question must be a string')
    _require(isinstance(session_ids, (list, tuple)) and
             all(isinstance(value, str) and value for value in session_ids),
             'session identifiers must be nonempty strings')
    _require(len(set(session_ids)) == len(session_ids), 'duplicate session identifiers')
    _require(isinstance(documents, (list, tuple)), 'documents must be a sequence')
    _require(len(session_ids) == len(documents), 'session lengths differ')
    _require(type(top_k) is int and top_k >= 0, 'top_k must be nonnegative')
    _require(type(k1) in (int, float) and math.isfinite(k1) and k1 > 0,
             'k1 must be finite and positive')
    _require(type(b) in (int, float) and math.isfinite(b) and 0 <= b <= 1,
             'b must be between zero and one')
    _require(all(isinstance(value, str) for value in documents),
             'documents must be strings')
    counts = [Counter(tokenize(document)) for document in documents]
    lengths = [sum(count.values()) for count in counts]
    n = len(documents)
    average = sum(lengths) / n if n else 0
    query = sorted(set(tokenize(question)))
    frequencies = {term: sum(term in count for count in counts) for term in query}
    scores = []
    for position, count in enumerate(counts):
        score = 0.0
        if average:
            normalizer = k1 * (1 - b + b * lengths[position] / average)
            for term in query:
                tf = count.get(term, 0)
                if tf:
                    df = frequencies[term]
                    idf = math.log1p((n - df + 0.5) / (df + 0.5))
                    score += idf * (tf * (k1 + 1)) / (tf + normalizer)
        scores.append(score)
    positions = sorted(range(n), key=lambda index: (-scores[index], index))[:top_k]
    return [{'session_id': session_ids[index], 'score': scores[index],
             'original_position': index} for index in positions]


def score_ranking(ranking, record):
    """The only consumer of gold evidence and abstention annotation."""
    qid = record.get('question_id')
    gold = record.get('answer_session_ids')
    _require(isinstance(qid, str) and bool(qid), 'invalid question identifier')
    _require(isinstance(gold, list) and
             all(isinstance(value, str) and value for value in gold),
             'gold evidence must be a list of nonempty strings')
    _require(len(set(gold)) == len(gold), 'duplicate gold evidence identifiers')
    abstention = qid.endswith('_abs')
    if abstention:
        return {'abstention': True, 'any_gold_hit': None, 'all_gold_hit': None,
                'evidence_hits': None, 'evidence_total': None}
    available = record.get('haystack_session_ids')
    _require(isinstance(available, list) and
             all(isinstance(value, str) for value in available),
             'invalid available evidence identifiers')
    _require(bool(gold), 'answerable question has no gold evidence')
    _require(set(gold).issubset(available), 'gold evidence absent from supplied sessions')
    hits = len(set(gold) & {item['session_id'] for item in ranking})
    return {'abstention': False, 'any_gold_hit': hits > 0,
            'all_gold_hit': bool(gold) and hits == len(gold),
            'evidence_hits': hits, 'evidence_total': len(gold)}


def _inventory(path):
    digest = hashlib.sha256()
    size = 0
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
            size += len(block)
    return {'sha256': digest.hexdigest(), 'bytes': size}


def _write_json(path, value):
    with Path(path).open('x', encoding='utf-8', newline='\n') as output:
        json.dump(value, output, ensure_ascii=False, sort_keys=True, indent=2)
        output.write('\n')


def freeze_benchmark(*, input_path, output_dir, test_path, tests_receipt_path,
                     expected_sha256):
    """Freeze input, code, parameters and successful synthetic test receipt."""
    inventory = _inventory(input_path)
    _require(inventory['sha256'] == expected_sha256, 'input checksum mismatch')
    receipt = json.loads(Path(tests_receipt_path).read_text(encoding='utf-8'))
    _require(receipt.get('successful') is True and
             type(receipt.get('tests_run')) is int and receipt['tests_run'] > 0,
             'successful synthetic test receipt required')
    manifest = {
        'input': inventory, 'parameters': PARAMETERS,
        'implementation': _inventory(__file__), 'tests': _inventory(test_path),
        'tests_receipt': _inventory(tests_receipt_path),
        'synthetic_test_count': receipt['tests_run'],
        'classification': 'external diagnostic with uncertain prior preview exposure',
        'formal_acceptance': False, 'final_answer_evaluation': False,
    }
    output = Path(output_dir)
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    _write_json(output / 'frozen.json', manifest)
    return manifest


def _rate(numerator, denominator):
    return {'numerator': numerator, 'denominator': denominator,
            'rate': numerator / denominator if denominator else None}


def run_benchmark(*, input_path, output_dir, test_path, tests_receipt_path):
    """Run once into an exclusive directory after verifying the freeze.

    Partial runs keep their directory, preventing silent replacement. Windows
    files inherit host ACLs. Gold and source bodies never enter public outputs.
    """
    output = Path(output_dir)
    frozen = json.loads((output / 'frozen.json').read_text(encoding='utf-8'))
    for name, path in [('input', input_path), ('implementation', __file__),
                       ('tests', test_path), ('tests_receipt', tests_receipt_path)]:
        _require(_inventory(path) == frozen[name], 'frozen artifact changed')
    _require(frozen['parameters'] == PARAMETERS, 'frozen parameters changed')
    run = output / 'run'
    run.mkdir(mode=0o700, parents=False, exist_ok=False)
    data = json.loads(Path(input_path).read_text(encoding='utf-8'))
    _require(isinstance(data, list), 'dataset must be a list')
    totals, types = Counter(), Counter()
    seen_questions = set()
    with (run / 'private_rankings.jsonl').open('x', encoding='utf-8', newline='\n') as trace:
        for record in data:
            question, session_ids, documents = project_retrieval(record)
            ranking = rank_sessions(question, session_ids, documents)
            score = score_ranking(ranking, record)
            qid = record['question_id']
            _require(qid not in seen_questions, 'duplicate question identifier')
            seen_questions.add(qid)
            kind = record.get('question_type')
            _require(isinstance(kind, str), 'invalid question type')
            canonical = {'single-session-user', 'multi-session',
                         'single-session-preference', 'temporal-reasoning',
                         'knowledge-update', 'single-session-assistant'}
            types[kind if kind in canonical else 'other'] += 1
            totals['questions'] += 1
            totals['sessions'] += len(session_ids)
            totals['supplied_sessions'] += len(record['haystack_session_ids'])
            if score['abstention']:
                totals['abstention'] += 1
            else:
                totals['answerable'] += 1
                for field in ('any_gold_hit', 'all_gold_hit', 'evidence_hits', 'evidence_total'):
                    totals[field] += score[field]
            trace.write(json.dumps({'question_id': qid, 'ranking': ranking,
                                    'score': score}, ensure_ascii=False, sort_keys=True) + '\n')
    _require(_inventory(input_path) == frozen['input'], 'input changed during run')
    summary = {
        'classification': frozen['classification'],
        'input_sha256': frozen['input']['sha256'],
        'implementation_sha256': frozen['implementation']['sha256'],
        'parameters': PARAMETERS, 'questions': totals['questions'],
        'sessions': totals['sessions'], 'question_types': dict(sorted(types.items())),
        'supplied_sessions': totals['supplied_sessions'],
        'unique_session_candidates': totals['sessions'],
        'duplicate_session_occurrences_removed': totals['supplied_sessions'] - totals['sessions'],
        'answerable_questions': totals['answerable'],
        'any_gold_hit_at_5': _rate(totals['any_gold_hit'], totals['answerable']),
        'all_gold_hit_at_5': _rate(totals['all_gold_hit'], totals['answerable']),
        'evidence_recall_at_5': _rate(totals['evidence_hits'], totals['evidence_total']),
        'abstention': {'questions': totals['abstention'],
                       'evaluated_for_refusal': False, 'refusal_success_claimed': False},
        'final_answer_evaluation': False, 'hindsight_evaluation': False,
        'formal_acceptance': False, 'network_used': False, 'model_used': False,
        'limitations': [
            'External diagnostic only. Prior preview exposure is uncertain.',
            'BM25 uses only supplied sessions and does not exercise Hindsight.',
            'Retrieval metrics do not establish answer accuracy or refusal quality.',
            'Unicode tokenization has no stemming, stop words or language segmentation.',
            'Abstention instances are excluded from evidence hit and recall denominators.',
            'Private local rankings inherit the host security boundary.',
            'Identical duplicate session IDs merge stably using only role/content equality.',
        ],
    }
    _write_json(run / 'summary.json', summary)
    return summary
