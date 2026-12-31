"""Read a local decision at a host-zoned point or resume a task by activity date.

The bridge accepts only a small, unambiguous grammar. A whole day is eligible
only when no relevant boundary occurs inside it. Other questions retain the
ordinary reader, and unsupported historical requests never fall through to it.
"""
from dataclasses import dataclass
from datetime import timedelta, timezone
import json
import re

from .answers import timeline
from .history import query_instant
from .ledger import Claim, encode
from .reader import _short, _state


_DATE = re.compile(r'(?<!\d)(?:(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]|'
                   r'(\d{4})-(\d\d)-(\d\d)|(昨天|前天|[上本这]周[一二三四五六日天]))'
                   r'(中午|零点|\d{1,2}:\d\d(?::\d\d)?)?(?!\d)')
_HISTORY = re.compile(r'\d+月\d|\d{4}[-/]\d+|昨天|前天|[上本这]周|当时|当日|那天|那时|历史方案|去年|前年')
_PAST_RELEASE = re.compile(r'上个?月|上个?季度|上个?星期|[0-9一二三四五六七八九十两]+(?:天|周|个月)前|'
                           r'曾经|以前|过去|此前|当初|最初|历史|上次发布|上次上线|上次部署|回退前|变更前')
_KNOW = re.compile(r'知道|已知|可知|获知|获证|确认|核实|有证据|有记录|入库|掌握')
_ACTUAL = re.compile(r'实际|真实|回看|用(?:的|了)?(?:哪|什么)|执行的')
_NOW = re.compile(r'当前|现在|目前|现行|如今')
_OTHER_DATE = re.compile(r'\d+月|上次|之前|前一次|年前|天前|周前|\d+[./]\d+|[一二三四五六七八九十]+月')
# Match the whole question after removing exactly one project-local subject.
# A substring of another component's name must not select its decision.
_WORDS = re.compile(
    r'请问|请查(?:询)?|请|告诉我|项目|系统|当时|当日|那天|那时|历史|实际|真实|回看|执行|采用|启用|'
    r'使用|用|现在|目前|当前|现行|如今|分别|各自|选择|决定|方案名?|状态|策略|规则|方式|哪个|哪种|哪套|'
    r'哪一[个种套项]|什么|知道|已知|可知|获知|获证|掌握|有证据|有记录|确认|核实|可否|能否|能不能|'
    r'是否|可以|已经|情况|依据|来源|编号|只答|只填|只写|只输出|仅答|仅写|当初|生效|运行|'
    r'[了的又是能已可在与和及都各吗呢为有？?！!。，、,「」“”《》]')


def _zone(value):
    if value == 'UTC':
        return timezone.utc
    match = re.fullmatch(r'UTC([+-])(\d\d):([0-5]\d)', value) if isinstance(value, str) else None
    if not match:
        return None
    minutes = int(match[2]) * 60 + int(match[3])
    if minutes > 14 * 60 or (not minutes and match[1] == '-'):
        return None
    return timezone(timedelta(minutes=minutes if match[1] == '+' else -minutes))


def _claim(db, text, original, branch):
    claims = []
    for key, in db.execute("""SELECT DISTINCT claim FROM events
            WHERE json_extract(claim,'$.attribute')='decision'
            AND NOT blocked(json_extract(payload,'$.turn_ref'))"""):
        claim = Claim(**json.loads(key))
        if claim.branch and claim.branch != branch:
            continue
        subject = ''.join(claim.subject.split())
        if claim.subject in original and subject in text:
            intent = text.replace(subject, '', 1)
            if not _WORDS.sub('', intent):
                claims.append((claim, intent))
    if len(claims) == 1:
        (claim, intent), = claims
        if not (claim.environment or claim.build or claim.attempt):
            return claim, intent
    return None


@dataclass(frozen=True)
class DecisionPlan:
    """Local interpretation only. Relative dates must still match at delivery."""
    points: tuple
    zone: timezone
    show_clock: bool
    revision: int


def _checked(ledger, revision, result):
    if revision != result['revision'] or revision != _state(ledger):
        raise RuntimeError('revision changed during calendar read')
    return result


def _pending(ledger, revision, budget, reason):
    text = '待核验。' + reason
    if len(text.encode()) > budget:
        text = '待核验' if budget >= 9 else ''
    return _checked(ledger, revision, dict(revision=revision, context=text, answer=text, method='missing',
                                           retrieved=[], injected=[]))


def read_calendar(ledger, query, *, branch='', time_zone=None, budget=1800, task_lookup=None,
                  decision_claims=()):
    """Return None only for nonhistorical queries. Never load a remote source."""
    if not isinstance(query, str) or not isinstance(branch, str) or type(budget) is not int or budget < 0:
        raise ValueError('invalid calendar request')
    text = ''.join(query.split())
    release_history = (re.search('版本|构建号|部署|上线|哪一?版|运行回执', text) and
                       (_PAST_RELEASE.search(text) or re.search(r'\d+月', text)))
    decision = re.search('方案|决定|策略|采用|规则', text)
    historical = (_HISTORY.search(text) or release_history or decision and
                  (_PAST_RELEASE.search(text) or _OTHER_DATE.search(text)))
    current = not historical and decision_claims and decision and _NOW.search(text)
    if not historical and not current:
        return None
    stamp = _state(ledger)

    def finish(result):
        return _checked(ledger, stamp, result)

    def pending(reason):
        return _pending(ledger, stamp, budget, reason)

    dates = list(_DATE.finditer(text))
    zone = _zone(time_zone)
    if current:
        with ledger.connect() as db:
            match = _claim(db, text, query, branch)
        if not match:
            return pending('请指定同一项目内唯一的方案名称和适用范围。')
        claim, _ = match
        if claim not in decision_claims:
            return None
        if not zone:
            return pending('请核对项目时区。')
        return DecisionPlan(((claim, None, None),), zone, True, stamp)
    if not zone or len(dates) != 1:
        return pending('请核对项目时区并指定一个明确日期。')
    date, = dates
    year, month, day, iso_year, iso_month, iso_day, relative, clock = date.groups()
    year, month, day = year or iso_year, month or iso_month, day or iso_day
    calendar = relative or ((year + '年' if year else '') + month + '月' + day + '日')
    now = ledger.clock()
    try:
        at = query_instant(calendar + (clock or '零点'), now=now, zone=zone)
    except (ValueError, OSError, OverflowError):
        return pending('日期或时刻无效。')
    if at >= now or not clock and at + 86400 > now:
        return pending('请指定已过去的时刻。')
    # A dated continuation names the day of activity. Read only the latest
    # eligible checkpoint, never the historical permissions from that day.
    if text[:date.start()] in ('继续', '恢复', '请继续', '请恢复'):
        task = re.fullmatch(r'的?([\w-]{1,128}?)(?:工作|任务)[。！!？?]?', text[date.end():])
        if (clock or not task or task[1] not in query or task[1] == '的'
                or re.search('当时|已知|昨天|曾经|历史|当日|那天', task[1])):
            return pending('请指定要接续的任务及其活动日期。')
        if task_lookup is not None:
            from .task_resume import read_task
            snapshot = read_task(ledger, branch, task_lookup, query, selector=task[1],
                                 window=(at, at + 86400), budget=budget)
            if snapshot is None:
                return pending('未能核验原任务及其当前环境。')
            return finish(snapshot)
        from .tasks import TaskStore
        store = TaskStore(ledger.directory / 'tasks.sqlite3', ledger.scope.client, ledger.scope.project)
        result = store.resume(task[1], environment={'branch': branch}, activity_window=(at, at + 86400))
        if result['status'] == 'degraded':
            return pending('任务记录暂不可用，请先核实原任务，勿重复启动。')
        if result['status'] == 'choose':
            choices = [{k: t[k] for k in ('task_id', 'title') if k in t} for t in result['candidates']]
            note = '当天有多项匹配任务，请先选择具体任务。'
        elif result['task']:
            choices = [{k: v for k, v in result['summary'].items() if k != 'branch'}]
            note = '当日有活动，以下为当前检查点。' + result.get('notice', '')
        else:
            return pending('未查到当天有检查点的可接续任务。')
        context = encode({'任务': result['status'], '允许执行': False, '检查点': choices, '提示': note})
        if len(context.encode()) > budget:
            return pending('任务信息超出预算，请先核实范围和限制。')
        return finish(dict(revision=stamp, context=context, answer=context, method='context',
                           retrieved=[], injected=[]))
    subject_query = text[:date.start()] + text[date.end():]
    with ledger.connect() as db:
        match = _claim(db, subject_query, query, branch)
        if not match:
            return pending('请指定同一项目内唯一的方案名称和适用范围。')
        claim, intent = match
        knowledge = _KNOW.search(intent)
        for event in ledger._events(db, claim):
            if event['action'] == 'withdraw' and at <= event['effective'] <= now:
                return pending('相关来源不完整。' if event['excluded'] else '相关决定已撤回。')
            if event['action'] == 'correct' and knowledge and at < event['recorded'] <= now:
                return pending('当时记录无法确认，请单独核实现行依据。')
            if not clock:
                boundaries = [event['effective'], event['until']]
                if knowledge:
                    boundaries.append(event['recorded'])
                if any(t is not None and at < t < at + 86400 for t in boundaries):
                    return pending('无法确定全天状态，请指定具体时刻。')
    points = []
    # “当时知道用什么方案吗” requests knowledge alone. Only a separate
    # business-time clause can authorize adding subsequently acquired facts.
    clauses = re.split(r'[。？，、,?!]|[及和与](?=系统|当时|当日|实际|真实)', intent)
    if not knowledge or any(_ACTUAL.search(c) and not (_KNOW.search(c) or _NOW.search(c)) for c in clauses):
        points.append((claim, at, None))
    if knowledge:
        points.append((claim, at, '当时'))
    if _NOW.search(intent):
        points.append((claim, None, None))
    plan = DecisionPlan(tuple(points), zone, bool(clock), stamp)
    if claim in decision_claims:
        return plan
    return local_decision(ledger, query, plan, budget)


def local_decision(ledger, query, plan, budget):
    points, zone, clock = plan.points, plan.zone, plan.show_clock

    try:
        # timeline checks revisions and resolves with checked={} so a local
        # pointer to an online original cannot serve as historical proof.
        snapshot = timeline(ledger, points, zone=zone, budget=budget)
    except ValueError:
        return _pending(ledger, plan.revision, budget, '历史对照超出预算或日期无法确认。')
    entries, answers = [], []
    for line in snapshot['context'].split('\n')[1:]:
        item = json.loads(line)
        # The end of an interval may come from a different unverified source.
        item.pop('结束', None)
        entries.append(encode(item))
        answers.append(point_answer(item, clock, query if len(points) == 1 else ''))
    snapshot.update(context='\n'.join([snapshot['context'].split('\n')[0], *entries]),
                    answer=''.join(answers), method='record')
    if max(len(snapshot[k].encode()) for k in ('context', 'answer')) > budget:
        return _pending(ledger, plan.revision, budget, '历史对照超出预算。')
    return _checked(ledger, plan.revision, snapshot)


def point_answer(item, clock, query):
    label = item['口径']
    if label != '当前':
        label += ' ' + item['查询时刻'][:19 if clock else 10]
    if item['状态'] == '已核验' and item.get('依据'):
        if _short(query):
            if re.search(r'(?:只|仅)(?:答|填|写|输出)(?:来源|依据)(?:编号)?[。？！!?]*$', ''.join(query.split())):
                return '、'.join(item['依据'])
            return item['值']
        return label + '采用' + item['值'] + '（依据 ' + '、'.join(item['依据']) + '）。'
    status = item['状态']
    if item['口径'] == '当时可知' and status == '待核验':
        status = '当时无法确认，待核验'
    return label + '，' + status + '。'
