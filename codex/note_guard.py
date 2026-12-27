"""Extra exclusions for Codex note candidates, before clipping or persistence."""
import re
from unicodedata import normalize


# A subcommand followed by an explanation is often the subject of a question.
# Keep the exception next to the verb, never after free-form arguments.
_DISCUSSION = (r'(?![ \t]+(?:为什么|为何|是什么|有什么|有何|怎么|如何|失败|报错|报告了什么|'
               r'(?:fails?|failed|reports?|reported|means?)\b[^\r\n]*[.?!][ \t]*\r?(?:\n|$)))')
_COMMAND = (
    r'(?:(?:python(?:3(?:\.\d+)?)?|py|node|pwsh|powershell|cmd|bash|sh)(?:\.exe)?[ \t]+'
    r'(?:[-./\\]|[\w.-]+\.(?:m?js|py|sh|ps1)\b)|'
    r'(?:pip3?|npm|npx|yarn|pnpm|docker|cargo|git)(?:\.exe)?[ \t]+'
    r'(?:-|(?:install|run|build|test|add|config|diff|pull|push|status|commit|log|clone|checkout|show|fetch|init)\b)'
    + _DISCUSSION + r'|'
    r'(?:curl|wget|echo|cd|ls|dir|cat|rm|sudo)[ \t]+(?=[-a-z0-9./\\\x27"])|'
    r'(?:Get|Set|New|Remove|Copy|Move|Start|Stop|Write|Invoke|Test|Select|Import|Export)-[a-z]+(?=\s|$)'
    + _DISCUSSION + r')')

# Multiline pastes can have unrestricted prose in their body. Keep preceding
# human instructions only. Markdown fences and closed tool blocks are removed
# by memory.prose before this pass.
_ROLE = r'(?:用户|助手|助理|human|user|assistant|system|developer|tool)'
# Use the same row boundaries as str.splitlines() in the sentence extractor.
_BREAK = re.compile(r'\r(?!\n)|[\v\f\x1c-\x1e\x85\u2028\u2029]')
_PASTE = re.compile(
    r'^[ \t]*+(?:[#*>-]{1,5}[ \t]*+)?(?:'
    r'【(?:本会话|本次对话|完整对话|历史对话|聊天记录).{0,30}(?:存档|历史原文|记录原文)|'
    r'\[(?:用户发言|助手回复|系统指令记录|工具执行结果|工具调用[^\]\n]{0,40})\]|'
    r'(?:\d+[.)、][ \t]*)?' + _ROLE + r'(?:\*\*)?[ \t]*(?:[：:]|\r?\n)|'
    r'[\[【<]' + _ROLE + r'[\]】>]|(?:我|你|me|you)[ \t]*[：:]|'
    r'(?:(?:以下|下面|这)[是为])?(?:工具(?:调用)?(?:输出|结果|返回值?)|工具调用|运行结果|运行输出|命令输出|标准输出|'
    r'聊天记录|对话记录|历史对话|完整对话|对话原文|会话存档|配置文件内容|配置内容|堆栈|报错信息)'
    r'(?:如下|(?:\*\*)?[ \t]*(?:[：:]|\r?\n))|'
    r'(?:以下是|以下为|这是)?(?:配置|历史记录|输出(?:结果)?)(?:如下(?!问题)|[ \t]*[：:][ \t]*\r?$)|'
    r'(?:here (?:is|are) (?:the )?)?(?:chat history|transcript|conversation history|tool (?:execution )?'
    r'(?:output|result)|command output|stdout|stderr|logs?|file contents?|source code|stack trace)'
    r'(?: follows)?(?:\*\*)?[ \t]*(?:[：:]|\r?\n)|'
    r'(?:configuration|config|chunk id|wall time|original token count)[ \t]*[：:]|output:[ \t]*\r?$|'
    r'process exited with code -?\d+|[\w.]*error:[^\n]*\n[ \t]+at[ \t]+|'
    r'[^\r\n]{1,256}\r?\n[ \t]*---+(?:[ \t]+--+)+[ \t]*\r?$|'
    r'(?:Traceback \(most recent call last\)|diff --git |\*\*\* Begin Patch|<<< (?:BEGIN|user|assistant))|'
    r'(?:' + _COMMAND + r')(?=[^\n]*\n)|'
    r'(?:(?:const|let|var)[ \t]+)?[\w.]+[ \t]*=[ \t]*[\[({][ \t]*\r?\n|'
    r'select[ \t][^\n]*\n[ \t]*from[ \t]+|'
    r'(?:async[ \t]+)?(?:def|class|for|while|if|with|try|except)\b[^\n]{0,512}:\r?\n[ \t]+|'
    r'\[[a-z_][\w.-]{0,60}\][ \t]*\r?\n[ \t]*[\w.-]{1,64}[ \t]*=|'
    # A heading with a complete question or sentence below is often a task list.
    r'(?!(?:questions?|tasks?|goals?|plan|steps?|constraints?|notes?|summary|todo|problem|results?|next):'
    r'[^\n]{0,200}\n[ \t]*(?:- |[a-z]+: )[^:\n]{1,200}[.?!。！？][ \t]*\r?$)'
    r'[a-z_][\w.-]{0,63}:[ \t]*(?:[|>][-+]?|[^\n]{0,200})\r?\n[ \t]*(?:- |[a-z_][\w.-]{0,63}:))',
    re.I | re.M)

# ASCII boundaries allow Chinese text directly beside an English field name.
_LABEL = (r'姓名|我的名字|我的真名|联系电话|电话号码|微信号|身份证号码|收货地址|住址|出生日期|'
          r'用户名|账[户号]名?|邮箱|电子邮件|学号|工号|护照号|联系方式|银行卡号|地址|电话|生日|手机号|密钥|密码|口令|令牌|验证码|'
          r'(?a:\b(?:my name|full[ _-]?name|address|date of birth|dob|ssn|phone|mobile|user[ _-]?name|'
          r'pwd|pin|access[ _-]?key|client[ _-]?secret|auth|password|api[ _-]?key|token)\b)(?:[ \t]*码)?')
_QUESTION = r'(?:是(?:什么|否(?!定)|不是|如何|怎么|怎样|必填项?吗)|为(?:什么|何))'
_INTRO = r'我叫(?!你|他|她|它|大家)|我(?:住在|家地址)|住址在|(?a:\bi live at\b)'
_FIELD = re.compile(
    r'(?:' + _INTRO + r'|(?:' + _LABEL + r')(?:\*\*)?[ \t]*'
    r'(?:[：:=＝]|(?!' + _QUESTION + r')(?:就是|是|为|叫)|'
    r'(?a:\bis\b)(?![ \t]+(?:invalid|expired|incorrect|missing|required)[.!?。！？]?[ \t]*$)))', re.I)
_WRAPPED = re.compile(_FIELD.pattern + r'(?:[ \t]*[：:=＝])?(?:\*\*)?[ \t]*\r?\n\s*[^\n]*', re.I)
_PRIVATE = re.compile(
    r'姓名[ \t]+(?!' + _QUESTION + r')\S|(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)|'
    r'(?<!\d)1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?!\d)|(?<!\d)(?:\d{4}[ -]){3}\d{4}(?!\d)|'
    r'(?:密钥|令牌|口令|密码|验证码|秘钥)[ \t]+(?!登录|配置|界面|验证|重置|过期|功能|管理|' + _QUESTION + r')\S|'
    r'(?<![\w.-])[\w.-]{1,80}@[\w.-]{1,160}\.[a-z]{2,}|(?:^|\s)--(?:password|token|api-key|secret)\b', re.I)
_PATH = re.compile(
    r'[a-z]:[/\\]|\\\\|(?:^|[\s:：]|[\u4e00-\u9fff])(?:~|\.{1,2})?[/\\][\w.-]+[/\\]|'
    r'(?:^|[\s:：])(?:\.{1,2}|~)?[/\\][\w.-]+|[a-z_-][/\\][\w.-]+[/\\][\w.-]|'
    r'[/\\][\w-]{1,128}\.[a-z0-9]{1,10}\b|://', re.I)
_CODE = re.compile(
    r'^[ \t]*(?:[$#>]|' + _COMMAND + r'|'
    r'(?:select .+ from |insert into |delete from |update \w+ set |create table |throw |raise |'
    r'(?:if|for|while)\s*\(|(?:stdout|stderr|exit code|wall time|chunk id):)|'
    r'[\w.]+\s*\([^\n]*\)\s*[;:]?\s*$)|'
    r'\b(?:print|console\.log|printf|alert|eval|exec)\s*\(|[{}]|=>|:=|\+\+;|--[a-z]+[ =]|'
    r'(?<!\w)\w+[ \t]*[+*/%-]?=[ \t]*\S|\x1b\[', re.I)


def before_paste(text: str) -> str:
    """Separate source material before interpreting a user's instructions."""
    text = _BREAK.sub('\n', text)
    marker = _PASTE.search(text)
    return text[:marker.start()] if marker else text


def strip_material(text: str) -> str:
    """Also exclude values wrapped onto the next line from generated notes."""
    return _WRAPPED.sub(' <omitted> ', before_paste(text))


def safe_line(line: str) -> bool:
    """Check one candidate in addition to the hook's own value and code filters."""
    candidate = normalize('NFKC', line).strip()
    return bool(candidate) and not any(p.search(candidate) for p in (_FIELD, _PRIVATE, _PATH, _CODE))
