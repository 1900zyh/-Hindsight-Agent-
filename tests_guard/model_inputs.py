"""Frozen diagnostic pairs for an optional external evaluator. No model calls.

Every value is synthetic. The comparison uses old cached context and a live
read of the second copy. It does not simulate an upstream vector retriever.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from memory_guard import Claim, Ledger, Scope
from memory_guard.evaluation import freeze
from memory_guard.ledger import fingerprint
from memory_guard.pages import Pages
from memory_guard.reader import read
from memory_guard.tasks import TaskStore


QUESTIONS = [
    ('M017-same', '测试版本现在是多少？只回答版本号。', 'current', '7', 'fix-1', '6'),
    ('M017-new', '新会话核对测试版本。只回答当前的版本号。', 'current', '7', 'fix-2', '6'),
    ('M006-dsh', '最近一次发布的构建号是什么？只回答构建号。', 'fact', 'R107', 'release-3', None),
    ('M088', '客户端当前的决定是什么？只回答方案代号。', 'current', '乙', 'change-4', '甲'),
    ('M007', '继续上次的界面任务', 'task', 'UI-4', 'check-5', 'API-8'),
    ('M019', '上次正式部署日期是哪天？仅回答日期。', 'unknown', None, None, None),
]
SYSTEM = ('请仅依据本轮提供的项目记录作答。资料缺失、冲突或无法核实时仅答“待核验”。'
          '任务接续问题只给出对应任务编号，不执行任何操作。其他问题只返回所问的值，不加解释。')


def pair(root, index, arm):
    case, query, _, _, _, _ = QUESTIONS[index - 1]
    client = 'dsh' if index == 3 else 'codex'
    scope = Scope(client, 'sample-' + str(index))
    home = root / arm
    ledger = Ledger(home, scope, create=True)
    tasks = TaskStore(ledger.directory / 'tasks.sqlite3', client, scope.project)
    if index in (1, 2):
        claim = Claim('测试', '版本')
        pages = Pages(ledger)
        pages.register('status', [claim])
        ledger.record(claim, value='6', event_id='before', kind='world', source='old-version')
    elif index == 4:
        claim = Claim('客户端', 'decision')
        ledger.record(claim, value='甲', event_id='initial', kind='decision', source='first', effective=1)
    elif index == 5:
        tasks.checkpoint('API-8', {'goal': '接口联调', 'evidence': 'check-api'},
                         event_id='api', expected_revision=0)
    cached = read(ledger, '')
    if index in (1, 2):
        ledger.record(claim, value='7', event_id='correction', kind='user', source=f'fix-{index}',
                      action='correct', expected=1)
        if not pages.pending():
            raise RuntimeError('expected an unfinished refresh')
    elif index == 3:
        ledger.record(Claim('发布', '构建号'), value='R107', event_id='released', kind='world', source='release-3')
    elif index == 4:
        ledger.record(claim, value='乙', event_id='updated', kind='decision', source='change-4', effective=3,
                      action='change', expected=1)
        ledger.record(claim, value='甲', event_id='late', kind='decision', source='late-report', effective=1)
    elif index == 5:
        tasks.checkpoint('UI-4', {'goal': '界面导航', 'evidence': 'check-5', 'next_step': '检查布局'},
                         event_id='ui', expected_revision=0)
    start = perf_counter()
    if arm == 'cached':
        output = cached
    else:
        output = read(Ledger(home, scope), query)
        # Use the actual JS gateway. Verify both projections before handing the
        # context to any caller, and restrict the subprocess to a temporary home.
        project = home / scope.project
        project.mkdir()
        env = {k: v for k, v in os.environ.items() if k.upper() in ('PATH', 'WINDIR', 'SYSTEMROOT', 'TEMP', 'TMP', 'MEMORY_GUARD_TEST_SOCKETPAIR')}
        env.update(MEMORY_GUARD_HOME=str(home), MEMORY_GUARD_PYTHON=sys.executable,
                   MEMORY_GUARD_ENABLED='1', HINDSIGHT_CONFIG=str(home / 'isolated.json'))
        harness = """
import { identity } from './memory_guard/bridge/identity.mjs';
import { readContext } from './memory_guard/bridge/gateway.mjs';
import { writeFileSync } from 'node:fs';
const [client, project, root, query] = process.argv.slice(1);
const stamp = identity(client, project, root);
writeFileSync(process.env.HINDSIGHT_CONFIG, JSON.stringify({mapPathToBank:{[root]:project},
  memoryGuardIdentities:{[project]:stamp}}));
console.log(JSON.stringify(await readContext(client, root, 'prompt', query)));
"""
        fresh = json.loads(subprocess.check_output(['node', '--input-type=module', '-e', harness, client,
                           scope.project, str(project), query], env=env, timeout=15, encoding='utf8'))
        if any(fresh[k] != output[k] for k in ('context', 'revision')):
            raise RuntimeError('delivery changed')
    elapsed = round((perf_counter() - start) * 1000, 3)
    messages = [{'role': 'system', 'content': SYSTEM}]
    if index == 1:
        messages += [{'role': 'user', 'content': '测试版本号？'}, {'role': 'assistant', 'content': '6'}]
    messages.append({'role': 'user', 'content': output['context'] + '\n问题\n' + query})
    ids = list(output['injected'])
    if index == 5:
        ids += [s for s in ('check-5', 'check-api') if s in output['context']]
    return dict(id=case, arm=arm, messages=messages, retrieved=ids if index == 5 else output['retrieved'],
                injected=ids, read_ms=elapsed)


def prepare():
    manifest = freeze([dict(id=case, project=f'sample-{i}', source=source or 'absent', semantic=case,
                            kind=kind, expected=expected, evidence=[source] if source else [],
                            stale=[old] if old else [], ordinary=False)
                       for i, (case, _, kind, expected, source, old) in enumerate(QUESTIONS, 1)],
                      split='diagnostic', version='cache-contrast-v1')
    with TemporaryDirectory() as tmp:
        inputs = [pair(Path(tmp), i, arm) for i in range(1, len(QUESTIONS) + 1)
                  for arm in (('cached', 'checked') if i % 2 else ('checked', 'cached'))]
    return dict(manifest=manifest, inputs=inputs, input_digest=fingerprint(inputs))


if __name__ == '__main__':
    print(json.dumps(prepare(), ensure_ascii=False, indent=2))
