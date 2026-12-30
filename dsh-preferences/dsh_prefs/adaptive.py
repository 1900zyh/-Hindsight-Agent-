"""Learn short, previously unseen work preferences with the local sentence encoder.

Only a normalized relation crosses a turn. There are no examples harvested from
sessions, no raw utterance column, and no remote inference in this module.
"""

import hashlib
import re

if __package__:
    from . import detect, semantic
else:
    import detect, semantic


# These are broad intent examples rather than labels for individual preferences.
# New objects (e.g. a particular kind of diagram) need no new template.
_WORK = (
    '界面设计偏好的外观风格和布局', '页面配色背景主题和字体样式', '写作排版格式和用词偏好',
    '回答的方式语气和交流次序', '安排工作和分步处理任务的习惯', '软件开发过程和编码规范',
    '项目完成后交付资料和文件', '文档中附带说明和图示', '回答中展示理由步骤和判断依据',
    '代码的质量检查和测试方法', '项目规划和工作流程中的要求', '输出的文档和图表结构',
    '交付时附带可供复查的资料', '使用说明和操作指南', '设计时对控件和交互的偏好',
)
_OTHER = (
    '个人兴趣爱好和日常生活', '娱乐运动和饮食习惯', '学习研究感兴趣的知识', '制作一个新的应用',
    '想弄明白一个问题', '个人身份信息', '某次任务的具体需求',
)
_DURATION = re.compile(r'以后|今后|往后|从现在起|一直|默认|一律|每次|始终|记住|(?:所有|每个|各个|全部|跨)项目')
_SELF = re.compile(r'我(?:个人|自己)?(?:更|最|比较)?(?:喜欢|希望|偏好|习惯|偏爱|倾向于?|想要|不喜欢|不希望|不想|讨厌)')
_LEAD = re.compile(rf'^(?:{_SELF.pattern}|{_DURATION.pattern}|(?:请|麻烦)你?|我要求|我的偏好|都要|统一|都|需要|要|给我|为我|更正|,)+')
# Normalize the timing separately from the object. A template correction should
# never silently remove a constraint on a different aspect of the same task.
_CONTEXT = {
    '交付': r'(?:做完|完工|完成|结束)(?:以后|之后|后)|交付(?:时|后)?|每(?:次交付|个版本)',
    '回答': r'回答|答复|回复|解答|解释', '界面设计': r'界面设计|页面设计|设计界面|网页|界面|页面',
    '编程': r'写代码|编程', '代码审查': r'代码审查|审查代码', '文档': r'写文档|文档|说明书|说明',
    '写作': r'写作|写文章', '论文': r'写论文|论文', '报告': r'写报告|报告', '邮件': r'写邮件|邮件',
    '开发': r'做项目|开发软件|开发', '图表': r'制作图表|图表',
}
_VERBS = {
    '附上': r'附上|附带|带上|配上|附加|加上|包含|提供|补充|给出|有|配|带|附',
    '使用': r'改成|改用|换成|选用|采用|使用|用',
    '展示': r'显示|展示|呈现|标出|标注|列出',
    '先看': r'先看|先列出|先给出|先给我|先听',
    '先做': r'先做|先进行',
    '优先': r'优先考虑|优先',
}
_NEGATIVE = re.compile(r'不喜欢|不希望|不想|讨厌|不要|避免|不再|别再|不用|不需要|禁用|去掉|拒绝|无须')
_OBJECT = re.compile(r'[\u3400-\u9fff]{2,18}')
# A syntactic object is not a second instruction, an identifying value, or an
# excuse to infer an action policy. Subject words alone are not privacy flags.
_NOT_OBJECT = re.compile(
    r'我|你|自己|用户(?!手册|指南|界面|体验)|对方|名叫|住在|号码是|联系我|名为|密码是|'
    r'临时|暂时|先别|这|那个|项目|软件名|客户|如果|只有|否则|例外|除外|也许|可能|建议|感觉|'
    r'禁用|去掉|取消|撤回|作废|拒绝|无须|或许|大概|好像|考虑|还没|试试|算了|不妨|似乎|想想|'
    r'不要|避免|(?:不|勿|别|禁止|未经|没有|允许|许可|应当|必须|始终|请|记得|要求|告诉|命令|指令)|'
    r'或者|然后|并且|以及|顺便|接着|同时|而且|还要|还得|也要|资料是|如下|设为|设置成|'
    r'付款|打款|付钱|花费|交易|转帐|下单|充值|转账|签署|发信|发邮件|联网|同步|推送|清理|改写|移除|'
    r'运行(?!截图|说明|手册)|执行|下载|卸载|打包|开放|公开|外发|上传|授权|登录|登入|关闭|关闭防护|自动|跳过|绕开|'
    r'手机端|移动端|电脑端|桌面端|智能体|子代理|并行|串行|写论文|写报告|写邮件|'
    r'^(?:弄|做|开发|研究|学习|阅读|看懂|读懂)|[了吧嘛呗呀]$'
)
# The property, rather than its chosen value, identifies a single-choice setting.
_PROPERTY = re.compile(r'(模式|主题|配色|背景|布局|字号|字体|间距|对齐方式|缩进|色调|语气|文风|行距|配色方案)$')


def _label(context, verb, obj, negative):
    if ((context and context not in _CONTEXT) or verb not in _VERBS or not _OBJECT.fullmatch(obj)
            or _NOT_OBJECT.search(obj) or not detect.safe_prompt('我喜欢' + obj)):
        return None
    prop = _PROPERTY.search(obj) if verb == '使用' else None
    field = prop[1] if prop else obj
    identity = '|'.join((context, verb, field))
    topic = 'learned-' + hashlib.sha256(identity.encode()).hexdigest()[:24]
    stance = '|'.join((context, verb, obj, '-' if negative else '+'))
    when = {'文档': '编写文档时', '论文': '写论文时', '报告': '写报告时', '邮件': '写邮件时',
            '图表': '制作图表时'}.get(context, context + '时' if context else '')
    return topic, stance, when + ('避免' if negative else '偏好') + verb + obj + '。'


def render(topic, stance):
    """Revalidate a stored relation instead of trusting supplied display text."""
    if not isinstance(stance, str) or not isinstance(topic, str) or not topic.startswith('learned-'):
        return None
    fields = stance.split('|')
    if len(fields) != 4 or fields[3] not in ('+', '-'):
        return None
    row = _label(*fields[:3], fields[3] == '-')
    if row and row[:2] == (topic, stance):
        return row[2]
    return None


def _take(text, table):
    for key, pattern in table.items():
        match = re.match(pattern, text)
        if match:
            return key, text[match.end():]
    return '', text


def _parts(prompt):
    if not detect.safe_prompt(prompt) or len(prompt) > 90:
        return None
    text = detect._normalize(prompt).replace(' ', '').rstrip('。!.')
    if (not (_SELF.search(text) or _DURATION.search(text)) or
            re.search('或许|也许|大概|不妨|可能|酌情|似乎|考虑一下|取消|撤回|作废|改主意', text)):
        return None
    negative = _NEGATIVE.search(text)
    body = _LEAD.sub('', text)
    context, body = _take(body, _CONTEXT)
    if context:
        body = _LEAD.sub('', re.sub(r'^(?:的时候|的时候都|时|里面|里|中|上|完成后|做完后)', '', body))
    if negative:
        body = re.sub('^(?:' + _NEGATIVE.pattern + ')', '', body)
    if context == '交付' and re.match('一[份套张幅段页]', body):
        body = '附上' + body
    verb, obj = _take(body, _VERBS)
    if not verb:
        if not _PROPERTY.search(obj) or len(obj) > 8 or re.search('能|要|改|换|带|用|支持|不能|可以|只|说|是|允许', obj):
            return None
        verb = '使用'
    obj = re.sub('^(?:一个|一张|一页|一份|一段|一幅|一套)', '', obj)
    if not context and re.search('主题|配色|色调|深色模式|浅色模式|暗色模式', obj):
        context = '界面设计'
    if not context and verb == '附上' and re.search('项目|交付', text):
        context = '交付'
    relation = _label(context, verb, obj, bool(negative))
    if not relation:
        return None
    scope = context if context in detect.SCOPES else '通用'
    return relation, scope, bool(_DURATION.search(text))


def infer(prompt):
    """Novel, work-related objects only. No semantic model means abstain."""
    parts = _parts(prompt)
    if not parts:
        return []
    (topic, stance, text), scope, durable = parts
    context, verb, obj, _ = stance.split('|')
    score_text = context + verb + obj
    try:
        values = semantic.similarity_many(score_text, list(_WORK + _OTHER))
    except RuntimeError:
        return []
    best = max(values[:len(_WORK)])
    margin = best - max(values[len(_WORK):])
    if best < 0.44 or margin < 0.015:
        return []
    # Only a direct standing instruction about work, supported by both the
    # predicate and the encoder, can activate a previously unseen preference.
    strong = durable and best >= 0.54 and margin >= 0.05 and bool(context or _PROPERTY.search(obj))
    return [dict(topic=topic, stance=stance, text=text, scope=scope, explicit=strong,
                 score=91 if strong else (84 if durable else 74),
                 reason='新偏好符合长期要求和工作场景' if strong else '新的工作偏好，等待跨项目证据')]
