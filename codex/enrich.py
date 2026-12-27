"""Pick supplementary project facts from already filtered, single-sentence prose."""
import re


# Give distinct kinds of evidence a chance before adding more of the same kind.
# This priority is for the extra detail budget only. It never vetoes a turn.
_GROUPS = tuple(re.compile(pattern, re.I) for pattern in (
    r'失败|错误|异常|冲突|中断|超时|尚未|未能|未通过|无法|仍需|待确认|待修|'
    r'\b(?:fail(?:ed|ure|ing)?|errors?|blocked|unresolved|pending|timeout|timed out|not yet)\b',
    r'决定|约定|最终|改为|改用|采用|选用|统一|默认|偏好|取消|保留|'
    r'\b(?:agreed|chose|chosen|decided|replaced|switched|default|prefer|settled)\b',
    r'原因|根因|由于|因为|导致|因此|源于|造成|引起|'
    r'\b(?:because|caus(?:e[ds]?|ing)|due to|therefore|resulted in)\b',
    r'限制|上限|最多|最少|至少|不超过|仅|只(?:能|在|支持)|须|禁止|不能|不得|依赖|前提|'
    r'\b(?:only|at most|at least|limits?|require[ds]?|must|cannot|depends on)\b',
    r'结果|通过|完成|成功|解决|修复|恢复|生效|降低|提升|耗时|从.+降至|'
    r'\b(?:passed|succeeded|completed|fixed|resolved|restored|reduced|results?)\b',
    r'首先|先|再|随后|接着|最后|步骤|方法|使用|对比|核对|检查|复现|复测|验证|测试|调整|备份|合并|'
    r'更新|迁移|配置|部署|新增|删除|执行|重试|修订|替换|设置|下一步|补充|确认|核实|要求|替代|延后|发现|复查|还需|请(?:你|帮我)?|'
    r'\b(?:first|then|next|finally|using|used|compared|tested|checked|verified|reproduced|'
    r'updated|deployed|added|removed|reran|ran|retried|backed up|changed|implemented)\b',
))

_QUESTION = re.compile(
    r'[?？]|是否|能否|可否|是不是|有没有|能不能|可不可以|为什么|如何|怎么|哪(?:里|个|些)|'
    r'什么时候|多少|[吗么呢][。！! ]*$|'
    r'^(?:what|when|why|how|which|where|who|did|does|can|could|would|should|will|is|are|was|were|has|have|do)\b', re.I)

# Reject residual structured or quoted material even if it contains a useful verb.
# The caller remains responsible for filtering whole code blocks, excerpts and
# multi-line values before splitting. Never pass raw events to this function.
_EXCLUDED = re.compile(
    r'[\r\n<>|{}\[\]\x60\\@=$“”「」‘’"#]|://|[a-z]:/|www\.|(?:^|\s)/|(?<!\w)\w+\s*\([^)]*\)|'
    r'\b(?:password|passphrase|credentials?|secret|api[ _-]?key|token|bearer|authorization|'
    r'cookie|otp|private key|traceback|stdout|stderr|tool output|transcript)\b|'
    r'密码|口令|令牌|验证码|私钥|密钥|凭据|手机号|身份证|银行卡|住址|原文|摘录|工具输出|日志如下|'
    r'\d{10,}|[a-z0-9_+/-]{32,}|(?:sk-|gh[pousr]_|github_pat_|AKIA|xox[baprs]-)[\w-]{5,}|'
    r'^(?:用户|助手|user|assistant|system|tool|info|error|debug|warn|warning)\s*[:：]|'
    r'^(?:def|import|return|class|function|var|let|const|select|git|python|npm|pip)\s', re.I)


def _key(text: str) -> str:
    return ' '.join(text.casefold().split()).rstrip('。！!. ')


def _covered(key: str, existing: str) -> bool:
    # A positive result must not match the suffix of an older negative one.
    start = existing.find(key)
    while start != -1:
        end = start + len(key)
        if (not start or existing[start - 1] in '。：:！!?.？ ') and (
                end == len(existing) or existing[end] in '。！!. '):
            return True
        start = existing.find(key, start + 1)
    return False


def select_points(lines: list[str], represented: str, size: int = 1500) -> list[str]:
    """Return additional, complete statements in source order, bounded in characters."""
    if size < 4 or not lines:
        return []
    existing = _key(represented)
    seen = set()
    groups = [[] for _ in _GROUPS]
    for index, raw in enumerate(lines):
        if not 4 <= len(raw) <= min(size, 260) or _EXCLUDED.search(raw) or _QUESTION.search(raw):
            continue
        key = _key(raw)
        if not key or key in seen or _covered(key, existing):
            continue
        seen.add(key)
        for pattern, group in zip(_GROUPS, groups):
            if pattern.search(raw):
                group.append((index, raw.strip()))
                break

    # Start with the latest outcome in each group, then cover the beginning
    # and interior. Sort the final selection so a later reversal stays last.
    picked = []
    for position in (1, 0, 0.5, 0.25, 0.75, 0.125, 0.875, 0.375, 0.625):
        for group in groups:
            if not group:
                continue
            item = group[round(position * (len(group) - 1))]
            cost = len(item[1]) + bool(picked)
            if item not in picked and cost <= size and len(picked) < 12:
                picked.append(item)
                size -= cost
    return [text for _, text in sorted(picked)]


def extra_points(lines: list[str], represented: str, size: int = 1500) -> str:
    return ' '.join(select_points(lines, represented, size))
