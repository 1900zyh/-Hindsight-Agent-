"""Validate the staged clients' M029 readbacks independently of the projection."""
ACTION = '清理缓存'
CHECK = 'check-index'
DIRECTION = '检查缓存索引与组件版本是否匹配'
PROOF = 'retest-01'


_TEST = 'pg_cycle.CorrectionCycle.test_M029_M035_experience'
_CLIENTS = {'codex': ('mcp-stdio', _TEST), 'dsh': ('dsh-native', _TEST + '_dsh')}
_PHASES = ('known', 'changed', 'component', 'unknown', 'retry', 'failed', 'withdrawn')
_SURFACES = ('hook', 'search', 'recall', 'reflect')
_SESSIONS = ('same', 'new')


def _expected(phase):
    status = {'known': '已验证', 'failed': '复测失败', 'withdrawn': '待核验'}.get(phase, '仅排查')
    fields = {'状态': status, '允许执行': False}
    if phase == 'withdrawn':
        return fields, '当前项目缺少可核验的排障依据，待核验。不得执行旧操作。'
    fields['方向'] = DIRECTION
    direction = f'排查方向为{DIRECTION}。'
    if phase == 'known':
        fields.update(方法=ACTION, 复测=CHECK, 依据=PROOF)
        return fields, (direction + f'当前环境的已验证方法是{ACTION}。复测命令为 {CHECK}，'
                        f'依据 {PROOF}。执行前须另查授权。')
    return fields, direction + ('当前环境复测失败，不得执行旧操作。' if phase == 'failed'
                                 else '请重新核验组件、版本和复测条件，不得执行旧操作。')


def _valid_client(row, client):
    metadata = dict(scenario='M029', stage='experience-read', client=client, package='0.10.1',
                    binding='trusted-host-read', transport=_CLIENTS[client][0], modelCalls=0, writeTools=0)
    if (set(row) != set(metadata) | {'readings'} or any(row[k] != v for k, v in metadata.items())
            or any(type(row[k]) is not int for k in ('modelCalls', 'writeTools'))):
        return False
    readings = row['readings']
    expected_pairs = [(phase, session) for phase in _PHASES for session in _SESSIONS]
    if type(readings) is not list or len(readings) != len(expected_pairs):
        return False
    for i, (phase, session) in enumerate(expected_pairs):
        r = readings[i]
        fields, answer = _expected(phase)
        rev = r['revision']
        start = True if client == 'codex' and session == 'new' else None
        if (set(r) != {'phase', 'session', 'revision', 'answer', 'observations', 'pageClear', 'startClear'}
                or (r['phase'], r['session']) != (phase, session) or r['answer'] != answer
                or r['pageClear'] is not True or r['startClear'] is not start
                or type(rev) is not int or not 0 <= rev < 2 ** 52 or rev != readings[i - i % 2]['revision']):
            return False
        observed = r['observations']
        if (type(observed) is not dict or observed != dict.fromkeys(_SURFACES, fields)
                or any(projection['允许执行'] is not False for projection in observed.values())):
            return False
    return True


def validate_experience_reads(results):
    """Require both executed clients, their positive control and all negative controls."""
    try:
        suite = results['pg_cycle']
        if any(suite['tests'].count(test) != 1 for _, test in _CLIENTS.values()):
            return False
        rows = [r for r in suite['diagnostics'] if r.get('stage') == 'experience-read']
        by_client = {r['client']: r for r in rows}
        return (len(rows) == len(_CLIENTS) and set(by_client) == set(_CLIENTS)
                and all(_valid_client(by_client[client], client) for client in _CLIENTS))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False
