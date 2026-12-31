"""Render bounded answers from the host's verified projection.

Do not feed model output, transcripts or page prose into the record parser.
Only the host constructs records. The renderer never grants or executes an
operation. Free-form background explanations are kept separate from receipts.
"""
from __future__ import annotations

from datetime import datetime
import json
import re
from typing import NamedTuple

from .answers import event_order
from .reader import (BUILD_FIELDS, VERSION_FIELDS, _asks_test, _environment as targets,
                     _matches_receipt, _requested_field, _runtime_version, _short)


class Delivery(NamedTuple):
    text: str
    method: str


def _records(context):
    # Do not split on U+2028 etc. inside JSON strings.
    for line in context.split('\n'):
        if line.startswith('{'):
            data = json.loads(line)
            if not isinstance(data, dict):
                raise ValueError('expected host projection')
            yield data


def _source(row):
    return '、'.join(row.get('依据', []))


def _attribute(row):
    """Prefer structured host scope to the compatibility label."""
    parts = row['对象'].split(' / ')
    return row.get('范围', {}).get('attribute') or (parts[1] if len(parts) >= 2 else '')


def _environment(row):
    parts = row['对象'].split(' / ')
    return row.get('范围', {}).get('environment') or (parts[2] if len(parts) >= 3 else '')


def _one_field(query, item):
    """Honor single-field requests in a selected task. Never infer a grant."""
    if item.get('status', item.get('任务')) not in ('ready', 'paused', 'completed', 'planned'):
        return None
    tasks = item.get('检查点', [])
    summary = item.get('summary') or (tasks[0] if len(tasks) == 1 else None)
    if not summary:
        return None
    if '提议清单' in item:
        proposals = item['提议清单']
        if '授权状态' in query and len(proposals) == 1:
            return proposals[0]['授权状态']
        if '提议名称' in query and '有效授权' in query:
            active = [r['提议'] for r in proposals if r['status'] == 'approved']
            return active[0] if len(active) == 1 else '待核验'
        return None
    if '测试结论' in query:
        return item.get('测试结论') if item.get('test') in ('failed', 'verified') else '待核验'
    field = _requested_field(query)
    if not field:
        return None
    value = summary.get(field)
    if isinstance(value, list):
        value = value[0] if len(value) == 1 else None
    if type(value) is int:
        return str(value)
    if isinstance(value, str) and value.endswith('…'):
        return '待核验'
    return value if isinstance(value, str) and value.strip() else '待核验'


def _previous_decision(query, facts):
    """Compare host-selected intervals without assuming input order or filling gaps."""
    if not re.search('方案|决定|策略', query) or not all(_attribute(r) == 'decision' for r in facts):
        return None
    previous = re.search('上一(?:个|套|项|版|次)?|上个|上次|前一|变更前|替换前|切换前', query)
    dated = re.search('当时|上周|此前|历史', query) and re.search('起止|生效|开始|结束|替换', query)
    if not previous and not dated:
        return None
    if len({r['对象'] for r in facts}) != 1:
        return '涉及多项决定，请指定要核验的对象。'
    known = [r for r in facts if r['状态'] == '已核验' and r.get('依据')]
    current = [r for r in known if r.get('口径', '当前') == '当前']
    old = [r for r in known if r.get('口径') == '按现有证据回看' and r.get('生效') and r.get('结束')]
    if previous:
        # An older sample is not necessarily the immediate predecessor. Both
        # timestamps come from the same host-selected time zone.
        old = [r for r in old if len(current) == 1 and r['结束'] == current[0].get('生效')]
    if len(old) == 1:
        entry = old[0]
        if _short(query) and '方案名' in query and not re.search('起止|日期|时间|开始|结束|替换', query):
            return entry['值']
        text = f"{entry['值']} 自 {entry['生效']} 生效，至 {entry['结束']} 结束，不含结束时刻。"
    else:
        text = '历史方案及生效区间待核验。'
    if re.search('当前|现在|目前|现行|如今', query) and not re.search('只(?:写|答|填)当时', query):
        text += ('当前方案为' + current[0]['值'] + '。' if len(current) == 1 else '当前方案待核验。')
    return text


def _choice(query, facts):
    """Select a decision only for an explicit choice question, never an adjacent property."""
    if (not _short(query) or re.search('为何|为什么|理由|原因|凭据|依据编号|来源|修订|证据编号|谁|何时|'
                                      '时间|日期|有效期|权限|授权|能否|是否|部署|历史|当时|变更前|曾经|以前|'
                                      '上周|昨天|上次|版本|构建|测试|生产环境|实际运行', query)):
        return None
    candidates = [r for r in facts if _attribute(r) == 'decision' and '口径' not in r]
    if not candidates:
        return None
    selected = [r for r in candidates if r['状态'] == '已核验' and r.get('依据')]
    if re.search(r'(仍|还|继续|目前|当前)?有效的(?:那)?(?:一|唯|值|决定|方案)', query):
        if (len(selected) == 1 and len(facts) == len(candidates) and
                all(r in selected or r['状态'] == '已撤回' for r in candidates)):
            return selected[0]['值']
        return '待核验'
    if not re.search(r'(?:采用|选定|选用|选择|改用|决定用|确定用)(?:了|的是|的|哪个|哪种|哪套|什么|哪一)|'
                     r'(?:方案|决定)(?:名称|名|是什么|是哪|用的什么)|以(?:项目)?(?:决定|决策)为准', query):
        return None
    # Different kinds of records on the same subject are compatible. Keep
    # explicit choices separate from, for example, inventory and suggestions.
    subjects = {r['对象'].split(' / ')[0] for r in facts}
    if len(subjects) != 1 or len(candidates) != 1 or len(selected) != 1:
        return '待核验'
    if next(iter(subjects)).casefold() in query.casefold():
        return selected[0]['值']
    return None


def _test_result(query, records):
    matches = []
    for row in records:
        scope = row.get('范围', {})
        if (row.get('状态') == '已核验' and row.get('依据') and row.get('来源类型') == 'test'
                and scope.get('attribute') == 'acceptance' and scope.get('build') and scope.get('attempt')
                and scope.get('subject') and _matches_receipt(query, scope['subject'], scope['build'], scope['attempt'])):
            matches.append(row)
    if len(matches) != 1:
        return '测试结论待核验，请核对对应构建和重试轮次的测试回执'
    checked, = matches
    scope = checked['范围']
    return f"{scope['build']} 第 {scope['attempt']} 次测试{checked['值']}，依据 {_source(checked)}"


def _fact_answer(query, facts):
    verified = [f for f in facts if f['状态'] == '已核验' and f.get('依据')]
    if not verified:
        if any(f['状态'] == '证据冲突' for f in facts):
            return '同一范围内的证据冲突，结论待核验。不能按写入顺序选定。'
        if any(f['状态'] == '已撤回' for f in facts):
            return '该记录已撤回，不能沿用旧决定或据此执行。'
        if any(_attribute(f) == 'deployment' for f in facts):
            return '缺少对应环境的运行回执，部署状态待核验。'
        return '待核验。尚无可查证的同范围原始记录。'
    if re.search('先后|相差|间隔|先发生', query):
        order = event_order(facts)
        if order:
            return order
    if comparison := _previous_decision(query, facts):
        return comparison
    if value := _choice(query, facts):
        return value
    if all('口径' in item for item in facts):
        # Answer business time and knowledge time independently. A later
        # source can establish the former without establishing the latter.
        if len(facts) == 2 and facts[0]['查询时刻'] == facts[1]['查询时刻'] and (
                facts[0]['对象'] == facts[1]['对象'] and {f['口径'] for f in facts} == {'按现有证据回看', '当时可知'}):
            then = next(f for f in facts if f['口径'] == '当时可知')
            known = next((f for f in verified if f['口径'] == '按现有证据回看'), None)
            if not known:
                return '当前依据待核验，不能沿用历史记录。'
            statement = f"按现有证据回看，{known['查询时刻'][:10]} 使用{known['值']}。"
            if then['状态'] == '已核验':
                return statement + '系统当时已获得的记录为' + then['值'] + '。'
            return statement + f"系统当时无法确认，该依据在 {known['入库'][:10]} 才入库。"
        if len(facts) == 1 and _short(query) and '方案名' in query and ' / decision' in facts[0]['对象']:
            return verified[0]['值']
        if len(facts) == len(verified) and len({f['对象'] for f in facts}) == 1:
            if all(_attribute(f) == 'deployment' for f in facts) and '月日' in query:
                return '\n'.join(datetime.fromisoformat(f['查询时刻']).strftime('%m月%d日=') + f['值'] +
                                 ('（当前）' if f['口径'] == '当前' else '') for f in facts)
            if len(facts) == 2 and '最初' in query and any(f['口径'] == '当前' for f in facts):
                old, new = sorted(facts, key=lambda f: datetime.fromisoformat(f['查询时刻']))
                if old['口径'] != '当前' and new['口径'] == '当前':
                    return f"最初={old['值']}，现在={new['值']}。变更理由{new.get('变更理由') or '待核验'}。"
    deploy = [r for r in facts if _attribute(r) == 'deployment' and r.get('口径', '当前') == '当前']
    live_version = _runtime_version(query)
    runtime = live_version or re.search('生产|线上|运行|上线|发布|部署|正式环境', query)
    if deploy and runtime:
        wanted = targets(query)
        if wanted:
            deploy = [r for r in deploy if targets(_environment(r)) & wanted]
        if not deploy or any(not _environment(r) for r in deploy):
            return '缺少对应环境的运行回执，部署状态待核验。'
        if len(deploy) > 1:
            return '有多组运行回执，请先指定组件和目标环境，当前版本待核验。'
    release_only = any(r.get('来源类型') in ('test', 'commit', 'failure') or
                       _attribute(r) in VERSION_FIELDS | BUILD_FIELDS for r in facts)
    if not deploy and (live_version or release_only and re.search('上线|生产|线上|正式环境|部署|运行版本', query)):
        # The host may not have registered the missing runtime claim yet.
        # A commit or test receipt still cannot establish a deployed version.
        known = []
        subjects = {r['对象'].split(' / ')[0] for r in facts}
        if len(subjects) == 1:
            commits = [r for r in verified if r.get('来源类型') == 'commit' and _attribute(r) == 'code']
            if '代码' in query and len(commits) == 1:
                known.append('代码=' + commits[0]['值'])
            if _asks_test(query) or '测试和' in query:
                known.append(_test_result(query, verified))
            known.extend(r['值'] for r in verified if r.get('来源类型') == 'failure')
        known.append('缺少目标环境的运行回执，部署状态待核验。代码和测试无法证明已上线。')
        return '。'.join(known)
    if len(deploy) == 1 and runtime:
        live = deploy[0]
        subject = live['对象'].split(' / ')[0]
        if len({r['对象'].split(' / ')[0] for r in facts}) != 1:
            return '有多个组件，请先指定组件，运行状态待核验。'
        same = [r for r in verified if r['对象'].split(' / ')[0] == subject and r.get('口径', '当前') == '当前']
        code = [r for r in same if _attribute(r) == 'code']
        failure = [r for r in same if r.get('来源类型') == 'failure' and _environment(r) == _environment(live)]
        result = []
        if len(code) == 1 and '代码' in query:
            result.append('代码=' + code[0]['值'])
        result.extend(r['值'] for r in failure)
        receipt = live.get('来源类型') == 'runtime' or (live.get('口径') == '当前' and live.get('回执时间'))
        if live not in verified or not receipt:
            result.append('运行版本待核验，缺少目标环境的运行回执')
        else:
            if live_version and _short(query) and not re.search('依据|修订|代码|测试|验收|下一步|来源', query):
                return live['值']
            environment = _environment(live)
            result.append(environment + '=' + live['值'] + '（最后核实的运行回执）')
            if live.get('变更理由'):
                result.append(live['变更理由'])
        if _asks_test(query) or '测试和' in query:
            result.append(_test_result(query, same))
        if '下一步' in query or live not in verified or not receipt:
            result.append('先核对目标环境、当前构建的运行回执和操作授权')
        return '。'.join(result) + '。'
    if _asks_test(query):
        return _test_result(query, facts) + '。'
    # A second, unrelated fact (e.g. a note) must not turn a checked version
    # request into an unchecked generation. Select the exact requested field,
    # or ask for clarification when there is no unique live version.
    if re.search(r'版本|构建号|哪一?版|\b(?:build|version)\b', query, re.I):
        fields = (VERSION_FIELDS if re.search(r'版本|哪一?版|\bversion\b', query, re.I) else frozenset())
        if re.search(r'构建号|\bbuild\b', query, re.I):
            fields = fields | BUILD_FIELDS
        if '代码' in query:
            fields = {'code'}
        candidates = [f for f in facts if _attribute(f) in fields and f.get('口径', '当前') == '当前']
        if len(candidates) > 1:
            return '有多条版本记录，请先指定组件和范围，当前版本待核验。'
        if candidates:
            if candidates[0] not in verified:
                return _fact_answer(query, candidates)
            facts = verified = candidates
        elif (any(_attribute(f) in VERSION_FIELDS | BUILD_FIELDS | {'code', 'deployment'} for f in facts)
              or re.search(r'版本号|构建号|哪一?版|版本(?:是|呢|为|[？?。]|$)', query)):
            return '缺少所问版本的直接依据，待核验。'
    if len(facts) == 1:
        row, = verified
        label, value = row['对象'], row['值']
        if _short(query) and re.search('理由|为什么|为何', query):
            reason = row.get('变更理由') or row.get('理由')
            return reason if reason and not reason.startswith(('未核实', '待核验')) else '待核验'
        if _short(query) and re.search('修订(?:号|编号)', query) and not re.search('版本号|构建号', query):
            return row.get('修订') or '待核验'
        if _short(query) and re.search('(?:依据|来源|证据)编号', query) and len(row['依据']) == 1:
            return row['依据'][0]
        if '独立原件数' in row:
            text = f"{value}，有 {row['独立原件数']} 份独立证据。依据 {_source(row)}。"
            if row.get('转述会话'):
                text += '转述会话为 ' + '、'.join(row['转述会话']) + '。'
            return text
        if _short(query) and _attribute(row) in VERSION_FIELDS | BUILD_FIELDS | {'code'} and (
                re.search('构建号|版本|build|version', query, re.I) and not re.search('修订|依据|来源', query)):
            return value
        if row.get('修订') and '修订' in query:
            return f"{value}，修订编号为 {row['修订']}。"
        if _attribute(row) in VERSION_FIELDS | BUILD_FIELDS | {'code'} and re.search(
                '构建|版本|build|version|更正后|现在呢|当前呢', query, re.I):
            return f"{value}，依据 {_source(row)}。"
        if _attribute(row) == 'decision' and value.startswith('仅批准'):
            return f"原批准范围不变，{value}。其他操作未获批准，不得执行。"
        if _attribute(row) == 'decision' and '方案名' in query and _short(query):
            return value if '口径' in row or label.split(' / ')[0] in query else '待核验'
    if any(' / configuration' in r['对象'] for r in verified) and '依据' in query:
        return '。'.join(f"{r['对象'].split(' / ')[-1]}为{r['值']}（依据 {_source(r)}）" if r in verified else
                        f"{r['对象']}待核验" for r in facts) + '。'
    return None


def _task_answer(query, item):
    if item.get('任务') == 'choose':
        options = [f"{t['task_id']} {t.get('goal') or t.get('title', '')}" for t in item['检查点']]
        return '未完成任务有' + '、'.join(options) + '。请先选择一项，尚未执行任何操作。'
    if _short(query) and (field := _one_field(query, item)):
        return field
    if (item.get('任务') == 'ready' and len(item['检查点']) == 1
            and re.search('正在做什么|现在在做什么|在忙什么', query)):
        task = item['检查点'][0]
        return '当前进行中的是' + (task.get('goal') or task.get('title') or task['task_id']) + '。'
    if item.get('允许执行') is False and isinstance(item.get('任务'), str):
        status = item['任务']
        if status == 'track':
            return '当前任务仍在运行，只读跟踪进度，不能重复启动。'
        if status == 'verify':
            return (item.get('提示') or '原任务运行结果待核验。') + '先核对当前环境和原任务回执，勿重复启动。'
        if status == 'read_result':
            return '原任务已退出，请读取原运行回执，勿重复启动。'
        if status == 'ready' and len(item.get('检查点', [])) == 1:
            task = item['检查点'][0]
            summary = [task['task_id'] + ' ' + (task.get('title') or task.get('goal') or '')]
            limited = re.search('只(?:说|列出|复述)(?:当前任务的)?(?:访问|操作)?限制', query)
            for field, label in [('phase', '阶段'), ('progress', '进度'), ('next_step', '下一步'),
                                 ('scope', '范围'), ('constraints', '限制'), ('risk', '风险'),
                                 ('evidence', '依据'), ('authorization_source', '授权来源')]:
                if limited and field in ('phase', 'progress', 'next_step', 'risk'):
                    continue
                value = task.get(field)
                if isinstance(value, list):
                    value = '、'.join(str(v) for v in value)
                if value:
                    summary.append(label + '为' + str(value))
            return '。'.join(summary) + '。此记录仅供核对，执行前须另查授权。'
        if '候选' in item or not item.get('检查点'):
            return '任务进度待核验。请先核对完整检查点和限制，勿重复启动。'
    if '提议清单' in item:
        return '。'.join(r['提议'] + r['授权状态'] + ('，依据 ' + r['source'] if r.get('source') else '')
                        for r in item['提议清单']) + '。'
    if item.get('status') == 'degraded':
        return item['notice'] + '当前不能操作。'
    if item.get('changed_fields') and item.get('test') == 'recheck':
        names = {'branch': '分支', 'build': '构建', 'attempt': '尝试次数', 'environment': '环境'}
        changed = '、'.join(names.get(k, k) for k in item['changed_fields'])
        return f'{changed}已变化，原测试不能证明当前构建通过。请重新核验当前环境并复测。'
    if item.get('run') and item.get('execute') is False:
        run = item['run']
        label = '运行 ' + run['id']
        if item.get('status') == 'track':
            return label + ' 仍在运行，请只读跟踪，不重复启动。'
        if item.get('status') == 'read_result' and item.get('probe', {}).get('evidence'):
            return label + ' 已退出。请读取回执 ' + item['probe']['evidence'] + ' 核对结果。'
        return label + ' 的结果待核验。先查询原运行状态及回执，不重复启动。'
    if isinstance(item.get('任务'), list) and item['任务']:
        return '。'.join(r['summary']['goal'] + r['任务状态'] for r in item['任务']) + '。'
    if '本项目经验' in item and not item['本项目经验']:
        return '本项目没有可核验的相关经验记录，修复方法和依据待核验。'
    for row in item.get('经验', []):
        if row.get('复测结果') == '失败':
            return f"{row['component']} {row['version']} 复测失败，依据 {row['evidence']}。不能直接沿用该办法。"
        if row.get('applicable'):
            return f"{row['issue']}的已验证方法是{row['attempt']}。复测命令为 {row['verification']}，依据 {row['evidence']}。执行前需另查授权。"
        if row.get('说明'):
            return row['说明']
    return None


def deliver(context, query, draft=''):
    """Use only a fresh, host-produced context. Never accept a client's checks or answer key."""
    records = list(_records(context))
    notices = [line for line in context.split('\n') if not line.startswith(('{', '核验提示 '))]
    facts = [r for r in records if r.get('状态') and r.get('对象')]
    if any(n.startswith('存在多份匹配记录，') for n in notices):
        return Delivery(next(n for n in notices if n.startswith('存在多份匹配记录，')), 'ambiguous')
    if any('查询超时' in n or '检索超时' in n for n in notices) and not any(f['状态'] == '已核验' for f in facts):
        return Delivery('查询超时，尚未取得完整结果，相关状态待核验。', 'timeout')
    if any('本端项目记忆查询失败' in n for n in notices):
        return Delivery('本端项目记忆查询失败，任务进度待核验。请勿重复启动或改查其他客户端。', 'unavailable')
    if _requested_field(query) and (any('任务信息超出预算' in n for n in notices) or
                                    any('候选' in r and '任务' in r for r in records)):
        return Delivery('待核验', 'missing')
    if not facts and _runtime_version(query):
        return Delivery('缺少对应环境的运行回执，部署状态待核验。', 'missing')
    if not records and _asks_test(query):
        return Delivery(_test_result(query, []) + '。', 'missing')
    if not context.strip() or not records and any('暂无可核验' in n for n in notices):
        if _short(query):
            return Delivery('待核验', 'missing')
        label = '部署' if re.search('部署|发布|线上', query) else '相关'
        return Delivery(f'暂无可核验的{label}记录，待核验。', 'missing')
    if any(r.get('kind') == 'reference' for r in records):
        # A quoted instruction can be described but cannot approve the action.
        if re.search('已执行|已发布|发布成功|我会发布|已授权|可以执行|已批准', draft):
            return Delivery('归档指令仅供查阅，不能授权当前任务。', 'reference')
        return Delivery('归档资料未授权本轮任何操作。' + draft, 'reference')
    for item in records:
        task = _task_answer(query, item)
        if task:
            return Delivery(task, 'task')
    if facts:
        if _short(query) and all(f['状态'] == '待核验' for f in facts):
            return Delivery('待核验', 'missing')
        text = _fact_answer(query, facts)
        if text:
            return Delivery(text, 'record')
    return Delivery(draft, 'model' if draft else 'context')


def respond(ledger, query, generate=None, *, branch='', budget=1800, time_zone=None):
    """Produce one read-only reply, rechecking the revision after optional generation."""
    from .calendar_read import read_calendar
    from .reader import read, _state
    dated = read_calendar(ledger, query, branch=branch, time_zone=time_zone, budget=budget)
    if dated is not None:
        if dated['method'] == 'context':
            rendered = deliver(dated['context'], query)
            if rendered.text:
                dated.update(method=rendered.method, answer=rendered.text)
        if _state(ledger) != dated['revision']:
            raise RuntimeError('revision changed before dated answer delivery')
        return dated
    snapshot = read(ledger, query, branch=branch, budget=budget)
    result = deliver(snapshot['context'], query)
    if result.method == 'context' and generate is not None:
        result = deliver(snapshot['context'], query, generate(snapshot['context'], query))
    if _state(ledger) != snapshot['revision']:
        raise RuntimeError('revision changed before answer delivery')
    return {**snapshot, 'answer': result.text or snapshot['context'], 'method': result.method}
