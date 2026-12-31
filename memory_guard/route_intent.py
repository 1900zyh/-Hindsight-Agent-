"""Match a natural route question against one decision label, without its value.

The caller handles project scope, ambiguity across matches, current revisions
and delivery. A quoted nickname still requires a canonical route field.
"""
import re


_FIELD = re.compile(r'(.+?)(路线|线路|通道)$')
_NOW = r'(?:现在|目前|当前|今天|这次|这回|现行|最终)?'
_ASK = r'(?:请问|请查|请确认)?'
_SHOULD = r'(?:应该|该|应|要|得)?'
_LINE = r'(?:哪一?条(?:路线|线路|线)|哪一?线)'
_CHANNEL = r'哪一?[条个]通道'
_SIGNS = r'指引牌|指示牌|导览牌|路标|标识牌'
_DIRECTION = {
    '运入': r'运入|运进(?:去|来)?', '运出': r'运出(?:去|来)?',
    '送入': r'送入|送进(?:去|来)?', '送出': r'送出(?:去|来)?',
    '搬入': r'搬入|搬进(?:去|来)?', '搬出': r'搬出(?:去|来)?',
    '入楼': r'入楼|进楼', '出楼': r'出楼|离楼',
}
_QUOTES = (('“', '”'), ('‘', '’'), ('「', '」'), ('"', '"'))
_CHANNEL_DIRECTION = re.compile(r'(入园|离园|出园|入场|进场|出场|离场|入楼|出楼|入馆|出馆|运入|运出|送入|送出|搬入|搬出)$')
_PASSAGE = {
    '入口': r'进(?:入|去|来)?', '出口': r'出(?:去|来)?',
    '入场': r'进(?:场|去|来)?', '进场': r'进(?:场|去|来)?',
    '出场': r'(?:离场|出(?:场|去|来)?)', '离场': r'(?:离场|出(?:场|去|来)?)',
}
_ARRIVAL = re.compile(r'进场|入场|到场')
_DEPARTURE = re.compile(r'离场|出场|散场|退场')
_VENUE = re.compile(r'([\w-]{0,46}(?:营地|码头|中心|馆|站|厅|剧院|影院|园区|公园|市集|集市|展会|博览会|博会|(?<![布撤])展))'
                    r'((?:上午|下午|早|午|晚|夜|第[一二三四五六七八九十0-9]+)场)?')


_MODES = {'坐船': ('轮渡', '渡船'), '坐轮渡': ('轮渡',), '坐游船': ('游船',),
          '步行': ('步行',), '骑车': ('骑行',), '骑行': ('骑行',), '乘车': ('乘车',)}
_GUIDE = r'(?:照|看|按|根据)([\w-]+?(?:导览图|路线图|指示牌|指引牌))上(?:的标注|的标记)?，'
_TRIP = re.compile(_ASK + '(?:' + _GUIDE + r')?(?:从|由)([\w-]+?)(' + '|'.join(_MODES) +
                   r')(?:到|至|去|前往)([\w-]+?)，?(?:按(?:目前|现在|当前)的安排)?' +
                   _NOW + _SHOULD + r'(?:走|坐|选|搭|乘|搭乘)' + _LINE)
_DEVICE = re.compile(_ASK + r'我?(?:推着|带着|携带)([\w-]+?)(进站|出站|入场|出场|入园|离园)，'
                     r'([\w-]+?)的?(' + _SIGNS + r')(?:让|要求|建议)?(?:走|用)' + _CHANNEL)
_CARGO = re.compile(_ASK + r'([\w-]+?)(?:里|内)给([\w-]+?)送([\w-]+?)的车，?' + _NOW + _SHOULD +
                    r'(?:从|走)' + _CHANNEL + r'(进|出|进场|离场)')


def _journey(question, base):
    trip = _TRIP.fullmatch(question)
    if not trip:
        return False
    guide, start, mode, end = trip.groups()
    prefix = guide + '上' if guide else ''
    return any(base == prefix + start + via + end + join + travel for travel in _MODES[mode]
               for via in ('到', '至', '前往') for join in ('', '的'))


def _same_venue(stated, base):
    # Parse the recorded location independently. The longest venue name
    # keeps e.g. a branch hall distinct from its parent hall.
    venue = _VENUE.match(base)
    if not venue or re.search(r'到|至|前往', base):
        return False
    # Only these place types may stand alone. The caller still requires
    # exactly one eligible match for the nickname across all venues.
    return stated == venue[0] or (stated in ('营地', '码头') and not venue[2] and venue[1].endswith(stated))


def _quoted(question, name, base, field):
    # Do not infer a nickname from a substring or from an adjacent property.
    if len(name) < 2:
        return False
    quoted = next((left + name + right for left, right in _QUOTES if left + name + right in question), None)
    if not quoted:
        return False
    noun = re.escape(quoted)
    # Keep a stated venue or session bound to the canonical subject. An
    # opening-time phrase modifies the visit, not the stored venue name.
    place = re.fullmatch(_ASK + r'([\w-]{2,48}?)(?:开门后|开放后|开场后)?，(' + noun + r'.+)', question)
    if place:
        if not _same_venue(place[1], base):
            return False
        question = place[2]
    if field in ('路线', '线路'):
        team = re.fullmatch(_ASK + r'([\w-]{1,24}(?:队|组|协会))(?:说|提到)的' + noun +
                            r'，?' + _NOW + _SHOULD + r'(?:走|选|用)' + _LINE, question)
        if team:
            # A project-local alias alone does not identify who uses it.
            # Require an explicit group in the same canonical route label.
            return base in (team[1], team[1] + name, team[1] + '的' + name)
        group = re.fullmatch(_ASK + r'(?:今晚|今天|这次)?' + noun + r'这(队|组|班)([\w-]+?)' +
                             _SHOULD + r'(?:走|选|按)' + _LINE, question)
        if group:
            return base.endswith(group[1] + group[2])
        speaker = re.fullmatch(_ASK + r'([\w-]{2,32}?)的?(?:同事|工作人员|领队)(?:说|提到)的(' + noun + r'.+)', question)
        if speaker:
            if not _same_venue(speaker[1], base):
                return False
            question = speaker[2]
        return bool(re.fullmatch(_ASK + r'(?:(?:小队|队员|大家|领队|同事|朋友)?说要走)?' + noun +
                                 r'的?(?:路线|线路)，?(?:现定|选定|确定|最后定|现在定)的?是?哪一?条', question)
                    or re.fullmatch(_ASK + noun + _NOW + r'(?:具体)?' + _SHOULD + r'(?:走|选|用)' + _LINE, question))
    if field == '通道':
        arrival, departure = _ARRIVAL.search(name), _DEPARTURE.search(name)
        if (arrival and base.endswith(('离场', '出场', '出口')) or
                departure and base.endswith(('进场', '入场', '入口'))):
            return False
        for suffix, motion in _PASSAGE.items():
            if base.endswith(suffix) and re.fullmatch(_ASK + noun + _NOW + _SHOULD + r'从' + _CHANNEL + motion, question):
                return True
        direction = _CHANNEL_DIRECTION.search(base)
        qualifier = direction[0] if direction else ''
        # A direction embedded in the exact recorded nickname can supply
        # the missing qualifier. A neutral nickname never implies a direction.
        if (qualifier in ('入场', '进场') and arrival or qualifier in ('离场', '出场') and departure):
            qualifier = '(?:' + qualifier + ')?'
        activity = {'离园': '(?:放学时)?', '出园': '(?:放学时)?', '入园': '(?:上学时)?'}.get(qualifier, '')
        return bool(re.fullmatch(_ASK + noun + _NOW + activity + _SHOULD +
                                 r'(?:走|用|选)哪一?[条个]' + qualifier + '通道', question))
    return False


def _line(question, base):
    if _journey(question, base):
        return True
    # Explicit travel orders must remain ordered. Pickup and sign text must
    # match the kind of route recorded for that exact pair of endpoints.
    pair = re.fullmatch(r'(.+?)(?:到|至|前往)(.+?)(?:的?(' + _SIGNS + r')推荐|(接驳车?))?', base)
    if pair:
        origin, destination, sign, shuttle = pair.groups()
        route = (r'(?:从|由|我?在)' + re.escape(origin) + r'(?:等|等候)?(?:去|到|至|前往)' +
                 re.escape(destination))
        if sign:
            route += r'，?' + re.escape(sign) + r'上?(?:标|写|推荐)的?是?'
        elif shuttle:
            route += r'的?接驳车，?' + _NOW + _SHOULD + r'(?:坐|乘|搭|乘坐|搭乘)'
        else:
            route += r'，?' + _NOW + _SHOULD + r'(?:走|用|选|坐)'
        return bool(re.fullmatch(_ASK + route + _LINE, question))
    event = re.escape(base)
    return bool(re.fullmatch(_ASK + r'(?:参加|参与|去参加)?' + event + r'，?' + _NOW + _SHOULD +
                             r'(?:走|用|选|按|采用|定了|安排的是)' + _LINE + r'(?:行驶)?', question))


def _channel(question, base):
    if device := _DEVICE.fullmatch(question):
        thing, direction, place, sign = device.groups()
        return base == place + sign + '上的' + thing + direction
    if cargo := _CARGO.fullmatch(question):
        place, recipient, goods, direction = cargo.groups()
        movement = '进场' if direction in ('进', '进场') else '离场'
        return base == place + recipient + goods + '配送车' + movement
    # The ticket holder can precede the venue in speech. Require both, and
    # preserve the entrance / exit distinction even when only one is stored.
    ticket = re.fullmatch(_ASK + r'(?:手里是|手里拿着|拿着|持有|持|使用)([\w-]+票)，?'
                          r'(进入|进|离开|出)([\w-]+?)' + _SHOULD + r'(?:走|用)' + _CHANNEL, question)
    if ticket:
        kind, travel, venue = ticket.groups()
        suffix = '入场' if travel.startswith('进') else '出场'
        return base == venue + kind + suffix
    marked = re.fullmatch(r'(.+?)的?(' + _SIGNS + r')上?的(.+)', base)
    if marked:
        place, sign, equipment = map(re.escape, marked.groups())
        return bool(re.fullmatch(_ASK + r'(?:看|按|根据)' + place + '的?' + sign + r'，(?:带|带着|携带|推着)' +
                                 equipment + r'的(?:观众|访客|游客|乘客|人员)' + _SHOULD + '(?:走|用)' + _CHANNEL,
                                 question))
    for key, ending in _DIRECTION.items():
        if base.endswith(key):
            match = re.fullmatch(_ASK + r'([\w-]+?)' + _NOW + _SHOULD + r'(?:从|走|用)' + _CHANNEL +
                                 '(?:' + ending + ')', question)
            return bool(match and base[:-len(key)] in (match[1], match[1].replace('的', '', 1)))
    return bool(re.fullmatch(_ASK + re.escape(base) + r'，?' + _NOW + _SHOULD + r'(?:走|用|选)' + _CHANNEL,
                             question))


def matches_route(question: str, name: str, *, canonical: str | None = None) -> bool:
    """Match one complete request after the caller removes output instructions."""
    subject = name if canonical is None else canonical
    if (not all(isinstance(v, str) and v.strip() and v.isprintable() and len(v) <= 256
                for v in (question, subject, name)) or not (record := _FIELD.fullmatch(subject))):
        return False
    question = question.strip().rstrip('？?。！!').replace(',', '，')
    base, field = record.groups()
    if re.search(r'以前|曾经|上次|历史|当时|昨天|前天|明天|下次|将来|不要|不能|不走|别走|禁止|不再|除了', question):
        return False
    if name != subject:
        return _quoted(question, name, base, field)
    if field in ('路线', '线路'):
        return _line(question, base)
    return field == '通道' and _channel(question, base)


_EXACT_DIRECTION = re.compile(r'(?:现在|目前|当前|今天|现行|最终|改为|改)?(?:该|应|要)?'
                        r'(?:走|用|选|选用|采用|改走|改用|是|填|写|经过|从)?'
                        r'(?:哪里|哪儿|何处|哪一?条(?:线|路|通道|路线|线路|路径)?)(?:走|了)?')
_ROUTE_CARD = r'(?:导览|指引|引导|指示|导航|路线|路标|标识|地图)(?:小?卡|牌|图|单|板)?'


def exact_route(question, name, canonical):
    if name != canonical and (name[-2:] != canonical[-2:] or re.search(
            '到|至|前往|入场|出场|离园|入园|入馆|出馆|入楼|出楼|运入|运出|送入|送出|搬入|搬出', name + canonical)):
        return False
    if ('通道' in question and not name.endswith('通道') or
            name.endswith('通道') and re.search('哪一?条(?:线|路)', question)):
        return False
    if not name.endswith(('路线', '线路', '动线', '通道', '路径', '引导')):
        return False
    noun = re.escape(name)
    prefix = r'(?:请问|请查|请确认)?(?:今天的?|目前的?|当前的?|现在的?|现行的?)?'
    card = r'(?:' + _ROUTE_CARD + r'(?:上|中)?的)?'
    match = re.fullmatch(prefix + card + noun + r'(.+)', question)
    if match and _EXACT_DIRECTION.fullmatch(match[1]):
        return True
    form = re.fullmatch(r'(?:做|制作|填写|更新)?' + prefix + noun + r'(?:牌|图|示意图)?[，,]'
                        r'(?:路线|线路|通道|路径)栏(?:应|要|该)?(?:填|写)(.+)', question)
    if form and _EXACT_DIRECTION.fullmatch(form[1]):
        return True
    return False
