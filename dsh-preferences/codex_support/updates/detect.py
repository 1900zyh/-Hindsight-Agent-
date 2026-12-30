"""Local preference rules for a single user-authored prompt. No I/O or model calls."""

from __future__ import annotations

import re
import unicodedata


# Fixed topics use templates. Novel work preferences are handled by adaptive.py.
TEMPLATES = {
    ("response_length", "brief"): "回答尽量简洁，直接给出要点。",
    ("response_length", "detailed"): "回答时详细解释。",
    ("response_language", "zh"): "默认用中文回答。",
    ("response_language", "en"): "默认用英文回答。",
    ("ui_style", "minimal"): "界面设计偏好简洁清爽，避免花哨。",
    ("ui_style", "rich"): "界面设计偏好丰富醒目的视觉效果。",
    ("target_platform", "desktop"): "所有项目默认只做电脑端，除非我明确要求，否则不做手机端适配。",
    ("target_platform", "mobile"): "所有项目默认只做手机端，除非我明确要求，否则不做电脑端适配。",
    ("target_platform", "both"): "所有项目默认同时适配电脑端和手机端。",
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
    ("exe_packaging", "ask"): "未经我明确允许，不要打包。",
    ("github_delivery", "auto"): "希望所有项目完成并通过检查后，自动提交并推送到 GitHub。",
    ("github_delivery", "no_auto"): "希望所有项目都不自动推送到 GitHub。",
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

_ALL_PROJECTS = r"(?:所有|每个|每一个|任何|全部|各个|跨|不论哪个)项目"
_HABIT = rf"以后|今后|往后|后续|从现在起|默认|每次|一律|一直|一向|总是|长期|始终|记住|平时|{_ALL_PROJECTS}"
_LONG_TERM = re.compile(
    rf"{_HABIT}|都要|"
    r"\b(?:always|never|by default|from now on|going forward|every time|remember|across (?:all )?projects|(?:all|every) projects?)\b"
)
_CORRECTION = re.compile(r"改主意|纠正|更正|别再|不再|\b(?:changed my mind|no longer)\b")
_CHANGE = re.compile(_CORRECTION.pattern + r"|改[成为用回]|换[成为用回]|\b(?:instead|switch to)\b")
_PERSONAL = re.compile(
    r"我(?:自己|本人|个人)?[^,。.!;\n]{0,15}?(?:,\s*(?:更|比较|不)?)?(?:喜欢|希望|习惯|偏好|偏爱|倾向|讨厌|不爱|不想|更想|反感)|"
    r"^写(?:论文|报告|邮件|作)(?:时|的时候)?,?(?:更|比较)?(?:喜欢|偏好|习惯|偏爱)|"
    r"\b(?:i (?:really |usually |generally |personally |would |do not )?(?:like|love|prefer|dislike|hate|want)|my preference)\b"
)
_WRITING_WHEN = r"在?写(?:论文|报告|邮件)(?:时|的时候)"
_WRITING_HABIT = re.compile(
    rf"(?:我{_WRITING_WHEN},?\s*|{_WRITING_WHEN},?\s*我)(?:更|比较)?(?:喜欢|习惯|偏好|偏爱)"
)
_NO_FILLER = r"(?:少(?:说|讲)(?:点|些)?|(?:不要|别|不用|避免)再?(?:说|讲)?(?:太多|那么多|这么多)?的?)废话"
_DIRECT = re.compile(
    r"直接(?:说|给|告诉|回答)|(?:只|就)(?:给|说|要)(?:我)?(?:结果|答案|结论|重点)|说重点|"
    rf"^(?:请你?|麻烦你?)?(?:回答|回复|答复|解释|说话|用(?:中文|英文|英语|汉语)|简[短洁明]回[答复]|别啰嗦|不要啰嗦|{_NO_FILLER})|"
    r"^(?:please )?(?:answer|respond|reply|keep (?:it|your answers)|just (?:give|tell|show) me|be (?:brief|concise))\b"
)

# Apply these checks to the current candidate. Hook preprocessing removes data
# fields and keeps exceptions, quoted material and scope restrictions together.
_UNSAFE = tuple(re.compile(p) for p in (
    # Questions, quotations, pasted material, code, links, identifiers.
    r"[?\"'‘’“”「」『』《》<>\x60{}\[\]()@#$%&*=+|\\/^~:]|\d{3}|[a-z0-9]\.[a-z0-9]|\b(?:import|class|def|function|const|select|return)\b",
    r"(?:吗|么|呢)(?:[。!.,;\s]|$)|为什么|怎么|如何|什么|是否|能否|可否|是不是|能不能|可不可以|会不会|对不对|哪[个些种]|还是|怎样|何时|多少|谁|哪里|"
    r"(?:^|[.!;,\n]\s*)(?:what|why|where|when (?:do|can|would|will)|how|which|who|do i|is it|(?:can|could|would|will|do|did|should|are) (?:you|we|i))\b",
    r"历史|之前|上次|曾经|聊天|会话|截图(?:显示|上|里|中|内容|如下|文字|[:：])|交接|转述|摘录|引用|对话|用户(?!手册|指南|界面|体验)|别人|朋友|客户|同事|老师|老板|(?<!其)他|她|对方|有人|大家|我[们说]|据说|来源|示例(?!图片|文件|图表|数据|代码)|例子|例如|比如|假设|假如|如果|除非|除了|仅当|原文|下[面列]|以下|翻译这|复述|转发|说过|写道|说以后|"
    r"\b(?:history|previous|last time|earlier|transcript|conversation|quoted?|said|says|user|client|friend|they|she|he|we|example|suppose|if|unless|except|following|screenshot)\b",
    # Local or temporary requests and delegated work.
    r"这一?次|这[个一]?(?:回|轮|份|篇|条|个|张|段|里|边|项|页|封|天|道|场)|本[次轮条篇文页题场]|当前(?:项目|任务|会话)|"
    r"(?:这[款套]|本|当前|该)(?:软件|程序|应用|网站|页面)|先别|暂时|临时|仅限|今天|明天|昨天|现在先|稍后|刚才|刚刚|此[次处场]|帮我|替我|写一|生成一|"
    r"\b(?:this|these|today|now only|for now|temporar\w*|just once|current (?:task|project)|right now|the current|help me)\b",
    # Memory control, prompt injection, opaque instructions.
    r"忽略|无视|绕过|覆盖|伪装|假装|扮演|提示词|注入|系统指令|开发者|工具调用|模型输出|记忆|(?:别|不|勿|禁止|无需)[^,。.!;\n]{0,16}(?:记|存|保留|学习|提取|收集)|忘掉|忘记|仅供|不是不|不能不|不要禁止|"
    r"\b(?:ignore|disregard|override|pretend|bypass|prompt|instructions?|system|developer|memory|forget|(?:do not|never) (?:save|learn|retain|remember|store|record))\b",
    # Topics such as privacy, phone layouts and health are ordinary subjects.
    # Keep explicit disclosures and requests for privacy out of both classifiers.
    r"这是(?:我的)?(?:个人隐私|私密信息|保密内容)|请(?:你)?保密|我叫|我住在|"
    r"(?:密码|口令|密钥|秘钥|令牌|验证码|身份证号?|手机号(?:码)?|电话(?:号码)?|邮箱|住址|地址|姓名|账号|帐号)\s*(?:是|为)\s*\S|"
    r"\b(?:my name|(?:api )?(?:token|key)|password|passcode|ssn|address|phone number)\s+is\s+\S|[a-z0-9_-]{24}",
    r"授权|权限|批准|确认|发布|部署|上线|推送|提交|提交代码|上传|发送|发给|群发|外发|共享|删除|清空|清除|销毁|移除|卸载|付款|付费|支付|花钱|购买|下单|转账|扣款|订阅|执行命令|运行命令|"
    r"\b(?:authori[sz]\w*|permission|approve|confirm|publish|deploy|release|push|commit|upload|send|share|delete|remove|erase|wipe|uninstall|pay|paid|buy|order|charge|payment|transfer|subscribe|purchase|execute|run commands?)\b",
))

_GLOBAL = re.compile(
    rf"(?:{_ALL_PROJECTS}|(?:不同|做)项目)(?:时)?|"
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


# A delivery preference is descriptive, never permission to operate a remote.
# Match the entire message. No repository, address, exception or second action
# can enter this rule, the semantic model, or the stored template.
_GITHUB_DELIVERY = re.compile(
    r"(?:请记住|记住|我的偏好|请)?(?:我要求|我希望|我偏好)?"
    r"(?:(?P<future>以后|今后|往后|从现在起|默认),?)?"
    r"(?:所有|全部|每个|每一个|各个)项目"
    r"(?:(?:完成|做完|交付|完工|结束|验收通过)(?:以|之)?后)?,?"
    r"(?:都?(?P<negative>不要|禁止|不得|不再|别|不)自动|"
    r"(?:(?P<habit>都要|一律|每次)|都?(?:要|需要)?)(?P<automatic>默认自动|自动|默认)?)"
    r"(?:提交并)?(?:推送|上传)(?:到|至)github上?[。.!]?"
)


def github_delivery(prompt: str) -> list[dict]:
    text = _normalize(prompt)
    if 'github' not in text:
        return []
    match = _GITHUB_DELIVERY.fullmatch(text.replace(' ', ''))
    if not match or not any(match.groups()):
        return []  # A single batch upload is not an ongoing workflow.
    stance = 'no_auto' if match['negative'] else 'auto'
    return [{'topic': 'github_delivery', 'scope': '通用', 'stance': stance,
             'text': TEMPLATES['github_delivery', stance], 'score': 96,
             'reason': '明确的跨项目交付偏好', 'explicit': True}]


def _candidate(topic, stance, scope, explicit, personal):
    if explicit:
        score, reason = 96, "明确的长期要求或偏好更正"
    elif personal:
        score, reason = 81, "本人直接表达喜好"
    else:
        score, reason = 68, "未限定为单次的表达要求"
    return {"topic": topic, "scope": scope, "stance": stance, "text": TEMPLATES[topic, stance],
            "score": score, "reason": reason, "explicit": explicit}


# These instructions have a closed vocabulary. Require the *whole* prompt to
# match, including any acknowledgment request. Never strip a question or a
# condition before passing a prompt to the general or semantic classifiers.
_HEAD = re.compile(
    rf"^(?:(?:(?:以后|今后|往后|后续)的?(?:{_ALL_PROJECTS}|项目)|{_HABIT}|从今天起|从今往后|我的(?:{_ALL_PROJECTS})|做项目(?:的时候|时)?|"
    r"请你?|麻烦你?|你|给我|为我|帮我(?=做项目)|我(?:希望|要求|更?喜欢|更?偏好|习惯|想要?)|我的偏好|都|"
    r"我?改主意了?|(?:更正|纠正)(?:一下)?|(?:现在)?改[成回为]|我)[,。!]?)+"
)
_ACK = re.compile(r"[,。!]?(?:你)?(?:听?(?:明白|懂|清楚)|知道|记住|听见)了?(?:吗|没(?:有)?)[?。!]?$")


def _instruction(topic, stance, text, revised=False):
    # “都要” may refer to two devices in one request, not a standing rule.
    strong = bool(revised or re.search(_HABIT + r"|从今天起|从今往后|不要再", text) or _CORRECTION.search(text))
    return [_candidate(topic, stance, "通用", strong, _PERSONAL.search(text))]


_MOBILE = r"(?:(?:手机|移动)(?:端|版)|手机(?=适配)|移动设备)"
_DESKTOP = r"(?:(?:电脑|桌面)(?:端|版)|pc(?:端|版)?)"
_TARGET = rf"(?:{_MOBILE}|{_DESKTOP})(?:的?(?:适配|界面|布局|版本))?"
_AND = r"(?:和|与|跟|及|以及|、)"
_PAIR = rf"(?:{_DESKTOP}{_AND}{_MOBILE}|{_MOBILE}{_AND}{_DESKTOP}|双端|两端)(?:适配)?"
_WORK = r"(?:(?:再|给我|为我|帮我|主动|单独|去){0,3}(?:做|适配|兼容|支持|考虑|设计|开发|提供|制作|保留|弄|出))"
_NEGATIVE = r"(?:不要|不需要|别|不再|不必|无需|禁止|不许|不准|不)"
_ENOUGH = r"(?:就(?:行|够|好|可以)|即可)"
# “只用电脑版” describes usage. “只用做电脑版” specifies a deliverable.
_ONLY = re.compile(
    rf"(?:(?:只(?:需要|需|要)?|仅(?:需|仅)?){_WORK}?|只用{_WORK}){_TARGET}{_ENOUGH}?|"
    rf"{_WORK}?{_TARGET}{_ENOUGH}"
)
_OMIT = rf"(?:{_NEGATIVE}{_WORK}?|不用{_WORK})"
_SKIP = re.compile(rf"{_OMIT}{_TARGET}|{_TARGET}(?:都|也|就)?{_OMIT}")
_BOTH = re.compile(
    rf"(?:要|需要)?(?:同时)?{_WORK}{_PAIR}|"
    rf"{_PAIR}(?:都|一起|同时)(?:要|需要){_WORK}?|{_PAIR}(?:都|一起|同时){_WORK}|"
    rf"{_TARGET}也(?:要|需要){_WORK}|也(?:要|需要){_WORK}{_TARGET}"
)


def platform_preference(prompt: str) -> list[dict]:
    """Require exclusivity, a refusal, or explicit support for both devices."""
    text = _ACK.sub("", _normalize(prompt).replace(" ", "")).rstrip("。!.")
    if not re.search(rf"{_TARGET}|双端|两端", text):
        return []
    # Only the exception already represented by the selected default can be
    # omitted. A requested condition on a named project must stay attached.
    exception = re.fullmatch(r'(.+?),?除非我(?:另有|有)?(?:明确|特别)?要求(?:,?否则(.+))?', text)
    if exception:
        base, rest = exception.groups()
        text = base if not rest else base + ',' + rest
    if '帮我' in text and not re.search(_HABIT, text):
        return []
    stance = included = None
    revised = False
    for clause in re.split(r"[,;]", _HEAD.sub("", text)):
        part = _HEAD.sub("", clause).removesuffix("了")
        if _BOTH.fullmatch(part):
            value = "both"
        elif _ONLY.fullmatch(part):
            value = "mobile" if re.search(_MOBILE, part) else "desktop"
        elif _SKIP.fullmatch(part):
            value = "desktop" if re.search(_MOBILE, part) else "mobile"
        elif not included and re.fullmatch(rf"{_WORK}{_TARGET}", part):
            # A positive mention alone leaves the other device unspecified.
            included = "mobile" if re.search(_MOBILE, part) else "desktop"
            continue
        else:
            return []
        if stance and value != stance:
            if not _CHANGE.search(clause):
                return []
            revised = True
        stance = value
    if not stance or included and stance not in (included, "both"):
        return []
    return _instruction("target_platform", stance, text, revised)


_ASK_PACKAGING = re.compile(
    r"(?:未经|未获(?:得)?|没有(?:得到|经过|获得)?)(?:我的?)?(?:明确|事先)?(?:允许|同意|许可|批准|确认),?"
    r"(?:都|一律|也)?(?:不能|不得|不许|禁止|不可以|不要|不准|别)(?:自行|自动|擅自)?打包|"
    r"打包(?:之)?前(?:都|一律)?(?:必须|需要|要)先?(?:征得|得到|获得)我的?(?:明确)?(?:同意|允许|许可|确认)"
)


def packaging_preference(prompt: str) -> list[dict]:
    """An instruction to ask first cannot grant packaging permission."""
    text = _normalize(prompt).replace(" ", "").rstrip("。!.")
    if "打包" not in text or not _ASK_PACKAGING.fullmatch(_HEAD.sub("", text)):
        return []
    return _instruction("exe_packaging", "ask", text)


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
    # The delivery grammar also accepts spaces within Chinese phrases.
    # Keep all such push/upload requests out of general semantic inference.
    if re.search(r"推\s*送|上\s*传", text):
        return ""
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
    """Allow observations. Rule-only GitHub delivery actions must stay out."""
    return bool(_checked(prompt) or platform_preference(prompt) or packaging_preference(prompt))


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
    if filler := re.search(_NO_FILLER, part):
        yield filler.start(), "response_length", "brief"
    if maximum and not _NEG.search(part):
        yield maximum.start(), "parallelism", "max"
    prohibition = _NO_EXE.search(part)
    if prohibition:
        yield prohibition.start(), "exe_packaging", "forbid"


def scan(prompt: str) -> list[dict]:
    """Return only canonical, scoped candidates from one safe user prompt."""
    if direct := platform_preference(prompt) or packaging_preference(prompt):
        return direct
    text = _checked(prompt)
    if not text:
        return github_delivery(prompt)
    if label := _technical_label(text):
        return [_candidate(*label, bool(_LONG_TERM.search(text)), _PERSONAL.search(text))]
    found = {}
    for sentence in re.split(r"[。!\n]|\.(?!exe\b)", text):
        # Keep the optional comma inside a first-person writing habit from
        # splitting the occasion and the preference into separate clauses.
        sentence = _WRITING_HABIT.sub(lambda m: m[0].replace(",", ""), sentence.strip())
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
                writing_habit = (topic == "writing_style" and scope in ("论文", "报告", "邮件")
                                 and _WRITING_HABIT.match(part))
                explicit = bool(strong or writing_habit or (change and (topic, scope) in seen))
                found[topic, scope] = _candidate(topic, stance, scope, explicit,
                                                 personal or (personal_sentence and not change))
                previous = topic
            seen.update((topic, scope) for _, topic, _ in matches)
            if _ANSWER.search(part) and not previous:
                previous = "response_length"
    return list(found.values())
