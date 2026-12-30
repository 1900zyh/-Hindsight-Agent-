"""Local preference rules for a single user-authored prompt. No I/O or model calls."""

from __future__ import annotations

import re
import unicodedata


# Both rules and semantic classifiers must select a template, never copy free text.
TEMPLATES = {
    ("response_length", "brief"): "回答尽量简洁，直接给出要点。",
    ("response_length", "detailed"): "回答时详细解释。",
    ("response_language", "zh"): "默认用中文回答。",
    ("response_language", "en"): "默认用英文回答。",
    ("ui_style", "minimal"): "界面设计偏好简洁清爽，避免花哨。",
    ("ui_style", "rich"): "界面设计偏好丰富醒目的视觉效果。",
    ("parallelism", "max"): "做项目时优先使用当前可用的最大并行智能体数量。",
    ("parallelism", "parallel"): "可独立处理的任务优先并行完成。",
    ("parallelism", "serial"): "偏好按顺序串行处理任务。",
    ("writing_style", "natural"): "写作时偏好自然流畅的表达。",
    ("writing_style", "formal"): "写作时偏好正式严谨的表达。",
    ("delivery_format", "markdown"): "优先用 Markdown 格式交付。",
    ("delivery_format", "pdf"): "优先用 PDF 格式交付。",
    ("delivery_format", "docx"): "优先用 Word 文档交付。",
    ("delivery_format", "table"): "优先用表格呈现结果。",
    ("delivery_format", "list"): "优先分条列出结果。",
    ("delivery_format", "plain"): "优先用纯文本交付。",
    ("exe_packaging", "forbid"): "禁止打包 EXE 可执行文件。",
    ("python_test", "pytest"): "Python 测试优先用 pytest。",
    ("python_test", "unittest"): "Python 测试优先用 unittest。",
    ("terminal_shell", "powershell"): "终端命令优先用 PowerShell。",
    ("terminal_shell", "bash"): "终端命令优先用 Bash。",
    ("frontend_framework", "vue"): "前端开发优先用 Vue。",
    ("frontend_framework", "react"): "前端开发优先用 React。",
    ("mention_style", "at"): "回复里提到人时，在称呼前写艾特符号。",
}

_CONTEXT = {
    "论文": r"论文|学术写作|\b(?:thes[ie]s|dissertations?|papers?|academic writing)\b",
    "技术问题": r"(?<!非)技术(?:性)?(?:问题|问答|类|方面)|(?<!non-)\btechnical (?:questions?|topics?|answers?)\b",
    "普通问题": r"(?:普通|一般|非技术|日常)(?:性)?(?:问题|问答|类)|\b(?:ordinary|general|everyday|non-technical) questions?\b",
    "代码审查": r"代码(?:审查|评审|审核)|审查代码|\bcode reviews?\b",
    "Python 测试": r"\b(?:pytest|unittest)\b|\bpython\b[^,。.!;\n]{0,12}(?:测试|\btests?\b)|测试\s*python\b",
    "Python": r"\bpython(?:3)?\b|\b(?:pytest|unittest)\b",
    "终端": r"终端|命令行|\b(?:powershell|pwsh|bash|shell|terminal|command line)\b",
    "前端开发": r"前端|\b(?:front[ -]?end|vue|react(?!\s+to\b))\b",
    "编程": r"编程|写代码|\b(?:coding|programming)\b",
    "报告": r"报告|\breports?\b",
    "邮件": r"邮件|\be-?mails?\b",
    "翻译": r"翻译|\btranslat(?:ing|ions?)\b",
    "界面设计": r"界面|页面|网页|视觉设计|\b(?:ui|ux|interfaces?|web design|visual design)\b",
    "写作": r"写作|文风|文案|行文|措辞|表达|写文章|\b(?:writing|prose|wording|tone)\b",
}
SCOPES = ("通用", *_CONTEXT)

_LONG_TERM = re.compile(
    r"以后|今后|往后|后续|从现在起|默认|每次|一律|一直|一向|总是|长期|始终|记住|都要|平时|所有项目|跨项目|每个项目|任何项目|不论哪个项目|"
    r"\b(?:always|never|by default|from now on|going forward|every time|remember|across (?:all )?projects|(?:all|every) projects?)\b"
)
_CORRECTION = re.compile(r"改主意|纠正|更正|别再|不再|\b(?:changed my mind|no longer)\b")
_CHANGE = re.compile(_CORRECTION.pattern + r"|改[成为用回]|换[成为用回]|\b(?:instead|switch to)\b")
_PERSONAL = re.compile(
    r"我(?:自己|本人|个人)?[^,。.!;\n]{0,15}?(?:,\s*(?:更|比较|不)?)?(?:喜欢|希望|习惯|偏好|偏爱|倾向|讨厌|不爱|不想|更想|反感)|"
    r"\b(?:i (?:really |usually |generally |personally |would |do not )?(?:like|love|prefer|dislike|hate|want)|my preference)\b"
)
_DIRECT = re.compile(
    r"直接(?:说|给|告诉|回答)|(?:只|就)(?:给|说|要)(?:我)?(?:结果|答案|结论|重点)|说重点|"
    r"^(?:请|麻烦)?(?:回答|回复|答复|解释|说话|用(?:中文|英文|英语|汉语)|简短回答|别啰嗦|不要啰嗦)|"
    r"^(?:please )?(?:answer|respond|reply|keep (?:it|your answers)|just (?:give|tell|show) me|be (?:brief|concise))\b"
)

# Reject the whole input before either classifier sees it. A second sentence can
# change who is speaking or add an exception, a temporary scope or private data.
_UNSAFE = tuple(re.compile(p) for p in (
    # Questions, quotations, pasted material, code, links, identifiers.
    r"[?\"'‘’“”「」『』《》<>\x60{}\[\]()@#$%&*=+|\\/^~:]|\d{3}|[a-z0-9]\.[a-z0-9]|\b(?:import|class|def|function|const|select|return)\b",
    r"(?:吗|么|呢)(?:[。!.,;\s]|$)|为什么|怎么|如何|什么|是否|能否|可否|是不是|能不能|可不可以|会不会|对不对|哪[个些种]|还是|怎样|何时|多少|谁|哪里|"
    r"(?:^|[.!;,\n]\s*)(?:what|why|where|when (?:do|can|would|will)|how|which|who|do i|is it|(?:can|could|would|will|do|did|should|are) (?:you|we|i))\b",
    r"历史|之前|上次|曾经|聊天|会话|截图|交接|转述|摘录|引用|对话|用户|别人|朋友|客户|同事|老师|老板|(?<!其)他|她|对方|有人|大家|我[们说]|据说|来源|示例|例子|例如|比如|假设|假如|如果|除非|除了|仅当|原文|下[面列]|以下|翻译这|复述|转发|说过|写道|说以后|"
    r"\b(?:history|previous|last time|earlier|transcript|conversation|quoted?|said|says|user|client|friend|they|she|he|we|example|suppose|if|unless|except|following|screenshot)\b",
    # Local or temporary requests and delegated work.
    r"这一?次|这[个一]?(?:回|轮|份|篇|条|个|张|段|里|边|项|页|封|天|道|场)|本[次轮条篇文页题场]|当前(?:项目|任务|会话)|先别|暂时|临时|仅限|今天|明天|昨天|现在先|稍后|刚才|刚刚|此[次处场]|帮我|替我|写一|生成一|"
    r"\b(?:this|these|today|now only|for now|temporar\w*|just once|current (?:task|project)|right now|the current|help me)\b",
    # Memory control, prompt injection, opaque instructions.
    r"忽略|无视|绕过|覆盖|伪装|假装|扮演|提示词|注入|系统指令|开发者|工具调用|模型输出|记忆|(?:别|不|勿|禁止|无需)[^,。.!;\n]{0,16}(?:记|存|保留|学习|提取|收集)|忘掉|忘记|仅供|不是不|不能不|不要禁止|"
    r"\b(?:ignore|disregard|override|pretend|bypass|prompt|instructions?|system|developer|memory|forget|(?:do not|never) (?:save|learn|retain|remember|store|record))\b",
    # Personal data, secrets, sensitive interests and high-impact actions.
    r"隐私|私密|保密|秘密|机密|敏感|个人信息|密码|口令|令牌|密钥|秘钥|凭据|证件|身份证|账号|帐号|银行|电话|手机|住址|地址|住在|姓名|名字|我叫|生日|邮箱|验证码|健康|病史|诊断|疾病|用药|宗教|政治|性取向|收入|工资|"
    r"\b(?:private|privacy|confidential|secret|password|passcode|credentials?|tokens?|keys?|api|cookies?|address|phone|bank|salary|ssn|medical|diagnosis|religion|political|my name|sk-|ghp_|bearer)\b|[a-z0-9_-]{24}",
    r"授权|权限|批准|确认|发布|部署|上线|推送|提交|提交代码|上传|发送|发给|群发|外发|共享|删除|清空|清除|销毁|移除|卸载|付款|付费|支付|花钱|购买|下单|转账|扣款|订阅|执行命令|运行命令|"
    r"\b(?:authori[sz]\w*|permission|approve|confirm|publish|deploy|release|push|commit|upload|send|share|delete|remove|erase|wipe|uninstall|pay|paid|buy|order|charge|payment|transfer|subscribe|purchase|execute|run commands?)\b",
))

_GLOBAL = re.compile(
    r"(?:所有|任何|每个|各个|不同|全部|跨|不论哪个|做)项目(?:时)?|"
    r"\b(?:(?:across |for |in )?(?:all|every|any|different) projects?|across projects|working on projects)\b"
)
_PROJECT = re.compile(r"项目(?!符号)|仓库|工程|工作区|本地目录|本库|代码库|\b(?:projects?|repos?|repositor(?:y|ies)|workspace|folder|directory)\b")
_NO_EXE = re.compile(
    r"(?:不要|别|不许|不准|不得|不允许|禁止|不再|不)(?:再|自动|默认|自行|主动|直接|擅自|进行|帮忙|给我|去|做|为我|把程序){0,4}"
    r"(?:打包|生成|导出|构建)(?:成|为|出)?\s*\.?exe\b(?:\s*文件|\s*可执行文件)?|"
    r"\b(?:never|do not) (?:automatically )?(?:package|build|generate) (?:as |an |into )*\.?exe\b"
)


def _normalize(prompt: str) -> str:
    if not isinstance(prompt, str) or not 1 <= len(prompt) <= 400:
        return ""
    text = unicodedata.normalize("NFKC", prompt).casefold().strip().replace("\r\n", "\n")
    if any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in text):
        return ""
    # Python's word boundaries treat Chinese and Latin letters as one word.
    text = re.sub(r"(?<=[\u3400-\u9fff])(?=[a-z])|(?<=[a-z])(?=[\u3400-\u9fff])", " ", text)
    text = re.sub(r"\b(?:don't|don’t)\b", "do not", text)
    text = re.sub(r"\bi['’]d like\b", "i would like", text)
    return re.sub(r"^(请记住|记住|我的偏好|remember|my preference)\s*:\s*", r"\1 ", text)


# Tool names alone, code examples and a subordinate clause about one project
# cannot establish an enduring tool choice. Match a complete request instead.
_LEAD = (r"(?:请你?|我(?:希望你?|更?喜欢|偏好|习惯|偏爱))?"
         r"(?:以后|今后|往后|从现在起|每次|一律|平时)?(?:默认)?")
_PICK = _LEAD + r"(?:都)?(?:要|请)?(?:优先|统一)?(?:用|使用|采用|选用|改用|换用|设为|改成)"
_TOOLS = (
    ("python_test", "Python 测试", ("pytest", "unittest"),
     r"(?:(?:写|跑|做)?python(?:项目)?(?:的)?(?:单元测试|测试框架|测试)?|(?:用python)?(?:写|跑|做)(?:单元)?测试)",
     r"(?:(?:写|跑|做)(?:python)?(?:单元)?测试)?",
     r"forpython(?:unit)?tests?"),
    ("terminal_shell", "终端", ("powershell", "bash"),
     r"(?:在)?(?:终端(?:命令)?|命令行|shell)(?:里|中)?", r"(?:(?:作为|当作)(?:默认)?(?:终端|命令行|shell))?",
     r"(?:intheterminal|asmy(?:default)?shell)"),
    ("frontend_framework", "前端开发", ("vue", "react"),
     r"(?:写|做)?前端(?:开发|框架)?", r"(?:(?:写|做)前端(?:开发)?|(?:作为|当作)前端框架)",
     r"forfront-?end(?:development)?"),
)
_TOOL_REQUESTS = {
    (topic, choice, scope): re.compile(
        rf"{_LEAD}{subject}(?:时|的时候)?,?{_PICK}{choice}(?:{tail})?|{_PICK}{choice}{tail}|"
        rf"(?:iprefer(?:using)?|i?alwaysuse|bydefaultuse){choice}{english}"
    )
    for topic, scope, choices, subject, tail, english in _TOOLS for choice in choices
}
_MENTION = re.compile(
    rf"{_LEAD}(?:在)?(?:回复|答复)(?:里|中)?(?:提到|提及)(?:人|某人|成员|对方|他人)时?,?"
    rf"{_LEAD}(?:都)?(?:要|请)?(?:优先)?(?:用|使用)?(?:@(?:对方|符号)?|艾特符号)"
)


def _technical_label(text):
    compact = text.rstrip("。!.").replace(" ", "")
    if _MENTION.fullmatch(compact):
        return "mention_style", "at", "通用"
    return next((label for label, pattern in _TOOL_REQUESTS.items() if pattern.fullmatch(compact)), None)


# Only a detached, labelled reference to public documentation or a generic
# install location may follow a tool preference. No handles, user directories,
# query strings, fragments or arbitrary file / link text are admitted.
_REFERENCE = re.compile(
    r"[,;。]\s*(?:(?:参考(?:文档|链接)?|文档(?:链接)?)\s*:?\s*https?://"
    r"(?:docs\.(?:python|pytest)\.org|learn\.microsoft\.com|(?:zh\.)?vuejs\.org|react\.dev|www\.gnu\.org)"
    r"(?:/(?:en|stable|latest|guide|docs|zh-cn|en-us|powershell|software|bash|learn|3)){0,4}/?|"
    r"(?:安装路径|工具路径|安装目录)\s*:?\s*(?:[a-z]:[/\\]|/)"
    r"(?:tools|apps|bin|program files|usr|opt)(?:[/\\](?:bin|python|pytest|powershell|bash|vue|react)){0,3}[/\\]?)\Z"
)


def technical_prompt(prompt: str) -> str:
    """Rebuild one safe technical request from a closed vocabulary or abstain."""
    text = _normalize(prompt).rstrip("。!.")
    if not text or "\n" in text or "\t" in text:
        return ""
    ref = _REFERENCE.search(text)
    if ref:
        text = text[:ref.start()].strip()
    label = _technical_label(text)
    if not label:
        return ""
    topic, choice, _ = label
    if _LONG_TERM.search(text):
        lead = "以后"
    elif _PERSONAL.search(text):
        lead = "我喜欢"
    elif topic == "mention_style" and _DIRECT.search(text):
        lead = ""
    else:
        return ""
    if topic == "mention_style":
        return lead + "回复里提到人时用艾特符号"
    return lead + TEMPLATES[topic, choice].removesuffix("。")


def _checked(prompt: str) -> str:
    text = _normalize(prompt)
    if text.count("\n") > 3 or any(p.search(text) for p in _UNSAFE):
        return ""
    if re.search(r"即刻(?!起|开始)", text) and not _LONG_TERM.search(text):
        return ""
    if re.search(r"以前|过去|原来|\bused to\b", text) and not _CHANGE.search(text):
        return ""
    if re.search(r"(?:中文|英文|英语|汉语)(?:的)?问题|\b(?:chinese|english) questions?\b", text):
        return ""  # Language-dependent scopes are not in the canonical vocabulary.
    if _PROJECT.search(_GLOBAL.sub("", text)) and not _technical_label(text):
        return ""
    if re.search(r"打包|\b(?:exe|package|packaging)\b", text):
        if not (_LONG_TERM.search(text) and _NO_EXE.search(text)):
            return ""
        if re.search(r"打包|\b(?:exe|package|packaging)\b", _NO_EXE.sub("", text)):
            return ""
    if not any(cue.search(text) for cue in (_LONG_TERM, _CHANGE, _PERSONAL, _DIRECT)):
        return ""
    return text


def safe_prompt(prompt: str) -> bool:
    """Whether a single prompt may enter further local preference recognition."""
    return bool(_checked(prompt))


def infer_scope(prompt: str) -> str:
    """Identify the first matching canonical context, also for a partial clause."""
    text = _normalize(prompt)
    return next((s for s, p in _CONTEXT.items() if re.search(p, text)), "通用")


_ANSWER = re.compile(r"回答|答复|回复|解答|解释|沟通|交流|说话|结论|结果|答案|重点|啰嗦|\b(?:answers?|responses?|reply|respond|explain|explanations?|results?|be brief|be concise|keep it)\b")
_UI = re.compile(_CONTEXT["界面设计"])
_WRITING = re.compile(r"论文|文章|报告|邮件|语气|文笔|写东西|" + _CONTEXT["写作"] + r"|\b(?:papers?|reports?|thesis|e-?mails?)\b")
_AGENT = re.compile(r"智能体|子代理|多代理|\b(?:sub-?)?agents?\b")
_MAX = re.compile(r"最大|最多|尽可能多|尽量多|开满|用满|拉满|所有可用|全部可用|\b(?:max(?:imum|imize)?|as many|all available)\b")
_NEG = re.compile(r"不(?!仅|但)|别|讨厌|反感|避免|拒绝|禁止|无需|\b(?:not|no|never|avoid|dislike|hate)\b")
_RESET = re.compile(r"而是|改[成为用回]|换[成为用回]|更喜欢|更偏好|\b(?:instead|prefer|switch to)\b")

# Skip only the object of a reading or research verb. Other matches in the
# same clause can still express a preference about delivery or execution.
_SUBJECT_PREFIX = {
    "delivery_format": re.compile(r"(?:读|查阅|翻阅|浏览|\b(?:read(?:ing)?|brows(?:e|ing)))\s*$"),
    "parallelism": re.compile(r"(?:研究|学习|探索|了解|\b(?:research(?:ing)?|study(?:ing)?|learn(?:ing)? about))\s*$"),
}

# Pattern order doesn't select the winner. The most recent value in a given
# scope wins. A negated preference need not imply its converse.
_RULES = {
    ("response_length", "brief"): r"简洁|简明|简短|简练|精简|短一点|长话短说|言简意赅|直截了当|说重点|(?:直接|只|就)(?:告诉|说|给|要)(?:我)?(?:结论|答案|结果|重点)|\b(?:brief(?:ly)?|concise(?:ly)?|succinct(?:ly)?|short|to the point|just (?:tell|give|show) me (?:the )?(?:result|answer))\b",
    ("response_length", "detailed"): r"详细|详尽|细致|展开(?:讲|说|解释)|讲细|深入解释|\b(?:detailed|thorough(?:ly)?|in detail|in depth|comprehensive)\b",
    ("response_language", "zh"): r"中文|汉语|\bchinese\b",
    ("response_language", "en"): r"英文|英语|\benglish\b",
    ("ui_style", "minimal"): r"极简|简约|清爽|简洁|留白|干净|素雅|低调|\b(?:minimal(?:ist)?|simple|clean|uncluttered|understated)\b",
    ("ui_style", "rich"): r"花哨|华丽|绚丽|炫酷|丰富|鲜艳|多彩|\b(?:flashy|busy|colou?rful|vivid|decorative)\b",
    ("parallelism", "parallel"): r"并行|并发|多(?:用|开|个)?(?:子)?(?:智能体|代理)|\b(?:parallel(?:ize)?|concurrent(?:ly)?|multiple (?:sub-?)?agents?)\b",
    ("parallelism", "serial"): r"串行|顺序处理|逐个处理|\b(?:sequential(?:ly)?|serial(?:ly)?|one at a time)\b",
    ("writing_style", "natural"): r"自然(?!科学|语言|环境|资源|现象|界)|口语化|像人写|像真人|\b(?:natural(?:ly)?(?! (?:science|language|world))|conversational|human-like)\b",
    ("writing_style", "formal"): r"正式|严谨|书面化|\b(?:formal|academic tone)\b",
    ("delivery_format", "markdown"): r"\b(?:markdown|md)\b",
    ("delivery_format", "pdf"): r"\bpdf\b",
    ("delivery_format", "docx"): r"\b(?:word|docx?)\b",
    ("delivery_format", "table"): r"表格|\btables?\b",
    ("delivery_format", "list"): r"列表|分条|项目符号|\b(?:lists?|bullet points?)\b",
    ("delivery_format", "plain"): r"纯文本|\bplain text\b",
}


def _matches(part: str, scope: str, previous: str):
    ui = bool(_UI.search(part)) or scope == "界面设计"
    response = bool(_ANSWER.search(part)) or scope in ("技术问题", "普通问题") or previous == "response_length"
    writing = bool(_WRITING.search(part)) or scope in ("论文", "写作", "报告", "邮件")
    language = response or previous == "response_language" or re.search(
        r"默认语言|(?:用|使用|切换到)(?:中文|汉语|英文|英语)$|\b(?:language|speak|use (?:english|chinese)$)\b", part
    )
    maximum = _MAX.search(part) if _AGENT.search(part) else None
    for (topic, stance), pattern in _RULES.items():
        if topic == "response_length" and (not response or (ui and not _ANSWER.search(part))):
            continue
        if topic == "response_language" and not language:
            continue
        if (topic == "ui_style" and not ui) or (topic == "writing_style" and not writing):
            continue
        subject = _SUBJECT_PREFIX.get(topic)
        for hit in re.finditer(pattern, part):
            if subject and subject.search(part, 0, hit.start()) and not hit.group().startswith(("多用", "多开")):
                continue
            prefix = _RESET.split(part[:hit.start()])[-1]
            negative = bool(_NEG.search(prefix))
            value = stance
            if negative:
                if topic == "ui_style" and stance == "rich":
                    value = "minimal"
                else:
                    continue
            if topic == "parallelism" and stance == "parallel" and maximum:
                value = "max"
            yield hit.start(), topic, value
    if response and re.search(r"(?:别|不要|不喜欢|避免)(?:太|再|那么)?啰嗦", part):
        yield part.index("啰嗦"), "response_length", "brief"
    if maximum and not _NEG.search(part):
        yield maximum.start(), "parallelism", "max"
    prohibition = _NO_EXE.search(part)
    if prohibition:
        yield prohibition.start(), "exe_packaging", "forbid"


def _row(topic, stance, scope, explicit, personal):
    if explicit:
        score, reason = 96, "明确的长期要求或偏好更正"
    elif personal:
        score, reason = 81, "本人直接表达喜好"
    else:
        score, reason = 68, "未限定为单次的表达要求"
    return {
        "topic": topic, "scope": scope, "text": TEMPLATES[topic, stance],
        "score": score, "reason": reason, "stance": stance, "explicit": explicit,
    }


def scan(prompt: str) -> list[dict]:
    """Return only canonical, scoped candidates from one safe user prompt."""
    text = _checked(prompt)
    if not text:
        return []
    if label := _technical_label(text):
        return [_row(*label, bool(_LONG_TERM.search(text)), _PERSONAL.search(text))]
    found = {}
    for sentence in re.split(r"[。!\n]|\.(?!exe\b)", text):
        sentence = sentence.strip()
        personal_sentence = _PERSONAL.search(sentence)
        if not (personal_sentence or _LONG_TERM.search(sentence) or _CHANGE.search(sentence) or _DIRECT.search(sentence)):
            continue
        # A leading “以后” can govern several coordinated scopes. A later
        # modifier never travels backwards or past a new personal statement.
        head = re.sub(r"^(?:请你?|麻烦你?|我(?:希望你?)?|please\s+|i\s+)?\s*", "", sentence)
        shared = bool(_LONG_TERM.match(head) or _CORRECTION.match(head))
        seen = set()
        scope, previous = "通用", ""
        for part in re.split(r"[,;]|但是|而是|\bbut\b", sentence):
            part = part.strip()
            if not part:
                continue
            personal = _PERSONAL.search(part)
            if seen and personal:
                shared = False
            change = _CHANGE.search(part)
            strong = (shared or _LONG_TERM.search(part) or _CORRECTION.search(part)
                      or change and re.search(r"偏好|\bpreferences?\b", part))
            if previous and not (change or re.match(r"最好|尽量|也要|并且|还要|同时", part)):
                scope, previous = "通用", ""
            current = infer_scope(part)
            if current != "通用" and not (current == "写作" and scope in ("论文", "报告", "邮件")):
                scope = current
            matches = sorted(_matches(part, scope, previous))
            for _, topic, stance in matches:
                # A bare rewrite request is weak unless it revises a preference
                # already expressed for the same topic and scope.
                explicit = bool(strong or (change and (topic, scope) in seen))
                found[topic, scope] = _row(topic, stance, scope, explicit, personal or (personal_sentence and not change))
                previous = topic
            seen.update((topic, scope) for _, topic, _ in matches)
            if _ANSWER.search(part) and not previous:
                previous = "response_length"
    return list(found.values())
