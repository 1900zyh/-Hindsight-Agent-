"""Select active local preferences without retaining the request or its features."""

from __future__ import annotations

import re
import unicodedata

if __package__:
    from . import detect
else:
    import detect


_PARENTS = {
    '论文': '写作', '报告': '写作', '邮件': '写作',
    '代码审查': '编程', 'Python 测试': 'Python', 'Python': '编程', '前端开发': '编程',
}

# Extend the learning vocabulary for retrieval only. A router or the word
# firmware on its own does not imply that its firmware will be replaced.
_RELATED = {
    '刷机': (r'刷机|(?:刷(?:入|写)?|更换|更新|升级|重装|重写) ?(?:(?:路由器|手机|设备)的? ?)?'
           r'(?:(?:新(?:版)?|官方|第三方|原厂) ?)?固件'
           r'|固件(?:刷写|升级|更新|重装)|\b(?:flash(?:ing)?|updat(?:e|ing)|upgrad(?:e|ing)) '
           r'(?:(?:the|new) ){0,2}firmware\b'),
    '代码审查': (r'(?:检查|评审|审核|审阅|review)\s*(?:一下|这段|这份|一下这段)?\s*代码'
              r'|代码\s*(?:审阅|review)|\breview (?:this |the )?(?:code|pr|pull request)\b'),
    '编程': r'(?:编写|调试|修改|重构|修复|优化|写)(?:一下|一段|一个|这段)?(?:代码|程序|脚本|函数)|\bdebugging\b',
    '写作': r'写(?:一篇)?文章|润色(?:文稿|文章|文本)|撰写(?:文章|文稿)',
    '翻译': r'译成|译为|中译英|英译中|\btranslate\b',
    '数据库': r'\b(?:databases?|sqlite|postgresql|mysql|mariadb)\b',
    '单元测试': r'单测|\b(?:unit tests?|unit testing|pytest|unittest)\b',
    'Python 测试': r'\bpython\b[^,。.!;]{0,12}单测|单测.{0,4}\bpython\b',
}
_FIRMWARE_ALIASES = {'刷固件', '固件刷写', '固件升级', '刷写固件'}

# Topical terms never make a preference applicable. They only rank items
# which have already matched the request's scope.
_TOPICS = {
    'target_platform': r'电脑端|桌面端|移动端|手机端|双端|适配|\b(?:desktop|mobile|pc)\b',
    'github_delivery': r'推送|上传|提交|\b(?:github|git|push|commit)\b',
    'delivery_format': r'格式|排版|交付|表格|清单|分点|\b(?:markdown|pdf|docx?)\b',
    'parallelism': r'并行|串行|分工|代理|智能体|\b(?:agents?|parallel)\b',
    'exe_packaging': r'打包|可执行文件|\bexe\b',
    'response_length': r'简短|简洁|详细|详略|展开|长话短说',
    'response_language': r'中文|英文|汉语|英语|\b(?:chinese|english)\b',
    'ui_style': r'界面|网页|配色|布局|\b(?:ui|ux)\b',
    'writing_style': r'写作|润色|改写|措辞|文风',
    'mention_style': r'艾特|提到人|提及|\bmentions?\b',
    'terminal_shell': r'终端|命令行|\b(?:shell|terminal|command line)\b',
    'python_test': r'单测|测试|\b(?:pytest|unittest|tests?)\b',
    'frontend_framework': r'前端|\b(?:vue|react|front[ -]?end)\b',
}
_WORDS = re.compile(r'[a-z][a-z0-9_]+|[\u3400-\u9fff]{2,}')
_FILLER = set('请用 帮我 给我 请问 这个 一个 一下 使用 优先 默认 偏好 回答 问题 需要 '
              'the for this please with and from use'.split())


def _fold(value):
    return unicodedata.normalize('NFKC', value).casefold().strip()


def _terms(text):
    """Count a word or adjacent Chinese character pair at most once."""
    words = set()
    for token in _WORDS.findall(text):
        if token[0].isascii():
            words.add(token)
        else:
            words.update(token[i:i + 2] for i in range(len(token) - 1))
    return words - _FILLER


def _literal(alias, text):
    # User-defined aliases are always literal, including punctuation such as
    # in C++. Do not match Go in Google or Git in GitHub.
    if not alias or alias not in text:
        return False
    left = r'(?<!\w)' if alias[0].isascii() and alias[0].isalnum() else ''
    right = r'(?!\w)' if alias[-1].isascii() else ''
    return bool(re.search(left + re.escape(alias) + right, text, re.ASCII))


def _scope_ranks(text, scopes):
    # ASCII word boundaries let a term such as UI touch Chinese characters.
    # Search the whole request, independently of the shorter learning limit.
    direct = set()
    for rules in (detect._CONTEXT, _RELATED):
        for name, pattern in rules.items():
            # 表达 is also part of the programming term 表达式.
            target = text.replace('表达式', ' ') if name == '写作' else text
            if re.search(pattern, target, re.ASCII):
                direct.add(_fold(name))
    if '刷机' in direct:
        direct.update(_FIRMWARE_ALIASES)
    parents = {_fold(parent) for name, parent in _PARENTS.items() if _fold(name) in direct}
    if 'python' in parents:
        parents.add('编程')
    # A task may name a parent and a more specific child. The child's value
    # still wins a same-topic conflict, even for older entries.
    direct.difference_update(parents)
    known = {_fold(name) for name in detect.SCOPES}
    ranks = {}
    for scope in scopes:
        if scope == '通用':
            ranks[scope] = 0
            continue
        for part in _fold(scope).split('|'):
            alias = part.strip()
            if alias in direct or (alias not in known and _literal(alias, text)):
                ranks[scope] = 2
                break
            if alias in parents:
                ranks[scope] = 1
    return ranks


def prose(text):
    """Ignore fenced examples and an unfinished final fence, including control words."""
    chunks = []
    start = 0
    fence = None
    for mark in re.finditer(r'\x60{3,}|~{3,}', text):
        if fence is None:
            chunks.append(text[start:mark.start()])
            fence = mark.group()
        elif mark.group().startswith(fence):
            fence = None
            start = mark.end()
    if fence is None:
        chunks.append(text[start:])
    return '\n'.join(chunks)


def select(prompt: str, active) -> list[dict]:
    """Prefer direct scopes, parents, then general items. Preserve SQL order on ties."""
    if not isinstance(prompt, str) or not prompt.strip():
        return []
    rows = list(active)
    if not rows:
        return []
    # Do not take scenario cues from sample code, logs or literal strings in
    # fenced blocks. Plain instructions before and after a block still count.
    text = ' '.join(prose(_fold(prompt)).split())
    ranks = _scope_ranks(text, {item['scope'] for item in rows})
    topics = {topic for topic, pattern in _TOPICS.items() if re.search(pattern, text, re.ASCII)}
    terms = _terms(text)

    def rank(item):
        common = terms.intersection(_terms(_fold(item['text'])))
        relevance = len(common) + (item['topic'] in topics)
        return ranks[item['scope']], relevance

    selected = {}
    applicable = (item for item in rows if item['scope'] in ranks)
    for item in sorted(applicable, key=rank, reverse=True):
        selected.setdefault(item['topic'], {'场景': item['scope'], '偏好': item['text']})
        if len(selected) == 12:
            break
    return list(selected.values())
