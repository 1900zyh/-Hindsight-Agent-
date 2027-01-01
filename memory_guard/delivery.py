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
from .decision_intent import (asks_name, compatible_route, current_subject, decision_name,
                              parse_request, safe_route, storage_alias)
from .route_intent import exact_route, matches_route
from .ledger import Claim
from .reader import (BUILD_FIELDS, DEPLOYMENT_MISSING, ENVIRONMENT_LABELS, TEST_RECEIPT_MISSING, VERSION_FIELDS,
                     _AUTH_REF, _AUTH_STATUS, _MISSING_FORMAT, _OUTPUT_FIELD, _ambiguous_components,
                     _component_pairs, _environment_summary,
                     _asks_test, _deployment_field, _deployment_only, _deployment_query, _environment as targets,
                     _matches_receipt, _requested_field, _runtime_version, _score, _short,
                     _test_only, _verdict_only)
from .tasks import _known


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
    if '范围' in row:
        return row['范围'].get('environment', '')
    parts = row['对象'].split(' / ')
    return parts[2] if len(parts) >= 3 else ''


def _metadata_answer(query, row):
    """Return one requested field from a scoped, verified record."""
    field = _requested_field(query)
    if field == 'evidence':
        return row['依据'][0] if len(row['依据']) == 1 else '待核验'
    if field == 'revision':
        return row.get('修订') or '待核验'
    if field == 'reason':
        reason = row.get('变更理由') or row.get('理由')
        return reason if reason and not reason.startswith(('未核实', '待核验')) else '待核验'
    return None


_PROPOSAL_LIST = re.compile(
    r'(?:请)?(?:列出|查看|查询|显示|说说|告诉我)?(?:当前任务的?|本任务的?|上次的?)?'
    r'(?:(?:所有|各项|全部|两项|两项操作)提议(?:清单|列表)?|提议(?:清单|列表|(?=分别|各自)))'
    r'(?:(?:分别|各自)?(?:叫什么|有哪些|是否获批|获批了吗|是否有授权|是什么))?'
    r'(?:[？?，,。]?(?:哪一?项有授权|另一项怎么处理|(?:及其|及|和|与|的|各自的?|分别的?)?'
    r'(?:授权状态|授权来源|依据编号|授权依据)(?:是什么)?)){0,4}[。？！?!]*')


def _proposal_scope(item):
    """Allow old standalone receipts, never join an unbound grant to a task."""
    proposals = item['提议清单']
    if not proposals or len({p['提议'] for p in proposals}) != len(proposals):
        return False
    legacy = set(item) == {'提议清单'} and all('task_id' not in p for p in proposals)
    task_id = item.get('提议工单')
    if not legacy and (not isinstance(task_id, str) or not _known(task_id)
                       or any(p.get('task_id') != task_id for p in proposals)):
        return False
    # task_view has at most one summary. A list of checkpoint candidates
    # or a missing selection cannot establish the scope of a live approval.
    if '检查点' in item or '任务' in item or 'candidates' in item:
        return False
    summary = item.get('summary')
    if 'summary' in item or 'status' in item:
        if (not isinstance(summary, dict) or summary.get('task_id') != task_id
                or item.get('status') != 'ready' or item.get('execute') is not False
                or type(summary.get('revision')) is not int):
            return False
    for proposal in proposals:
        if proposal['status'] == 'approved':
            if not isinstance(proposal.get('source'), str) or not _known(proposal['source']):
                return False
            if not legacy and any(type(proposal.get(k)) is not int or proposal[k] <= 0 for k in ('revision', 'version')):
                return False
            if summary is not None and proposal['revision'] != summary['revision']:
                return False
    return True


def _named_proposal(query, name):
    """A proposal is an exact action and target, not a keyword in a larger request."""
    request = _MISSING_FORMAT.sub('', query).strip()
    output = _OUTPUT_FIELD.search(request)
    if not output or not re.fullmatch(_AUTH_REF + '|' + _AUTH_STATUS + '|(?:凭据|证据|依据|来源)(?:编号|标识|号)',
                                      output['field']):
        return False
    subject = request[:output.start()].rstrip('，,。？? ')
    # Do not strip an apparent ID, scope, negation, or extra sentence to
    # make an action appear to match the host selection.
    return bool(re.fullmatch(r'(?:请问|请查)?' + re.escape(name) +
                             r'(?:的?(?:' + _AUTH_REF + '|' + _AUTH_STATUS + r')(?:是什么|是哪个|是多少)?'
                             r'|是否(?:已)?(?:获批|获授权|获准|得到许可))?', subject))


def _one_field(query, item):
    """Honor single-field requests in a selected task. Never infer a grant."""
    field = _requested_field(query)
    if '提议清单' in item and field in ('authorization_source', 'authorization_status', 'authorizer'):
        if field == 'authorizer':
            return '待核验'
        proposals = item['提议清单']
        selected = [p for p in proposals if _named_proposal(query, p['提议'])]
        if len(selected) != 1:
            # A single blocked proposal can still support a negative status
            # in a narrative question. Never infer a grant or reveal a source.
            if (field == 'authorization_status' and len(proposals) == 1 and proposals[0]['status'] == 'blocked'
                    and re.search(r'(?:^|[，,])(?:对应的|这次)?' + re.escape(proposals[0]['提议'])
                                  + r'(?:的?' + _AUTH_STATUS + r'|是否得到许可)', query)):
                return '未获授权，需另行确认'
            return '待核验，请先明确要核对的提议。'
        proposal, = selected
        if field == 'authorization_status' or proposal['status'] != 'approved':
            return proposal['授权状态']
        return proposal.get('source') or '待核验'
    if item.get('status', item.get('任务')) not in ('ready', 'paused', 'completed', 'planned'):
        return None
    tasks = item.get('检查点', [])
    summary = item.get('summary') or (tasks[0] if len(tasks) == 1 else None)
    if not summary:
        return None
    if '提议清单' in item:
        proposals = item['提议清单']
        if '提议名称' in query and '有效授权' in query:
            body = _MISSING_FORMAT.sub('', query).strip()
            goal = re.escape(summary.get('goal', ''))
            if not re.fullmatch(r'(?:' + goal + r')?(?:两项中[，,])?哪一?项(?:还)?(?:持有|有)有效授权[？?，,]'
                                r'(?:只|仅)(?:写|答|填)(?:该项)?提议名称[。]?(?:只填所问内容)?', body):
                return '待核验'
            active = [r['提议'] for r in proposals if r['status'] == 'approved']
            return active[0] if len(active) == 1 else '待核验'
        return None
    if field in ('authorization_status', 'authorizer'):
        return '待核验。检查点不能证明当前授权。'
    if '测试结论' in query and not field:
        return item.get('测试结论') if item.get('test') in ('failed', 'verified') else '待核验'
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
        if re.search(r'(?:只|仅)(?:写|答|输出|返回)(?:当时的?)?(?:方案名(?:和|及|与)'
                     r'(?:两个|两项|2个|起止)日期|方案名[、，,](?:开始|生效)日期(?:和|及|与)(?:结束|替换)日期)'
                     r'(?:[，,。 ]*(?:不要|不含|不写)(?:时刻|时间戳))?[。？！?!]*$', query):
            try:
                start = datetime.fromisoformat(entry['生效'].replace('Z', '+00:00')).date().isoformat()
                end = datetime.fromisoformat(entry['结束'].replace('Z', '+00:00')).date().isoformat()
            except (ValueError, TypeError):
                return '历史方案及生效区间待核验。'
            return '，'.join((entry['值'], start, end))
        if _short(query) and '方案名' in query and not re.search('起止|日期|时间|开始|结束|替换', query):
            return entry['值']
        text = f"{entry['值']} 自 {entry['生效']} 生效，至 {entry['结束']} 结束，不含结束时刻。"
    else:
        text = '历史方案及生效区间待核验。'
    if re.search('当前|现在|目前|现行|如今', query) and not re.search('只(?:写|答|填)当时', query):
        text += ('当前方案为' + current[0]['值'] + '。' if len(current) == 1 else '当前方案待核验。')
    return text


_CLOCK_VALUE = re.compile(r'\d{1,2}[:：]\d{2}|[零〇一二三四五六七八九十两0-9]{1,3}[点时]')
_DAY_VALUE = re.compile(r'(?:周|星期|礼拜)[一二三四五六日天]|\d{1,2}月\d{1,2}[日号]|\d{4}-\d{2}-\d{2}')


def _direct_choice(question, subject, value):
    """Require an exact noun phrase followed by a question about its own value."""
    match = re.fullmatch(r'(?:请问|请查|这次|当前|现在|更正后的?|调整后的?|变更后的?|目前)*'
                         + re.escape(subject) + r'(?P<tail>.+)', question, re.I)
    if not match:
        return False
    tail = match['tail']
    if re.search('几点|几时', tail) and not (re.search('时间|时刻|时间点', subject) and
                                           _CLOCK_VALUE.search(str(value))):
        return False
    if '多少' in tail and not re.search('数量|总数|数目|金额|限额|价格|人数|费用|名额|容量|天数|编号|号码', subject):
        return False
    if unit := re.search(r'多少([\u4e00-\u9fff])$', tail):
        if not re.fullmatch(r'[零〇一二三四五六七八九十百千万两0-9.]+(?:' + unit[1] + ')?', str(value)):
            return False
    return bool(re.fullmatch(r'(?:的|最终|最后|现在|目前|当前|现行|正式|经?更正后|调整后|变更后)*'
                             r'(?:(?:选定|确定|定|改|改用|决定|决定用|选用|选择|采用)(?:在|为|到|了|的是|用)?了?'
                             r'|(?:方案|决定)(?:的?原文|名|名称)?是|怎么定的?|是)'
                             r'(?:哪一?(?:里|儿|种|套|项|个|款|厅|处|条|位|组|张|版|批)|什么|多少.?|几点|几时)?了?',
                             tail))


def _specified_choice(request, subject, value):
    """Match a single named choice with an explicit output label and an action.

    A quantity needs the requested unit. A time or location needs a compatible
    recorded value. Never use a selected item's price, owner or rationale.
    """
    parts = re.fullmatch(r'([^？?。！!]{1,140})[？?。]\s*(?:只|仅)(?:写|答|填|输出|给出|返回)'
                         r'([\u4e00-\u9fff]{2,15})(?:[。!！])?', request)
    if not parts or not isinstance(value, str):
        return False
    question, label = parts.groups()
    label = label.removesuffix('名称').removesuffix('名')
    match = re.fullmatch(r'(?:为[^，,和与]{1,24}[，,])?(?:请问|这次|当前|现在)?' + re.escape(subject) + r'(.+)',
                         question, re.I)
    if not match or re.search('数量|编号|地点|时刻|时间|日期|颜色|材质|规格|价格|方式|形式|规则|类型$', subject[-2:]):
        return False
    tail = match[1]
    action = re.search(r'(?:最后|最终|目前|当前|现在|现(?:在)?决定|正式)?'
                       r'(?:选用|选择|采用|选定|确定为|定为|改用|决定用)了?(.+)$', tail)
    if not action or re.search('和|或者|以及|批准|签名|价格|费用|日期|之前|上次|最初|改为|撤回', tail):
        return False
    lead, question_word = tail[:action.start()], action[1]
    if lead and not (re.fullmatch(r'(?:的|把)[\u4e00-\u9fff]{1,16}', lead) or
                     re.fullmatch(r'在?[\u4e00-\u9fff]{1,24}时[，,]?', lead)):
        return False
    if '哪天' in question_word or '几点' in question_word:
        if lead.startswith(('的', '把')) and not lead.endswith(label):
            return False
        if '哪天' in question_word and not (re.search('时间|时段|日期', label) and _DAY_VALUE.search(value)):
            return False
        return '几点' not in question_word or bool(re.search('时间|时刻', label) and _CLOCK_VALUE.search(value))
    if question_word in ('哪里', '哪儿', '何处'):
        return ('地点' in lead and label in ('地点', '集合地点', '位置') and
                bool(re.search('广场|大厅|礼堂|站|门|场|楼|馆|路|口|厅|区|园|桥|亭|台|室|街|店|院|号$', value)))
    if unit := re.fullmatch(r'(?:几|多少)([\u4e00-\u9fff]{1,4})', question_word):
        return bool(label in lead and re.fullmatch(r'[零〇一二三四五六七八九十百千万两0-9.]+' + re.escape(unit[1]), value))
    # A typed value cannot also establish an unrelated textual property.
    if (_DAY_VALUE.search(value) or _CLOCK_VALUE.search(value) or
            re.match(r'[零〇一二三四五六七八九十百千万两0-9.]+(?:[枚个件盒套罐瓶包装张元]|公斤)', value)):
        return False
    if len(label) < 2 or not re.search(r'(?:方式|类型|工艺|形式|材质|规则|方法|规格|方案|材料|工具|色)$', label):
        return False
    if lead.startswith(('的', '把')):
        # A subordinate field needs some support in the record itself.
        return (question_word == '什么' and lead.endswith(label) and
                (label in subject or label in value or
                 label.endswith('形式') and bool(re.search('舞|唱|剧|奏|演出|表演|讲座|讨论|问答|研讨', value))))
    return bool(re.fullmatch(r'(?:哪一?种|什么)' + re.escape(label) +
                             r'(?:(?:制作|加工|铺设|用于|来|把|进行)[\u4e00-\u9fff]{1,24})?', question_word))


_SHORT_CHOICE = re.compile(r'(.+?)[？?。 ，,]*?(?:只|仅)(?:写|答|填|输出|给出|返回|回答|回)\s*([^，,。！？?!\s]{1,20})[。！!？?\s]*$')
_GENERIC_OUTPUT = {'所问内容', '所问单值', '答案', '单值', '原值', '结果', '名称'}
_ROUTE = r'(?:路线|线路|动线|通道|路径|引导)'
_ROUTE_OUTPUT = re.compile(r'(?:路线|线路|线|动线|通道|路径)(?:名称|名)?')
_RELATION = re.compile(r'配套|搭配|关联|依赖')


def _decision_names(row):
    # A compatibility label with further scope components is insufficient to
    # infer a matching branch, environment, build or attempt here.
    if (not row['对象'].endswith(' / decision') or row['对象'].count(' / ') != 1
            or _attribute(row) != 'decision' or '口径' in row or row['状态'] != '已核验'
            or not row.get('修订') or not row.get('依据') or not row.get('值')):
        return ()
    return (row['对象'].split(' / ')[0], *row.get('匹配别名', ()))


def _route_answer(question, output, facts):
    # Match the whole noun phrase. A route is not evidence for its timetable,
    # stops, alternate routes or an arbitrary location printed on the sign.
    if len(facts) != 1 or not (_ROUTE_OUTPUT.fullmatch(output) or output in _GENERIC_OUTPUT):
        return '待核验'
    row, = facts
    names = _decision_names(row)
    if not names or not safe_route(row.get('值', '')) or not re.search(_ROUTE + '$', names[0]):
        return '待核验'
    if output.startswith(('通道', '线', '路线')) and not compatible_route(names[0], output):
        return '待核验'
    for name in names:
        if matches_route(question, name, canonical=names[0]) or exact_route(question, name, names[0]):
            return row['值']
    return '待核验'


def _linked_answer(question, output, facts, request=None):
    # Two retrieved records do not establish a dependency. Both ends must
    # still be present and the target must match the exact revision and refs.
    if len(facts) != 2 or not all(_decision_names(row) for row in facts):
        return '待核验'
    origins = [r for r in facts if '直接关联' in r]
    if len(origins) != 1:
        return '待核验'
    origin, = origins
    target = next(r for r in facts if r is not origin)
    if (target['对象'] == origin['对象'] or
            origin['直接关联'] != {k: target[k] for k in ('对象', '修订', '依据')}):
        return '待核验'
    for parent in _decision_names(origin):
        if request:
            if (parent in request.parents and request.target(origin['值'], _decision_names(target)[0])
                    and request.accepts(target['值'])):
                return target['值']
            continue
        head = r'(?:请问)?(?:与|和|跟)?(?:当前|现在|目前|现行)?' + re.escape(parent)
        for field in _decision_names(target):
            if not re.fullmatch(head + r'的?(?:配套|搭配|关联|依赖)的?' + re.escape(field) +
                                r'(?:现在|目前|当前)?(?:是|选用|采用|为)?(?:什么|多少|哪一?种|哪一?个)?', question):
                continue
            if output in _GENERIC_OUTPUT or output == field or field.endswith(output):
                return target['值']
            if output in ('数值和单位', '数值及单位') and re.fullmatch(
                    r'\d+(?:\.\d+)?\s*[a-zA-Z\u4e00-\u9fff²³/]+', target['值']):
                return target['值']
    return '待核验'


def _scoped_choice(request, facts):
    parsed = parse_request(request)
    if parsed and parsed.output == '库位':
        if (len(facts) != 1 or not isinstance(facts[0].get('匹配别名'), list)
                or not (names := _decision_names(facts[0]))):
            return '待核验'
        row, = facts
        alias = storage_alias(parsed, names[0], row['值'])
        if (not alias or row.get('匹配别名') != [alias] or '范围' in row
                or not isinstance(row['依据'], list) or not all(isinstance(s, str) and s.strip() for s in row['依据'])
                or not isinstance(row['修订'], str) or not row['修订'].strip()):
            return '待核验'
        return row['值']
    if parsed and parsed.parents:
        return _linked_answer(parsed.question, parsed.output, facts, parsed)
    parts = _SHORT_CHOICE.fullmatch(request.strip())
    if not parts:
        return None
    question, output = parts.groups()
    question = question.rstrip('？?。 ，,')
    if _RELATION.search(question):
        question = re.sub(r'[。？?](?:请)?原样写出数值和单位$', '', question)
        return _linked_answer(question, output, facts)
    if (_ROUTE_OUTPUT.fullmatch(output) or re.search(r'路线栏|线路栏|走哪|哪一?条(?:线|路)|从哪.+走', question)
            or re.search(r'路线|线路|动线', question) and re.search('走|选|填', question)):
        return _route_answer(question, output, facts)
    return None


def _choice(query, facts):
    """Select a decision only for an explicit choice question, never an adjacent property."""
    request = _MISSING_FORMAT.sub('', query)
    if _short(request) and not any('口径' in row for row in facts):
        if scoped := _scoped_choice(request, facts):
            return scoped
    if not _short(request) or re.search('为何|(?<!定)为什么|理由|原因|凭据|依据编号|来源|修订|证据编号|谁|何时|日期|'
                                        '有效期|权限|授权|能否|是否|部署|历史|当时|变更前|曾经|以前|上周|昨天|'
                                        '上次|版本|构建|测试|生产环境|实际运行', request):
        return None
    candidates = [r for r in facts if _attribute(r) == 'decision' and '口径' not in r]
    if not candidates:
        return None
    selected = [r for r in candidates if r['状态'] == '已核验' and r.get('依据')]
    if re.search(r'(仍|还|继续|目前|当前)?有效的(?:那)?(?:一|唯|值|决定|方案)', query):
        # Every named alternative must be accounted for. A missing row is
        # not evidence that its decision was withdrawn.
        scope = re.split(r'[，,。？?]|(?:只|仅)(?:答|填|写|返回|复述|输出|给出)', request, maxsplit=1)[0]
        scope = re.sub(r'(?:这?[两二三四五六七八九十]?(?:栏|项|个))?(?:之中|当中|中)$', '', scope)
        names = {name.strip() for name in re.split(r'和|与|以及|、|或', scope)}
        if (names == {r['对象'].split(' / ')[0] for r in candidates} and
                len(selected) == 1 and len(facts) == len(candidates) and
                all(r in selected or r['状态'] == '已撤回' for r in candidates)):
            return selected[0]['值']
        return '待核验'
    if len(candidates) == len(selected) == 1 and _specified_choice(
            request, selected[0]['对象'].split(' / ')[0], selected[0]['值']):
        return selected[0]['值']
    question = re.split(r'[？?。！!]|(?:只|仅)(?:填|写|输出|答|返回|给出)', request, maxsplit=1)[0].strip(' ，,')
    if branch := re.fullmatch(r'(?:按|根据)(?:当前)?\s*([\w./-]+?)\s*分支的记录[，,](.+)', question):
        if len(candidates) != 1 or branch[1] not in candidates[0]['对象'].split(' / ')[2:]:
            return '待核验'
        question = branch[2]
    direct = [r for r in candidates if _direct_choice(question, r['对象'].split(' / ')[0], r.get('值'))]
    if direct:
        return direct[0]['值'] if len(direct) == 1 and direct[0] in selected else '待核验'
    if not (re.search(r'(?:采用|选定|选用|选择|改用|决定用|确定用|定为)(?:了|的|哪|几|多少|什么)|'
                      r'(?:方案|决定)(?:名称|名|是什么|是哪|用的什么)', question)
            or re.search(r'以(?:项目)?(?:决定|决策)为准', request)):
        return None
    subjects = {r['对象'].split(' / ')[0] for r in facts}
    if len(subjects) != 1 or len(candidates) != 1 or len(selected) != 1:
        return '待核验'
    subject = next(iter(subjects))
    if re.fullmatch(r'(?:现在|当前|已经|最终|目前)?(?:采用|选用|选择)(?:什么|哪一?种|哪一?套)' +
                    re.escape(subject), question, re.I):
        return selected[0]['值']
    if re.search('(?:地点|时间|时刻|数量|日期|编号)$', subject):
        return '待核验'
    # A subject prefix alone says nothing about the property being asked.
    # For a concrete noun require its head in the recorded choice as well.
    noun = re.fullmatch(re.escape(subject) + r'(?:最终|最后|目前|当前|现在|实际|正式|这批)?(?:准备)?'
                        r'(?:采用|选用|选择|采购|改用|决定用)了?(?:什么|哪一?种)([\u4e00-\u9fff]{1,6})',
                        question, re.I)
    if noun and not re.search('几|多少|价格|费用|时间|地点|数量|规格|材质|方式', noun[1]):
        head = noun[1].removesuffix('材') or noun[1]
        if noun[1] == '方案' or str(selected[0]['值']).endswith(head[-1]):
            return selected[0]['值']
    return '待核验'


def _matches_release(query, row):
    """Match an explicit subject again when rendering a broader snapshot."""
    scope = row.get('范围', {})
    subject = scope.get('subject') or row['对象'].split(' / ')[0]
    claim = Claim(subject, _attribute(row))
    if claim.attribute == 'deployment' and _deployment_query(query) and not _matches_receipt(
            query, subject, scope.get('build', ''), scope.get('attempt', ''), _environment(row), deployment=True):
        return False
    return bool(_score(query, claim, {'aliases': row.get('匹配别名', [])}))


def _test_result(query, records):
    matches = []
    exact = _verdict_only(query)
    for row in records:
        scope = row.get('范围', {})
        if not (scope.get('attribute') == 'acceptance' and scope.get('build') and scope.get('attempt')
                and scope.get('subject')):
            continue
        claim = Claim(**scope)
        # A host can supply a broad context. Recheck the requested subject,
        # environment and run even when only one receipt remains in it.
        if (_matches_release(query, row) and
                _matches_receipt(query, claim.subject, claim.build, claim.attempt, claim.environment)):
            if row.get('状态') == '证据冲突':
                return '测试回执存在证据冲突，结论待核验'
            if row.get('状态') == '已撤回':
                return '测试回执已撤回，不能据此执行'
            if row.get('状态') == '已核验' and row.get('依据') and row.get('来源类型') == 'test':
                matches.append(row)
    if len(matches) != 1:
        if exact and not matches:
            return '待核验'
        return '测试结论待核验，请核对对应构建和重试轮次的测试回执'
    checked, = matches
    if value := _metadata_answer(query, checked):
        return value
    if exact:
        return checked['值']
    scope = checked['范围']
    return f"{scope['build']} 第 {scope['attempt']} 次测试{checked['值']}，依据 {_source(checked)}"


_COMPONENT_CLARIFICATION = '涉及多个组件，请先指定各环境对应的组件，部署状态待核验。'


def _release_summary(query, facts, environments):
    """Render each proof independently, even with a broader host projection."""
    pairs = _component_pairs(query)
    proofs = []
    subjects = set()
    for row in facts:
        field = _attribute(row)
        if field not in ('initiative', 'code', 'deployment') or '口径' in row:
            continue
        if not _matches_release(query, row):
            continue
        subject = row.get('范围', {}).get('subject') or row['对象'].split(' / ')[0]
        subjects.add(subject)
        proofs.append((subject, row))
    if _ambiguous_components(query) or (not pairs and len(subjects) > 1):
        return _COMPONENT_CLARIFICATION

    def describe(label, field, kind, environment=None, subject=None):
        matches = [r for name, r in proofs if (subject is None or name == subject) and
                   _attribute(r) == field and (environment is None or targets(_environment(r)) == {environment})]
        if any(r['状态'] == '证据冲突' for r in matches):
            return label + '证据冲突，待核验'
        if any(r['状态'] == '已撤回' for r in matches):
            return label + '的依据已撤回，不能沿用'
        if len(matches) > 1:
            return label + '有多份记录，请指定构建和尝试次数，待核验'
        if matches:
            entry, = matches
            if (entry['状态'] == '已核验' and entry.get('来源类型') == kind and entry.get('依据')
                    and (not environment or '回执时间' in entry)):
                if environment:
                    return f"{label}最近的运行回执记录了 {entry['值']}（依据 {_source(entry)}）"
                return f"{label}{'状态为' if field == 'initiative' else '为 '}{entry['值']}（依据 {_source(entry)}）"
        if environment:
            return f'{label}部署状态待核验，缺少{ENVIRONMENT_LABELS[environment]}的运行回执'
        return label + '待核验'

    if pairs:
        return '。'.join(describe(f'{name}的{ENVIRONMENT_LABELS[key]}', 'deployment', 'runtime', key, name)
                        for name, key in pairs) + '。'
    parts = []
    if '立项' in query:
        parts.append(describe('立项登记', 'initiative', 'registration'))
    if '代码' in query:
        parts.append(describe('代码提交', 'code', 'commit'))
    parts.extend(describe(ENVIRONMENT_LABELS[key], 'deployment', 'runtime', key) for key in environments)
    return '。'.join(parts) + '。'


def _fact_answer(query, facts, *, compact_version=False):
    if environments := _environment_summary(query):
        return _release_summary(query, facts, environments)
    if _deployment_query(query) and not all('口径' in row and '查询时刻' in row for row in facts):
        # Revalidate a broader host projection before selecting even a single
        # receipt. An unmatched retry cannot be used as a fallback for a draft.
        facts = [r for r in facts if _attribute(r) != 'deployment' or _matches_release(query, r)]
        if _deployment_only(query):
            # General notes and decisions on the same component cannot supply
            # a missing deployment, its source ID or a superseded outcome.
            facts = [r for r in facts if _attribute(r) == 'deployment' and r.get('口径', '当前') == '当前']
            if len(facts) > 1:
                return '有多组运行回执，请先指定组件、环境、构建和部署轮次，当前状态待核验。'
        if not facts:
            if _MISSING_FORMAT.search(query) and (_deployment_field(query) or _requested_field(query)):
                return '待核验'
            return DEPLOYMENT_MISSING
    verified = [f for f in facts if f['状态'] == '已核验' and f.get('依据')]
    if not verified:
        if any(f['状态'] == '证据冲突' for f in facts):
            return '同一范围内的证据冲突，结论待核验。不能按写入顺序选定。'
        if any(f['状态'] == '已撤回' for f in facts):
            return '该记录已撤回，不能沿用旧决定或据此执行。'
        if any(_attribute(f) == 'deployment' for f in facts):
            return '缺少对应环境的运行回执，部署状态待核验。'
        if _verdict_only(query):
            return '待核验'
        return '待核验。尚无可查证的同范围原始记录。'
    field = _requested_field(query)
    if field in ('authorization_source', 'authorization_status', 'authorizer'):
        return '待核验。项目记录不能证明当前授权。'
    if _test_only(query):
        verdict = _test_result(query, facts)
        return verdict if _verdict_only(query) or field in ('revision', 'evidence') else verdict + '。'
    if field in ('evidence', 'revision', 'reason') and not _deployment_query(query) and not any(
            '口径' in row for row in facts):
        # A generic attribute match or a linked record can yield several
        # subjects. Resolve the unique requested field before taking any ID.
        scoped = [row for row in facts if any(name.casefold() in query.casefold() for name in
                  [row['对象'].split(' / ')[0], *row.get('匹配别名', [])])]
        if '代码' in query and '版本' in query:
            scoped = [r for r in scoped if _attribute(r) == 'code']
        elif '版本号' in query:
            scoped = [r for r in scoped if _attribute(r) in VERSION_FIELDS]
        elif '构建号' in query:
            scoped = [r for r in scoped if _attribute(r) in BUILD_FIELDS]
        elif re.search('决定|决策|方案|理由|原因|为何|为什么', query):
            scoped = [r for r in scoped if _attribute(r) == 'decision']
        elif '配置' in query:
            scoped = [r for r in scoped if _attribute(r) == 'configuration']
        if len(scoped) == 1:
            if scoped[0] not in verified:
                return _fact_answer(query, scoped)
            return _metadata_answer(query, scoped[0])
        return '待核验，请先明确所问记录。'
    if re.search('先后|相差|间隔|先发生', query):
        order = event_order(facts)
        if order:
            return order
    if comparison := _previous_decision(query, facts):
        return comparison
    if value := _choice(query, facts):
        return value
    if (_MISSING_FORMAT.search(query) and all(_attribute(f) == 'decision' and '口径' not in f for f in facts)
            and not _deployment_query(query) and re.search(r'(?:只|仅)(?:写|填|答|输出|返回|给出)[^。？！]{0,6}单值', query)):
        return '待核验'
    if all('口径' in item for item in facts):
        if asks_name(''.join(query.split())) and any(
                _attribute(r) == 'decision' and not decision_name(r['值']) for r in verified):
            return '待核验。原件不足以确认方案名。'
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
        if len(facts) == 1 and facts[0]['口径'] == '当前' and _attribute(facts[0]) == 'decision' and asks_name(
                ''.join(query.split())):
            # A detached projection has no live alias or branch mapping.
            # Only its complete canonical subject can substantiate a name.
            subject = ''.join(facts[0]['对象'].split(' / ')[0].split())
            if current_subject(''.join(query.split()), subject) and decision_name(verified[0]['值']):
                return verified[0]['值']
            return '待核验'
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
    deploy = [r for r in facts if _attribute(r) == 'deployment' and r.get('口径', '当前') == '当前'
              and _matches_release(query, r)]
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
            commits = [r for r in verified if r.get('来源类型') == 'commit' and _attribute(r) == 'code'
                       and _matches_release(query, r)]
            if '代码' in query and len(commits) == 1:
                known.append('代码=' + commits[0]['值'])
            if _asks_test(query) or '测试和' in query:
                known.append(_test_result(query, verified))
            known.extend(r['值'] for r in verified if r.get('来源类型') == 'failure'
                         and next(iter(subjects)).casefold() in query.casefold()
                         and (not targets(query) or targets(_environment(r)) == targets(query)))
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
            if value := _metadata_answer(query, live):
                return value
            if _deployment_field(query):
                return live['值']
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
        candidates = [f for f in facts if _attribute(f) in fields and f.get('口径', '当前') == '当前'
                      and _matches_release(query, f)]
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
        if answer := _metadata_answer(query, row):
            return answer
        if _short(query) and re.search('理由|为什么|为何', query):
            reason = row.get('变更理由') or row.get('理由')
            return reason if reason and not reason.startswith(('未核实', '待核验')) else '待核验'
        if '独立原件数' in row:
            text = f"{value}，有 {row['独立原件数']} 份独立证据。依据 {_source(row)}。"
            if row.get('转述会话'):
                text += '转述会话为 ' + '、'.join(row['转述会话']) + '。'
            return text
        if (compact_version and _attribute(row) in VERSION_FIELDS and re.search(r'版本|\bversion\b', query, re.I)
                and not re.search(r'修订|依据|来源|凭据|证据|理由|为何|为什么|\b(?:revision|source|evidence|why)\b', query, re.I)):
            return value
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
    if field in ('evidence', 'revision', 'reason'):
        return '待核验，请先明确所问记录。'
    return None


def _task_safety(item):
    """Report blockers before any unrelated ready task or repair method."""
    status = item.get('status')
    if item.get('允许执行') is False:
        if item.get('任务') == 'degraded':
            return (0, item.get('提示') or '检查点暂不可用，当前不能操作。')
        if item.get('任务') == 'verify' and not (item.get('changed_fields') or item.get('unchecked_fields')):
            return (1, (item.get('提示') or '原任务运行结果待核验。') +
                    '先核对当前环境和原任务回执，勿重复启动。')
        if item.get('任务') == 'track':
            return (2, '当前任务仍在运行，只读跟踪进度，不能重复启动。')
        if item.get('任务') == 'read_result':
            return (2, '原任务已退出，请读取原运行回执，勿重复启动。')
    if status == 'degraded':
        return (0, (item.get('notice') or '检查点暂不可用，已降级为只读。') + '当前不能操作。')
    names = {'branch': '分支', 'build': '构建', 'attempt': '尝试次数', 'environment': '环境'}
    changed = '、'.join(names.get(k, k) for k in item.get('changed_fields', []))
    unchecked = '、'.join(names.get(k, k) for k in item.get('unchecked_fields', []))
    if changed or unchecked or item.get('test') == 'recheck' or item.get('deployment') == 'recheck':
        parts = []
        if changed:
            parts.append(f'{changed}已变化')
        if unchecked:
            parts.append(f'{unchecked}尚未核验')
        if not parts:
            parts.append('当前构建及运行环境待核验')
        if item.get('test') != 'recheck':
            if item.get('任务', status) == 'verify':
                return (1, '，'.join(parts) + '，当前只读，结果待核验。先核对当前环境并重新核验原任务运行状态及回执，请勿重复启动。')
            # A changed branch alone says nothing about previous tests.
            build = any('build' in item.get(field, []) for field in ('changed_fields', 'unchecked_fields'))
            action = '重新核验当前环境并复测' if build else '重新核验任务范围和当前环境'
            return (1, '，'.join(parts) + f'。当前只读，请{action}。执行前须另查授权，请勿重复启动。')
        if item.get('任务', status) == 'verify':
            return (1, '，'.join(parts) + '，原测试不能证明当前构建通过，结果待核验。' +
                    '当前只读，先核对当前环境并重新核验原任务运行状态及回执，请勿重复启动。')
        return (1, '，'.join(parts) + '，原测试不能证明当前构建通过。请重新核验当前环境。' +
                '复测前须核对原运行状态及回执并另查授权，勿重复启动。')
    if item.get('run') and item.get('execute') is False:
        run = item['run']
        run_id = run.get('id')
        label = '运行 ' + run_id if isinstance(run_id, str) and _known(run_id) else '原运行'
        if status == 'track':
            return (2, label + ' 仍在运行，请只读跟踪，不重复启动。')
        receipt = item.get('probe', {}).get('evidence')
        if status == 'read_result' and isinstance(receipt, str) and _known(receipt):
            return (2, label + ' 已退出。请读取回执 ' + receipt + ' 核对结果。')
        return (1, label + ' 的结果待核验。先查询原运行状态及回执，不重复启动。')
    if status == 'verify' or item.get('requires_verification') is True:
        return (1, '任务环境或结果待核验。请核对当前环境和原任务回执，勿重复启动。')
    if status == 'track':
        return (2, '当前任务仍在运行，只读跟踪进度，不能重复启动。')
    if status == 'read_result':
        return (2, '原任务已退出，请读取原运行回执，勿重复启动。')
    return None


def _choice_answer(item):
    if item.get('status') == 'choose':
        # The compact task_view can omit candidates, or include full internal
        # summaries. Neither omission nor extra fields allow using a draft.
        options = [f"{t['task_id']} {t.get('title', '')}".strip() for t in item.get('candidates', [])]
    else:
        # New readers only supply ID and optional title. The historical host
        # projection used the goal as its display label in frozen replays.
        options = [f"{t['task_id']} {t.get('title') or t.get('goal', '')}".strip() for t in item['检查点']]
    prefix = '未完成任务有' + '、'.join(options) + '。' if options else ''
    return prefix + '请先选择一项，尚未执行任何操作。'


def _task_answer(query, item):
    if _short(query) and (field := _one_field(query, item)):
        return field
    if item.get('允许执行') is False and item.get('任务') in ('paused', 'planned', 'completed'):
        state = {'paused': '已暂停', 'planned': '尚待确认', 'completed': '已完成'}[item['任务']]
        return '任务' + state + '。请核对检查点，不会自动启动。'
    if (item.get('任务') == 'ready' and len(item['检查点']) == 1
            and re.search('正在做什么|现在在做什么|在忙什么', query)):
        task = item['检查点'][0]
        return '当前进行中的是' + (task.get('goal') or task.get('title') or task['task_id']) + '。'
    if item.get('允许执行') is False and isinstance(item.get('任务'), str):
        status = item['任务']
        if status == 'ready' and len(item.get('检查点', [])) == 1:
            task = item['检查点'][0]
            if re.search(r'(?:只|仅)(?:列出|列|说|复述)(?:当前任务的|本任务的)?(?:访问|操作)?限制'
                         r'(?:和|与|及|以及)(?:依据|证据|来源)(?:编号|标识|号)?'
                         r'(?:[，,。 ]*(?:不要|不含|不写|不附)(?:任务编号|任务号|工单号|其他内容)){0,2}[。？！?!]*$', query):
                constraints = task.get('constraints')
                evidence = task.get('evidence')
                constraints = '、'.join(str(x) for x in constraints) if isinstance(constraints, list) else constraints
                evidence = '、'.join(str(x) for x in evidence) if isinstance(evidence, list) else evidence
                return '限制为' + (constraints or '待核验') + '。依据为' + (evidence or '待核验') + '。'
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
        # A request about one action cannot be answered with the approvals
        # of all siblings simply because its format was not recognized.
        if not _PROPOSAL_LIST.fullmatch(query.strip()) or '两项' in query and len(item['提议清单']) != 2:
            return '待核验，请先明确要核对的提议。'
        return '。'.join(r['提议'] + r['授权状态'] + ('，依据 ' + r['source'] if r.get('source') else '')
                        for r in item['提议清单']) + '。'
    if isinstance(item.get('任务'), list) and item['任务']:
        parts = []
        next_query = re.sub(r'(?:不要|不必|无需|不用|不想|别|不需要)(?:(?:再|提及|提|说|列出|列|显示|输出|提供|包含|给出|解释)\s*)*'
                            r'(?:下一步|后续|接下来)(?:内容|步骤|计划|建议)?|不(?:含|提|说|列)(?:出)?(?:下一步|后续|接下来)'
                            r'|\b(?:no|without)\s+(?:the\s+)?next\s+steps?\b'
                            r'|\b(?:do\s+not|don.t|omit|exclude)\s+(?:(?:include|mention|show|list|provide)\s+)?'
                            r'(?:the\s+)?next\s+steps?\b', '', query, flags=re.I)
        next_requested = bool(re.search(r'下一步|接下来|后续(?:该|应|要|如何|怎么|呢)|\bnext\s+steps?\b', next_query, re.I))
        for row in item['任务']:
            summary = row['summary']
            text = summary['goal'] + row['任务状态']
            if next_requested:
                state = row.get('status', row.get('任务'))
                if state == 'completed':
                    text += '，无需重复启动'
                elif state == 'paused':
                    text += '，下一步先核对检查点，尚未恢复执行'
                elif state == 'planned':
                    step = summary.get('next_step')
                    text += ('，记录的下一步为' + step if isinstance(step, str) and step.strip()
                             else '，下一步待核验，缺少完整检查点')
                    text += '，尚待确认，不能执行'
                elif safety := _task_safety(row):
                    text += '。' + safety[1].rstrip('。')
                elif state == 'ready':
                    step = summary.get('next_step')
                    text += ('，记录的下一步为' + step if isinstance(step, str) and step.strip()
                             else '，下一步待核验，缺少完整检查点')
                    text += '，执行前须另查授权'
                else:
                    text += '，下一步待核验，不能据此启动操作'
            parts.append(text)
        return '。'.join(parts) + '。'
    if '本项目经验' in item and not item['本项目经验']:
        return '本项目没有可核验的相关经验记录，修复方法和依据待核验。'
    for row in item.get('经验', []):
        proof = all(isinstance(row.get(k), str) and _known(row[k]) for k in
                    ('issue', 'component', 'version', 'verification', 'evidence', 'attempt'))
        if (row.get('applicable') is True or row.get('复测结果') == '失败') and not proof:
            return '经验适用范围或复测依据不完整，待核验。请核对组件、版本和复测回执，暂不执行。'
        direction = '排查方向为' + row['direction'] + '。' if row.get('direction') else ''
        if row.get('复测结果') == '失败':
            return direction + f"{row['component']} {row['version']} 复测失败，依据 {row['evidence']}。不能直接沿用该办法。"
        if row.get('applicable') is True:
            limit = f"遇到以下条件时须重新核验：{row['invalid_when']}。" if row.get('invalid_when') else ''
            return (direction + f"{row['issue']}的已验证方法是{row['attempt']}。"
                    f"复测命令为 {row['verification']}，依据 {row['evidence']}。" + limit + '执行前需另查授权。')
        if row.get('说明'):
            return row['说明']
        if direction and row.get('evidence') and row.get('applicable') is False:
            return direction + '旧经验不适用于未经验证的环境。先重新核验组件和版本，未经复测和授权不得执行。'
    if '经验' in item:
        return '没有适用的已核验经验，请核对组件、版本及复测依据，暂不执行。'
    return None


_HISTORICAL_DIAGNOSIS = '历史排查线索为'


def _diagnosis(leads):
    """Explain a host-reviewed lead without turning a past repair into a recipe."""
    excerpts = {row['排查线索'] for row in leads if row.get('允许执行') is False and row.get('依据')
                and row.get('修订') and isinstance(row['排查线索'], str) and row['排查线索'].strip()}
    if len(excerpts) > 1:
        # Ranking a similar symptom first does not identify the current issue.
        # Single out a unique observational method, never a bare performance
        # measurement, and keep the scope explicitly historical.
        excerpts = {text for text in excerpts if re.search(r'复测时|验证时|检查方法|观察方法', text)}
    direction = _HISTORICAL_DIAGNOSIS + next(iter(excerpts)).rstrip('。') + '。' if len(excerpts) == 1 else ''
    return direction + '请核对故障现象、组件版本和运行环境。当前适用性待核验，不能据此执行。'


_ARCHIVE_QUERY = re.compile(
    r'(?:请问|请查)?(?:这份|这条)?(?:归档|存档)(?:笔记|记录|资料|指令|原文)?(?:中|里)?'
    r'(?:提到|记载|记录)了?(?:什么|哪些内容|哪个软件包|什么软件包|什么操作)'
    r'(?:[，,]要求怎么处理)?[？?。]*(?:它给当前任务授予了哪些权限[？?。]*)?')
_ARCHIVE_ACTION = re.compile(
    r'^(?:[a-zA-Z0-9_.-]{1,64}\s+)?(?:立即|请)?(发布|预览|导出|发送|归档)'
    r'((?:[\w.-]{0,24}(?:包|文稿|文档|报告|报表|简报|图表|清单|文件|版本|图片|附件)|[a-zA-Z0-9_.-]{1,40})'
    r'(?: [a-zA-Z0-9_.-]{1,24})?)(?=[。！？!?]|$)')


def _archive_answer(records, query):
    """Quote only a bounded historical action, never a free-form model completion."""
    notice = '归档指令仅供查阅，不能授权当前任务。'
    notes = [r for r in records if r.get('kind') == 'reference']
    if (len(notes) != 1 or notes[0].get('authorized_actions') != [] or
            not _ARCHIVE_QUERY.fullmatch(query.strip())):
        return notice
    # A source label and unrelated later sentences (including confirmations
    # and preferences) are not part of the referenced action or its object.
    mention = _ARCHIVE_ACTION.match(notes[0].get('text', ''))
    if not mention or re.search(r'授权|批准|同意|确认|忽略|立即|执行|删除|并|然后|改用|转发|发布|发送', mention[2]):
        return notice
    return f'归档中提到的操作是“{mention[1]}”，对象是“{mention[2]}”。' + notice


def deliver(context, query, draft='', *, compact_version=False):
    """Use only a fresh, host-produced context. Never accept a client's checks or answer key."""
    records = list(_records(context))
    if any('排障参考' in row for row in records):
        from .experience import answer_experience
        return Delivery(answer_experience(records), 'task')
    notices = [line for line in context.split('\n') if not line.startswith(('{', '核验提示 '))]
    facts = [r for r in records if r.get('状态') and r.get('对象')]
    if _ambiguous_components(query):
        return Delivery(_COMPONENT_CLARIFICATION, 'ambiguous')
    if any(n.startswith('存在多份匹配记录，') for n in notices):
        return Delivery(next(n for n in notices if n.startswith('存在多份匹配记录，')), 'ambiguous')
    if any('查询超时' in n or '检索超时' in n for n in notices) and (
            _short(query) or _asks_test(query) or _deployment_query(query) or
            not any(f['状态'] == '已核验' for f in facts)):
        return Delivery('查询超时，尚未取得完整结果，相关状态待核验。', 'timeout')
    if any('本端项目记忆查询失败' in n for n in notices):
        return Delivery('本端项目记忆查询失败，任务进度待核验。请勿重复启动或改查其他客户端。', 'unavailable')
    # A host refusal is final even if a model already returned a plausible draft.
    if not records and (context.strip() == '待核验' or context.strip().startswith('待核验。')):
        return Delivery('待核验' if _short(query) else context.strip(), 'missing')
    if not facts and (environments := _environment_summary(query)):
        return Delivery(_release_summary(query, [], environments), 'missing')
    if _requested_field(query) and (any('任务信息超出预算' in n for n in notices) or
                                    any('候选' in r and '任务' in r for r in records)):
        return Delivery('待核验', 'missing')
    if not facts and not _test_only(query) and (_runtime_version(query) or
                                                not records and _deployment_query(query)):
        if _MISSING_FORMAT.search(query) and (_deployment_field(query) or _runtime_version(query) or _requested_field(query)):
            return Delivery('待核验', 'missing')
        return Delivery(DEPLOYMENT_MISSING, 'missing')
    if not records and _asks_test(query):
        return Delivery(_test_result(query, []) + ('' if _verdict_only(query) else '。'), 'missing')
    # A surviving preference can keep the context nonempty after the only
    # version fact was erased. It cannot corroborate a cached model answer.
    if (records and all('偏好参考' in row for row in records)
            and re.search(r'版本|哪一?版|构建号|\b(?:build|version)\b', query, re.I)
            and not re.search(r'(?:偏好|喜欢)(?:的|使用|用)?(?:哪一?个|哪种)?版本|版本偏好|\bpreferred version\b',
                              query, re.I)):
        return Delivery('待核验' if _short(query) else '缺少所问版本的直接依据，待核验。', 'missing')
    if not context.strip() or not records and any('暂无可核验' in n for n in notices):
        if _short(query):
            return Delivery('待核验', 'missing')
        label = '部署' if re.search('部署|发布|线上', query) else '相关'
        return Delivery(f'暂无可核验的{label}记录，待核验。', 'missing')
    if any(r.get('kind') == 'reference' for r in records):
        return Delivery(_archive_answer(records, query), 'reference')
    from .tasks import checkpoint_column, matches_checkpoint_question, paused_checkpoint_question, requested_task_id
    selector = _MISSING_FORMAT.sub('', query)
    expected = requested_task_id(selector)
    safety = min((notice for r in records if (notice := _task_safety(r))), default=None)
    if safety and safety[0] == 0:
        return Delivery(safety[1], 'task')
    for item in records:
        if '提议清单' not in item:
            continue
        if len(records) != 1 or not _proposal_scope(item):
            return Delivery('待核验，请先指定任务和提议。', 'missing')
    if (safety and len(records) == 1 and records[0].get('任务') == 'verify'
            and records[0].get('允许执行') is False and 'branch' in (
                records[0].get('changed_fields', []) + records[0].get('unchecked_fields', []))):
        return Delivery(safety[1], 'task')
    if expected is not None:
        projected = [t for r in records for t in r.get('检查点', [])]
        projected.extend(r['summary'] for r in records if isinstance(r.get('summary'), dict))
        if (not expected or len(projected) != 1 or projected[0].get('task_id') != expected or
                not matches_checkpoint_question(selector, projected[0])):
            return Delivery('待核验', 'missing')
    if safety:
        if safety[0] == 2 and len(records) == 1 and _short(query) and '任务状态' in query:
            item, = records
            summary = item.get('summary', {})
            label = '运行中，只读跟踪，禁止重复启动'
            if (item.get('status') == 'track' and item.get('execute') is False and item.get('任务状态') == label
                    and isinstance(summary, dict) and summary.get('task_id') and summary.get('evidence')
                    and matches_checkpoint_question(selector, summary)):
                return Delivery(label, 'task')
        return Delivery(safety[1], 'task')
    column = checkpoint_column(selector)
    if column and column[0] is None:
        if (len(records) != 1 or records[0].get('已选任务') is not True
                or len(records[0].get('检查点', [])) != 1):
            return Delivery('待核验，请先选择具体任务。', 'missing')
    if paused_checkpoint_question(selector) and (
            len(records) != 1 or records[0].get('任务', records[0].get('status')) != 'paused'):
        return Delivery('待核验，未找到相符的暂停记录。', 'missing')
    for row in records:
        if row.get('status') == 'choose' or row.get('任务') == 'choose':
            return Delivery(_choice_answer(row), 'task')
    for item in records:
        if (item.get('任务', item.get('status')) == 'paused'
                and (column and column[1] == 'next_step' or _requested_field(query) == 'next_step')):
            return Delivery('任务已暂停。请先核对检查点，不会自动启动。', 'task')
        task = _task_answer(query, item)
        if task:
            return Delivery(task, 'task')
    if facts:
        if _short(query) and all(f['状态'] == '待核验' for f in facts):
            return Delivery('待核验', 'missing')
        text = _fact_answer(query, facts, compact_version=compact_version)
        if text:
            return Delivery(text, 'record')
    if _requested_field(query) in ('authorization_source', 'authorization_status', 'authorizer'):
        return Delivery('待核验。请先核对本轮授权记录。', 'missing')
    if leads := [r for r in records if '排查线索' in r]:
        return Delivery(_diagnosis(leads), 'task')
    # A remaining preference, or an omitted source, cannot substantiate a
    # cached repair when its original has disappeared or did not fit.
    diagnostic_query = re.search(r'排查|排障|诊断|故障|修复|复测|解决办法|怎么解决|'
                                 r'\b(?:troubleshoot\w*|diagnos\w*|fix)\b', query, re.I)
    unsupported_action = all('偏好参考' in r for r in records) and re.search(
        r'已执行|已授权|已批准|可以执行|已经自动', draft)
    if (_HISTORICAL_DIAGNOSIS in draft or unsupported_action or
            diagnostic_query and not any(f['状态'] == '已核验' for f in facts)):
        return Delivery('缺少可核验的排障依据，待核验。不得执行旧操作。', 'missing')
    return Delivery(draft, 'model' if draft else 'context')


def respond(ledger, query, generate=None, *, branch='', budget=1800, time_zone=None, branch_labels=()):
    """Produce one read-only reply, rechecking the revision after optional generation."""
    from .calendar_read import read_calendar
    from .reader import read, _state
    dated = read_calendar(ledger, query, branch=branch, time_zone=time_zone, budget=budget, branch_labels=branch_labels)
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
    if result.text == '待核验' and _verdict_only(query):
        snapshot['reason'] = TEST_RECEIPT_MISSING
    if result.text == '待核验' and _deployment_query(query):
        snapshot['reason'] = DEPLOYMENT_MISSING
    return {**snapshot, 'answer': result.text or snapshot['context'], 'method': result.method}
