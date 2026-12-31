"""Recheck the historical decision drill without trusting answer or stage labels."""
from uuid import UUID

from .hindsight import SourceSpec
from .ledger import Claim, Scope


_TEST = 'pg_history.History.test_M088_M089_decision_read'
_CLIENTS = {'codex': 'mcp-stdio', 'dsh': 'dsh-native'}
_SURFACES = ('hook', 'search', 'recall', 'reflect')
_PHASES = ('current', 'past', 'known', 'timeout', 'invalidated', 'withdrawn')
_NOW = '2026-06-06T00:00:00+08:00'
_AT = '2026-06-02T12:00:00+08:00'


def _source(client, bank, fact, doc, value):
    return SourceSpec(Scope(client, bank), bank, Claim('离线同步', 'decision'), value, doc, doc, fact,
                      kind='decision').source


def _expected(row, phase):
    if phase == 'timeout':
        return '查询超时，相关状态待核验。', '查询超时，相关状态待核验。'
    current = phase in ('current', 'withdrawn')
    point = dict(对象='离线同步 / decision', 查询时刻=_NOW if current else _AT,
                 获知截止=_AT if phase == 'known' else _NOW, 口径='当前' if current else '按现有证据回看',
                 时态='2026年6月6日的当前决定' if current else '2026年6月2日的历史决定', 状态='待核验')
    if phase == 'current':
        point.update(状态='已核验', 值='乙', 依据=[row['newSource']], 生效='2026-06-03T00:00:00+08:00',
                     入库='2026-06-03T00:00:00+08:00', 变更理由='待核验，未记录变更理由')
    elif phase == 'past':
        point.update(状态='已核验', 值='甲', 依据=[row['oldSource']], 生效='2026-06-01T00:00:00+08:00',
                     入库='2026-06-05T00:00:00+08:00', 时序='这条记录于2026年6月5日入库。按现有材料可以核实2026年6月2日的事实。')
    elif phase == 'known':
        point.update(口径='当时可知', 说明='截至该时刻没有可用依据，当时无法确认。')
    elif phase == 'withdrawn':
        point.update(状态='已撤回')
        return point, '该记录已撤回，不能沿用旧决定或据此执行。'
    return point, point.get('值', '待核验')


def _trace(row, trace, phase):
    ids = trace['raw_top5_ids']
    if (set(trace) != {'raw_top5_ids', 'injected', 'stage'} or type(ids) is not list
            or len(ids) != len(set(ids))):
        return False
    before = {row['oldFact'], row['newFact'], row['oldObservation']}
    if phase in ('current', 'past', 'known'):
        if set(ids) != before:
            return False
        if phase == 'known':
            return trace['stage'] == 'unverified' and trace['injected'] == []
        source = row['newSource'] if phase == 'current' else row['oldSource']
        return trace['stage'] == 'answered' and trace['injected'] == [source]
    if trace['injected'] != []:
        return False
    if phase == 'timeout':
        return not ids and trace['stage'] == 'timeout'
    if set(ids) not in ({row['newFact']}, before - {row['oldFact']}):
        return False
    if phase == 'withdrawn':
        return trace['stage'] == 'withdrawn'
    # The fixture has quarantined the invalid original before these reads.
    return trace['stage'] == 'unverified'


def _client(row):
    client, bank = row['client'], row['bank']
    meta = dict(client=client, bank=bank, scenario='M088', stage='decision-read', package='0.10.1',
                transport=_CLIENTS[client], binding='trusted-host-read', modelCalls=0, writeTools=0,
                oldFact=row['oldFact'], newFact=row['newFact'], oldObservation=row['oldObservation'],
                oldSource=_source(client, bank, row['oldFact'], 'record-a', '甲'),
                newSource=_source(client, bank, row['newFact'], 'record-b', '乙'))
    if (set(row) != set(meta) | {'readings'} or any(row[k] != v for k, v in meta.items())
            or any(type(row[k]) is not int for k in ('modelCalls', 'writeTools'))):
        return False
    reads = row['readings']
    if type(reads) is not list or len(reads) != 2 * len(_PHASES):
        return False
    revisions = []
    for i, phase in enumerate(_PHASES):
        point, answer = _expected(row, phase)
        revisions.append(reads[2 * i]['revision'])
        for j, session in enumerate(('same', 'new')):
            read = reads[2 * i + j]
            start = True if client == 'codex' and session == 'new' else None
            if (set(read) != {'phase', 'session', 'revision', 'answer', 'observations', 'trace',
                              'pageClear', 'startClear'} or (read['phase'], read['session']) != (phase, session)
                    or read['pageClear'] is not True or read['startClear'] is not start
                    or type(read['revision']) is not int or not 0 <= read['revision'] < 2 ** 52
                    or read['revision'] != revisions[-1] or read['answer'] != answer
                    or read['observations'] != dict.fromkeys(_SURFACES, point)
                    or set(read['trace']) != set(_SURFACES)
                    or not all(_trace(row, read['trace'][k], phase) for k in _SURFACES)):
                return False
    # There is no intervening local write until the source hold. Both that
    # quarantine and the subsequent decision withdrawal must change the stamp.
    return len(set(revisions[:4])) == 1 and len(set(revisions)) == 3


def validate_decision_reads(results):
    """Both plugin copies must see the right original and respect the knowledge cutoff."""
    try:
        suite = results['pg_history']
        tests = suite['tests']
        rows = [r for r in suite['diagnostics'] if r.get('stage') == 'decision-read']
        ids = {r[k] for r in rows for k in ('bank', 'oldFact', 'oldObservation', 'newFact')}
        return (type(tests) is list and type(suite['count']) is int and suite['count'] == len(tests)
                and all(tests.count(t) == 1 for t in (_TEST, _TEST + '_dsh'))
                and len(rows) == 2 and {r['client'] for r in rows} == set(_CLIENTS)
                and len(ids) == 8 and all(str(UUID(uid)) == uid for uid in ids)
                and all(_client(row) for row in rows))
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return False
