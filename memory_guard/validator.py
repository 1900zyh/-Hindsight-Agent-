"""Check a rendered draft for conflicting status claims without querying memory.

The hook has no source list. Readers still need to verify the saved revision
and its evidence even when the candidate is internally consistent.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from dataclasses import dataclass, replace


# Match negative expressions as a unit so "not deployed" is not also positive.
# Bare Chinese verbs in plans or instructions are not positive claims.
_NEG = r"(?:尚未|还未|并未|未曾|未|没有|暂无|尚无|并无|无|不曾|不存在|未找到|未发现|未见)"
_POS = r"(?:已经|已|完成了?|正式|成功|确认|确已)"
_EN_NEG = r"\b(?:never|not|hasn't|haven't|isn't|wasn't|weren't|has not)(?: (?:yet|been|formally|successfully))* "
_DATE = re.compile(r"(?:(\d{4})\s*[年./-]\s*)?(\d{1,2})\s*[月./-]\s*(\d{1,2})(?:\s*日)?"
                   r"(?:\s+(\d{1,2}):(\d{2}))?")
_RECORD = (
    r"(?:有|了|一[个条项份]|任何|找到|明确的?|对应的?|独立的?|正式的?|相关的?|完成|被|已){0,8}"
    r"(?:立项|专项(?:记录|登记|条目)|项目登记|独立的?专项|对应的?记录)"
)
_QUOTED = re.compile(r'''「[^」]*」|『[^』]*』|“[^”]*”|‘[^’]*’|《[^》]*》|"[^"]*"|(?<![a-z])'[^']*'(?![a-z])''')
_TITLE = re.compile(
    r"(?:名为|名称为|称为|标题为|题为|叫作?|针对|以)?\s*⟪(\d+)⟫\s*"
    r"(?:为(?:标题|名称|名|主题))?的?"
)
_CITATION = re.compile(r"^(?:引用|原文|引文|摘录|转述|旧稿|旧版|quote|citation)\s*:")


def _status(negative: str, positive: str, english: str) -> re.Pattern[str]:
    return re.compile(rf"(?P<no>{negative}|{_EN_NEG}(?:{english})\b)|{positive}|\b(?:{english})\b")


_RULES = {
    "立项": _status(
        _NEG + _RECORD + r"|\bno (?:corresponding |separate |dedicated |independent |formal )*"
        r"(?:project (?:record|registration|approval)|record of (?:a )?project)\b",
        rf"(?:{_POS}|{_DATE.pattern})\s*(?:正式|完成|成功|被)?立项|立项(?:完成|成功|(?:日期|时间|于)\s*[:为]?\s*\d)"
        r"|(?:已有|存在|已登记|已建立)" + _RECORD,
        r"registered|initiated|established|approved for development",
    ),
    "部署": _status(
        _NEG + r"(?:完成|成功|正式|被)?(?:部署|上线|发布到生产)|部署(?:失败|未完成)|\bnot (?:live|in production)\b",
        _POS + r"(?:成功|正式|完成|被)?(?:部署|上线|发布到生产)|部署(?:完成|成功|完毕)|\b(?:is|now|currently) (?:live|in production)\b",
        r"deployed|rolled out|gone live",
    ),
    "撤回": _status(
        _NEG + r"(?:被|正式)?(?:撤回|撤销|撤消)|撤回失败",
        _POS + r"(?:被|正式)?(?:撤回|撤销|撤消)|撤回(?:完成|成功)",
        r"withdrawn|revoked|retracted|rescinded",
    ),
    "验收": _status(
        _NEG + r"(?:通过|完成)?验收|验收(?:未通过|失败|不合格)",
        _POS + r"(?:通过|完成)?验收|验收(?:通过|完成|合格)|通过了?验收",
        r"accepted|passed acceptance(?: tests?)?",
    ),
}

# Explicitly different qualifiers describe different claims. An unqualified
# page-level claim can still conflict with a specific assertion in its body.
_VERSION = re.compile(r"(?:版本\s*[:=]?|\bversion|(?<![a-z])v)\s*(\d+(?:\.\d+)*)|(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])")
_BUILD = re.compile(r"(?<![a-z0-9_-])([a-z]+-?\d+(?:[._-]\d+)*)(?![a-z0-9_-])")
_ATTEMPT = re.compile(r"第\s*(\d+)\s*(?:轮|次)|(?:轮次|尝试|attempt)\s*[:=#]?\s*(\d+)")
_BRANCH = re.compile(r"(?:分支|\bbranch)\s*[:=#]?\s*([a-z0-9_./-]+)|([a-z0-9_./-]+)\s*分支")
_OBJECT = re.compile(r"(?:对象|专项|项目|系统|产品|\b(?:project|object|system|product)\b)\s*[:=#]?\s*"
                     r"([a-z0-9_-]+|[甲乙丙丁])|([甲乙丙丁]|\b[a-z0-9_-]+)\s*(?:项目|专项|系统|产品)")
_COMPONENT = re.compile(r"(?:组件|模块|\bcomponent|\bmodule)\s*[:=]?\s*([a-z0-9_-]+|[甲乙丙丁])|([甲乙丙丁]|\b[a-z0-9_-]+)\s*(?:组件|模块)")
_ENVIRONMENTS = (
    r"预发布|预生产|\bstaging\b", r"生产|正式环境|\bprod(?:uction)?\b",
    r"测试环境|测试服|\b(?:test|qa|testing)\b", r"开发环境|本地环境|\b(?:dev|development|local)\b",
)
_COMPONENTS = (
    r"前端|\bfront[- ]?end\b", r"后端|服务端|\b(?:back[- ]?end|server)\b", r"桌面|\bdesktop\b",
    r"网页|网站|\bweb\b", r"移动端|手机端|\bmobile\b", r"\bapi\b", r"\bcli\b",
)
_PAST = (
    r"昨日|昨天|\byesterday\b", r"上周|\blast week\b", r"上月|\blast month\b", r"去年|\blast year\b",
    r"此前|之前|原先|早期|曾经|过去|历史|部署前|\b(?:before|previously|formerly|historical)\b",
)
_NOW = re.compile(r"现在|当前|目前|今天|今日|后来|现已|随后|如今|\b(?:now|today|currently|later|since then)\b")
_UNCERTAIN = re.compile(r"计划|假设|如果|是否|拟于|预计|例如|示例|\b(?:if|planned|example|whether|might|would|will be)\b")


def _label(pattern: re.Pattern[str], text: str) -> str:
    match = pattern.search(text)
    value = next(filter(None, match.groups())) if match else ""
    if value in {"is", "was", "has", "had", "not", "record", "registration", "approval", "registered", "initiated",
                 "approved", "deployed", "currently", "now", "today", "yesterday"}:
        return ""
    return value


def _alias(patterns: tuple[str, ...], text: str) -> str:
    return next((pattern for pattern in patterns if re.search(pattern, text)), "")


@dataclass(frozen=True)
class _Scope:
    subject: str = ""
    component: str = ""
    version: str = ""
    environment: str = ""
    period: str = ""
    attempt: str = ""
    branch: str = ""

    def overlaps(self, other: _Scope) -> bool:
        return all(not a or not b or a == b for a, b in zip(vars(self).values(), vars(other).values()))


def _scope(text: str, base: _Scope, names: dict[str, str]) -> _Scope:
    # Remove versions before looking for calendar dates.
    without_version = _VERSION.sub("", text)
    dated = _DATE.search(without_version)
    past = _alias(_PAST, text)
    if past:
        period = "past:" + past
    elif dated:
        period = "-".join(part.zfill(2) if part else "" for part in dated.groups())
    elif _NOW.search(text):
        period = "current"
    else:
        period = base.period
    title = _TITLE.search(text)
    subject = names.get(title[1], "") if title else ""
    return _Scope(
        subject or _label(_OBJECT, _DATE.sub("", without_version)) or base.subject,
        _label(_COMPONENT, text) or _alias(_COMPONENTS, text) or base.component,
        _label(_VERSION, text) or _label(_BUILD, text) or base.version,
        _alias(_ENVIRONMENTS, text) or base.environment,
        period,
        _label(_ATTEMPT, text) or base.attempt,
        _label(_BRANCH, text) or base.branch,
    )


def _conflicts(negative: set[_Scope], positive: set[_Scope], *, registration=False) -> bool:
    # Compare an undated headline with the most recent dated statement on
    # its topic. Older, dated states remain valid historical information.
    if not negative or not positive:
        return False
    latest = {}
    current = set()
    for scope in negative | positive:
        key = replace(scope, period="")
        if scope.period == "current":
            current.add(key)
        elif scope.period and not scope.period.startswith("past:"):
            latest[key] = max(latest.get(key, ""), scope.period)

    def resolved(group, *, registered=False):
        for scope in group:
            if not scope.period:
                yield replace(scope, period="current")
                continue
            yield scope
            # Explicit current status supersedes standalone calendar entries
            # for this topic. A dated registration still proves a record exists.
            key = replace(scope, period="")
            if scope.period == latest.get(key) and (registered or not any(key.overlaps(s) for s in current)):
                yield replace(scope, period="current")

    positives = set(resolved(positive, registered=registration))
    return any(a.overlaps(b) for a in resolved(negative) for b in positives)


def _receipt(fact):
    """Interpret only the bound, effective ledger projection, never a parsed model row."""
    claim = fact['claim']
    value = unicodedata.normalize('NFKC', fact['value']).casefold().strip().rstrip('。')
    if not value or _UNCERTAIN.search(value) or re.search(r'待核验|尚未核实|未知|不确定|pending|unknown', value):
        return None
    build = claim['build'].casefold()
    if (claim['attribute'], fact['kind']) == ('initiative', 'registration'):
        # A registration can contain only its scope, e.g. a list of work items.
        category = '立项'
        if _RULES[category].search(value) and not _RULES[category].fullmatch(value):
            # Leave dated or multi-clause statements to the prose checker.
            return None
        if stated := _RULES[category].fullmatch(value):
            positive = stated['no'] is None
        else:
            positive = value not in ('未登记', '未注册', '未批准', '否', '失败', '已撤回', '已取消')
    elif (claim['attribute'], fact['kind']) == ('deployment', 'runtime'):
        category = '部署'
        if stated := _RULES[category].fullmatch(value):
            positive = stated['no'] is None
        elif re.fullmatch(r'[a-z]*-?\d+(?:[._-]\d+)*', value):
            build = build or value
            positive = True
        else:
            return None
    elif (claim['attribute'], fact['kind']) == ('acceptance', 'test'):
        category = '验收'
        if value in ('通过', '合格', '成功', 'pass', 'passed'):
            positive = True
        elif value in ('未通过', '不合格', '失败', 'fail', 'failed'):
            positive = False
        elif stated := _RULES[category].fullmatch(value):
            positive = stated['no'] is None
        else:
            return None
    else:
        return None
    subject = unicodedata.normalize('NFKC', claim['subject']).casefold().strip()
    scope = _Scope(_label(_OBJECT, subject) or subject, _label(_COMPONENT, subject) or _alias(_COMPONENTS, subject),
                   _label(_VERSION, build) or build, _alias(_ENVIRONMENTS, claim['environment'].casefold()),
                   'current', claim['attempt'].casefold(), claim['branch'].casefold())
    return category, int(positive), scope


def check_candidate(name: str, content: str, *, facts=()) -> list[str]:
    """Return actionable reasons without copying candidate text into feedback."""
    claims = {key: (set(), set()) for key in _RULES}
    bound = {}
    for fact in facts:
        if fact['status'] == 'verified' and (receipt := _receipt(fact)):
            from .pages import Pages
            category, yes, scope = receipt
            claims[category][yes].add(scope)
            bound[Pages.statement(fact)] = scope
    section = _Scope()
    fenced = False
    for line in (name + "\n" + content).splitlines():
        text = unicodedata.normalize("NFKC", line).casefold().strip()
        if text.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or text.startswith(">") or _CITATION.match(text):
            continue
        text = re.sub(r"[*`]", "", text)
        names = {}

        def mask_quote(match):
            # Keep a quoted name for scope matching. Never scan words in the
            # name, or a quoted sentence, as claims made by this document.
            title = match[0][1:-1].strip()
            key = str(len(names))
            names[key] = _label(_OBJECT, title) or title
            return f"⟪{key}⟫"

        text = _QUOTED.sub(mask_quote, text).replace("’", "'")
        if text.startswith("#"):
            section = _scope(text, _Scope(), names)
        for clause in re.split(r"[,;。!]|(?<!\d)\.(?!\d)|\.(?=\s)|但(?:是)?|而|\b(?:but|whereas|while|and)\b", text):
            if "?" in clause or _UNCERTAIN.search(clause):
                continue
            scope = _scope(clause, bound.get(line, section), names)
            clause = _TITLE.sub("", clause)
            if re.search(r"\b(?:project|initiative)\b", clause):
                clause = re.sub(r"\bapproved\b", "initiated", clause)
            for category, pattern in _RULES.items():
                for match in pattern.finditer(clause):
                    yes = int(match.group("no") is None)
                    claims[category][yes].add(scope)
                    # An explicitly current, dated sentence can conflict with
                    # either another assertion for that date or a current one.
                    if scope.period and not scope.period.startswith("past:") and _NOW.search(clause):
                        claims[category][yes].add(replace(scope, period="current"))
    return [
        f"{category}状态冲突。请核对标题、首段和结论，明确对象、组件、环境、版本与有效时间。"
        for category, pair in claims.items() if _conflicts(*pair, registration=category == "立项")
    ]


# Read-side tools may run under a plain Python interpreter without the API wheel.
try:
    from hindsight_api.extensions.operation_validator import (
        MentalModelCandidateContext, OperationValidatorExtension, ValidationResult,
    )
except ModuleNotFoundError as exc:
    if exc.name != "hindsight_api":
        raise
else:
    class CandidateValidator(OperationValidatorExtension):
        """Hindsight 1.4.1 extension. The engine numbers the initial draft zero."""

        def bind_page(self, bank_id, page_id, pages):
            """Bind one reviewed local projection before starting the server.

            The unscoped extension still checks prose. Never infer the client
            or project of a guarded page from a model response or a prompt.
            """
            from .ledger import identifier
            key = (identifier(bank_id), identifier(page_id))
            bindings = getattr(self, '_guard_bindings', {})
            if key in bindings:
                raise ValueError('page already bound')
            self._guard_bindings = {**bindings, key: pages}

        async def validate_retain(self, ctx) -> ValidationResult:
            return ValidationResult.accept()

        async def validate_recall(self, ctx) -> ValidationResult:
            return ValidationResult.accept()

        async def validate_reflect(self, ctx) -> ValidationResult:
            return ValidationResult.accept()

        async def validate_mental_model_candidate(self, ctx: MentalModelCandidateContext) -> ValidationResult:
            pages = getattr(self, '_guard_bindings', {}).get((ctx.bank_id, ctx.mental_model_id))
            facts = ()
            if pages is not None:
                try:
                    draft, facts = await asyncio.to_thread(pages.draft_with_facts, ctx.mental_model_id, ctx.name)
                except Exception:
                    draft = None
                if not draft:
                    return ValidationResult.reject('当前依据无法核验，请在来源恢复后显式刷新。', retry=False)
                # An internally contradictory draft can be rewritten once.
                # Disagreement only with newer evidence requires a fresh read.
                if draft.content != ctx.candidate_content.strip():
                    conflicts = check_candidate(ctx.name, ctx.candidate_content)
                    if conflicts:
                        return ValidationResult.reject(" ".join(conflicts), retry=ctx.attempt == 0)
                    return ValidationResult.reject('候选稿与当前修订不一致，请重新读取依据。', retry=False)
            reasons = check_candidate(ctx.name, ctx.candidate_content, facts=facts)
            if reasons:
                return ValidationResult.reject(" ".join(reasons), retry=ctx.attempt == 0)
            return ValidationResult.accept()
