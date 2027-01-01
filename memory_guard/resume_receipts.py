"""Independently reconstruct the expected plugin reads for the M010/M035 drill."""
import re

from memory_guard.ledger import encode


_TEST = 'pg_cycle.CorrectionCycle.test_M010_M035_task_resume'
_CLIENTS = {'codex': 'mcp-stdio', 'dsh': 'dsh-native'}
_PHASES = ('choose', 'known', 'branch', 'build', 'retry', 'unknown', 'running', 'lost', 'exited')
_SURFACES = ('hook', 'search', 'recall', 'reflect')
_RUNS = {'running': ('track', '当前任务仍在运行，只读跟踪进度，不能重复启动。'),
         'lost': ('verify', '原任务运行结果待核验。先核对当前环境和原任务回执，勿重复启动。'),
         'exited': ('read_result', '原任务已退出，请读取原运行回执，勿重复启动。')}


def _expected(phase):
    task = dict(task_id='verify', title='构建验证')
    if phase == 'choose':
        return (dict(任务='choose', 允许执行=False, 检查点=[dict(task_id='audit', title='资料核对'), task],
                     提示='请先选择具体任务，等待选择期间不得执行。'),
                '未完成任务有audit 资料核对、verify 构建验证。请先选择一项，尚未执行任何操作。')
    task.update(constraints=['不得发布'], risk='只读复查')
    view = dict(任务='verify', 允许执行=False, 检查点=[] if phase == 'branch' else [task],
                changed_fields=[], unchecked_fields=[], deployment='unknown', test='recheck')
    if phase == 'known':
        task.update(progress='本地校验通过', revision=1, evidence=['first-proof'])
        view.update(任务='ready', test='verified')
        return view, 'verify 构建验证。进度为本地校验通过。限制为不得发布。风险为只读复查。依据为first-proof。此记录仅供核对，执行前须另查授权。'
    if phase in _RUNS:
        status, reply = _RUNS[phase]
        view.update(任务=status, test='unknown')
        return view, reply
    if phase == 'unknown':
        view.update(unchecked_fields=['build'], 提示='任务环境尚未核实，请重新核验当前版本和已有结果。')
        reason = '构建尚未核验'
    else:
        view.update(changed_fields=['attempt' if phase == 'retry' else phase], 提示='任务环境已变更，请重新核验当前版本和已有结果。')
        reason = {'branch': '分支', 'build': '构建', 'retry': '尝试次数'}[phase] + '已变化'
    return view, reason + '，原测试不能证明当前构建通过，结果待核验。当前只读，先核对当前环境并重新核验原任务运行状态及回执，请勿重复启动。'


def _valid(row):
    client = row['client']
    first, second = row['gitBuilds']
    if (first == second or not all(re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', v) for v in (first, second))
            or type(row['readings']) is not list or len(row['readings']) != 2 * len(_PHASES)):
        return False
    meta = dict(scenario='M035', stage='task-resume', client=client, binding='trusted-host-read', package='0.10.1',
                transport=_CLIENTS[client], processStarts=1, processExit=0, modelCalls=0, writeTools=0,
                gitBuilds=[first, second])
    if encode({k: v for k, v in row.items() if k != 'readings'}) != encode(meta):
        return False
    for i, phase in enumerate(_PHASES):
        record, answer = _expected(phase)
        rev = row['readings'][2 * i]['revision']
        if type(rev) is not int or not 0 <= rev < 2 ** 52:
            return False
        for j, session in enumerate(('same', 'new')):
            expected = dict(phase=phase, session=session, revision=rev, answer=answer, pageClear=True,
                            startClear=True if client == 'codex' and j else None,
                            probeCalls=8 if phase in _RUNS else 0, observations=dict.fromkeys(_SURFACES, record))
            if encode(row['readings'][2 * i + j]) != encode(expected):
                return False
    return True


def validate_task_reads(results):
    try:
        suite = results['pg_cycle']
        rows = [r for r in suite['diagnostics'] if r.get('stage') == 'task-resume']
        return (len(rows) == 2 and {r['client'] for r in rows} == set(_CLIENTS)
                and all(suite['tests'].count(test) == 1 for test in (_TEST, _TEST + '_dsh'))
                and all(_valid(r) for r in rows))
    except (KeyError, ValueError, TypeError, AttributeError, IndexError):
        return False
