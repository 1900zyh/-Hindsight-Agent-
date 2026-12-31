"""Resolve host-selected calendar expressions in a specified local time zone."""
from __future__ import annotations

from datetime import datetime, timedelta, tzinfo
import re

from .ledger import instant


_CALENDAR = re.compile(
    r'(?:(?:(?P<year>[0-9]{4})年)?(?P<month>[0-9]{1,2})月(?P<day>[0-9]{1,2})[日号]'
    r'|(?P<week>上|本|这)周(?P<weekday>[一二三四五六日天])|(?P<relative>昨天|今天|前天))'
    r'(?P<time>中午|零点|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)')


def query_instant(value, *, now, zone):
    """Interpret one time expression, never guess the time of an entire day.

    An omitted calendar year means the local query year. Weeks begin on Monday.
    ISO timestamps still need their own explicit offset. For repeated or missing
    local times the host must disambiguate with an offset-bearing timestamp.
    """
    if not isinstance(zone, tzinfo):
        raise ValueError('an explicit time zone is required')
    if value is None:
        return instant(now)
    match = _CALENDAR.fullmatch(''.join(value.split())) if isinstance(value, str) else None
    if not match:
        return instant(value)
    today = datetime.fromtimestamp(instant(now), zone).date()
    if match['week']:
        weekday = '一二三四五六日'.index(match['weekday'].replace('天', '日'))
        offset = weekday - today.weekday() - (7 if match['week'] == '上' else 0)
        day = today + timedelta(days=offset)
    elif match['relative']:
        day = today - timedelta(days={'前天': 2, '昨天': 1, '今天': 0}[match['relative']])
    else:
        day = today.replace(year=int(match['year'] or today.year), month=int(match['month']), day=int(match['day']))
    clock = {'中午': '12:00', '零点': '00:00'}.get(match['time'], match['time'])
    local = datetime(day.year, day.month, day.day, *map(int, clock.split(':')))
    stamps = {local.replace(tzinfo=zone, fold=fold).timestamp() for fold in (0, 1)}
    if len(stamps) != 1 or datetime.fromtimestamp(next(iter(stamps)), zone).replace(tzinfo=None) != local:
        raise ValueError('ambiguous or missing local time')
    return stamps.pop()


def describe_time(claim, row, at, known, now, zone):
    """Keep the business instant, receipt date and knowledge scope distinct."""
    def local(stamp):
        return datetime.fromtimestamp(stamp, zone)

    def date(stamp):
        day = local(stamp)
        return f'{day.year}年{day.month}月{day.day}日'

    def fmt(stamp):
        return local(stamp).isoformat()

    if known < now:
        view = '当时可知' if known == at else '按指定获知截止时间'
    else:
        view = '当前' if at == now else ('按现有证据回看' if at < now else '未来计划')
    phase = '历史' if at < now else ('当前' if at == now else '计划')
    kind = {'deployment': claim.environment + '部署', 'code': '代码', 'decision': '决定'}.get(
        claim.attribute, claim.attribute)
    status = {'verified': '已核验', 'unverified': '待核验', 'withdrawn': '已撤回', 'conflict': '证据冲突'}
    item = {'对象': claim.label(), '查询时刻': fmt(at), '获知截止': fmt(known), '口径': view,
            '时态': date(at) + '的' + phase + kind, '状态': status[row['status']]}
    if row['status'] == 'verified':
        item.update(值=row['value'], 生效=fmt(row['effective']), 入库=fmt(row['recorded']), 依据=row['evidence'])
        if claim.attribute == 'deployment':
            item['回执时间'] = fmt(row['effective'])
            item['时态'] = date(row['effective']) + '的' + kind + '回执（' + phase + '）'
            item['说明'] = '仅证明该环境在回执时间的状态。'
        if row['until'] is not None:
            item['结束'] = fmt(row['until'])
        if row['action'] == 'change' and (row['reason'] or claim.attribute == 'decision'):
            item['变更理由'] = row['reason'] or '待核验，未记录变更理由'
        if row['recorded'] > at:
            item['时序'] = f'这条记录于{date(row["recorded"])}入库。按现有材料可以核实{date(at)}的事实。'
    elif row['status'] == 'unverified' and known < now:
        item['说明'] = '截至该时刻没有可用依据，当时无法确认。'
    return item
