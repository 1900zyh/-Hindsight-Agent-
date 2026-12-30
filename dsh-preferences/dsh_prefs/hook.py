"""DSH sidecar. The plugin filters live Desktop events before invoking this code."""
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import unicodedata

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = 'dsh_prefs'
from . import activity, detect, prefs, semantic, settings, workspace


_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,191}")
_ARCHIVE = re.compile(
    r"交接|归档|转述|摘录|引用|截图|聊天记录|会话记录|对话记录|历史(?:记录|消息|会话|对话|聊天)|"
    r"(?:聊天|会话|对话)历史|上下文(?:摘要|压缩)|机器消息|工具(?:输出|返回)|系统(?:消息|指令)|"
    r"(?m:^\s*(?:[>{\[]|(?:用户|系统|开发者|助手|助理|user|system|developer|assistant|tool|agent|"
    r"message type|task name|sender|payload)\s*:))|"
    r"</?[\w:-]+[\s/>]|\x60{3}|agents\.md|codex://|\[sa\d+:|"
    r"\b(?:session assistant|handoff|hand-off|archives?|archived|transcript|conversation history|"
    r"chat history|machine.generated|tool (?:output|result)|system (?:message|prompt))\b"
)
_OPT_OUT = re.compile(
    r"无痕|不留痕|隐身模式|隐私模式|(?:关闭|禁用|停用|暂停|跳过|屏蔽).{0,10}(?:偏好|学习|记忆)|"
    r"(?:别|不|勿|禁止|无需|不要|拒绝)[^,。.!;?\n]{0,18}(?:记录|记住|记下|记得|记入|记到|记在|记为|记忆|"
    r"[记存](?:了|吧|啊|下|进|到|为|$|[\s,。.!;?])|存储|保存|留存|保留|学习|提取|收集|存入|写入|偏好)|"
    r"\b(?:incognito|off[ -]the[ -]record|private mode|no (?:memory|tracking|logging)|"
    r"(?:do not|don['’]t|never|stop|disable|skip) (?:ever )?(?:sav|stor|learn|log|record|retain|remember)\w*|"
    r"(?:disable|ignore|skip|do not use|don['’]t use) (?:my |personal )?(?:preferences|memory))\b"
)
_PRIVATE = re.compile(
    r"隐私|私密|保密|秘密|机密|敏感|个人信息|密码|口令|令牌|密钥|秘钥|凭据|证件|身份证|账号|帐号|银行|"
    r"电话|住址|家庭地址|收货地址|住在|姓名|我叫|生日|邮箱|验证码|健康|病史|疾病|用药|宗教|政治|性取向|收入|工资|"
    r"(?:手机号|身份证号)|\d{11}|[\w.+-]{1,64}@[\w.-]{1,120}\.[a-z]+|"
    r"https?://[^/\s]+@|[?&](?:key|sig|signature|auth|token|secret|access_token)=|"
    r"(?<![a-z])(?:sk-|ghp_|(?:private|privacy|confidential|secrets?|passwords?|passcode|credentials?|"
    r"tokens?|keys?\s*[:=]\s*['\"]|api[_-]?keys?|cookies?|phone|bank|salary|ssn|medical|diagnosis|religion|"
    r"political|my name|bearer)(?![a-z]))"
)
_TECHNICAL = re.compile(r'@|https?://|[a-z]:[\\/]|[\\/][\w.-]+[\\/]|地址|\baddress\b|\x60|'
                        r'(?m:^\s*(?:from |import |def |class |function |const |let |select |#.?include\b))')
_CANCEL = re.compile(
    r"(?:请|麻烦)?(?:取消|撤销|撤回|收回|作废|忘掉|忘记)(?:我)?(?:刚才|刚刚|上(?:一)?条|前(?:一)?条)?"
    r"(?:说|发|提)?(?:的)?(?:那|这)?(?:一)?(?:条|个|句)?(?:话|消息|指令|偏好|要求|请求|设置)?|"
    r"(?:刚才|刚刚|上(?:一)?条)(?:说|发|提)?(?:的)?(?:要求|请求|指令|偏好)?(?:作废|不算了?|取消)|"
    r"(?:please )?(?:cancel|undo|retract|withdraw|forget|disregard)"
    r"(?: that| what i just said| (?:my |the )?(?:last |previous )?(?:message|request|instruction|preference))?"
)
_REPORTED = re.compile(
    r"示例|范例|例句|原话|原文|转发|台词|写道|写着|别人|同学|老师|同事|朋友|客户|家人|父母|老板|领导|"
    r"(?:说|建议|告诉我|让我|表示|提到|要求)(?:以后|今后|默认|每次)|"
    r"(?:^|[,。;!\n])[^\s我,。;!]{1,12}(?:希望|喜欢|偏好|认为|建议|要求)[你我]?(?:以后|今后|每次|默认)|"
    r"\b(?:said|says|wrote|asked|asks|wants|prefers|likes|requires|suggests|quoted?|example)\b"
)


def _candidates(prompt, text, diagnostics):
    if _REPORTED.search(text) or not detect.safe_prompt(prompt):
        return []
    rows = detect.scan(prompt)
    if rows or len(prompt) > 120:
        return rows
    if not semantic.available():
        if diagnostics is not None and settings.RUNTIME.is_file():
            try:
                if json.loads(settings.RUNTIME.read_bytes()).get('semanticEnabled') is True:
                    diagnostics.append('model_error')
            except (ValueError, AttributeError, OSError):
                diagnostics.append('runtime_error')
        return []
    try:
        return semantic.infer(prompt)
    except Exception:
        # A missing or damaged offline model must not disable existing preferences.
        if diagnostics is not None:
            diagnostics.append('model_error')
        return []


def classify(prompt, *, diagnostics=None):
    """Decide eligibility for recall separately from eligibility for learning."""
    if not isinstance(prompt, str) or not prompt:
        return 'ignore', []
    # Respect opt-outs at the end of a long follow-up, even when that follow-up
    # is too long to contribute evidence. Match the live bridge's size limit.
    if len(prompt) > 65536 or len(prompt.encode('utf8')) > 65536:
        return 'skip', []
    text = unicodedata.normalize('NFKC', prompt).strip().casefold().replace('\r\n', '\n')
    # Fenced samples are never learned. Look for voice and privacy controls
    # in the surrounding request, not in the code's comments or string literals.
    prose = '\n'.join(text.split('\x60\x60\x60')[::2]).strip()
    archive, optout = _ARCHIVE.search(prose), _OPT_OUT.search(prose)
    if optout and (not archive or optout.start() < archive.start()):
        return 'skip', []
    if (not prose or archive or _PRIVATE.search(text)
            or (re.search(r'\d{7}|[a-z0-9_-]{24}', text) and not _TECHNICAL.search(text))
            or re.search(r'(?<![a-z])key\s*[:=]\s*[a-z0-9_\-]{5,}', text)
            or any(unicodedata.category(c).startswith('C') and c not in '\n\t' for c in text)):
        if diagnostics is not None:
            diagnostics.append('archive' if archive else 'protected')
        return 'ignore', []
    head, *tail = re.split(r'[,.。;!\n]+', prose, maxsplit=1)
    disposition = 'ok'
    if _CANCEL.fullmatch(head.strip()):
        if not tail or not tail[0].strip():
            return 'skip', []
        if prose != text or len(prompt) > 400 or text.count('\n') > 3:
            return 'skip', []
        prompt = text = tail[0].strip()
        disposition = 'replace'
    if len(prompt) > 400 or text.count('\n') > 3:
        return 'read_only', []
    if _TECHNICAL.search(text):
        canonical = '' if _REPORTED.search(text) else detect.technical_prompt(prompt)
        if not canonical:
            return 'replace' if disposition == 'replace' else 'read_only', []
        # A closed vocabulary is the sole exception to the technical text rule.
        return disposition, detect.scan(canonical)
    return disposition, _candidates(prompt, text, diagnostics)


def handle(event):
    if not isinstance(event, dict) or event.get('harness') != 'dsh' or event.get('origin') != 'user':
        return {}
    name = event.get('event')
    fields = {'event', 'harness', 'origin', 'cwd', 'session_id', 'turn_id'}
    if name == 'prompt':
        fields.add('prompt')
    if name not in ('prompt', 'stop') or set(event) != fields:
        return {}
    session, turn = event['session_id'], event['turn_id']
    if not all(isinstance(x, str) and _ID.fullmatch(x) for x in (session, turn)):
        return {}
    started = time.monotonic()
    project = workspace.project_key(event['cwd'])
    if not project:
        activity.record(name, 'not_eligible', started)
        return {}
    # A stop from a different workspace must not commit an open observation.
    raw_session = session
    session = prefs._key('dsh', project, session)
    try:
        if prefs.learning_enabled():
            return _handle_facts(event, raw_session, turn, project, started)
        if not prefs.enabled():
            activity.record(name, 'paused', started)
            return {}
        if name == 'stop':
            outcomes = []
            pending = prefs.finish(session, turn, outcomes=outcomes)
            reason = next((k for k in ('active', 'candidate', 'unchanged', 'no_stage', 'skipped')
                           if k in outcomes), 'no_match')
            # A skipped input already has a reason. Avoid replacing it with an
            # unrelated empty stop or a replay of the same completion.
            if reason not in ('no_stage', 'skipped'):
                activity.record(name, reason, started)
            if pending:
                prefs.sync()
            return {}
        diagnostics = []
        disposition, rows = classify(event['prompt'], diagnostics=diagnostics)
        if disposition == 'ignore':
            activity.record(name, diagnostics[0] if diagnostics else 'protected', started)
            return {}
        if disposition == 'skip':
            prefs.stage(session, turn, '', [], skip=True)
            activity.record(name, 'skipped', started)
            return {}
        if disposition == 'replace' and not prefs.stage(session, turn, '', [], cancel=True):
            activity.record(name, 'skipped', started)
            return {}
        if not prefs.stage(session, turn, project, rows):
            activity.record(name, 'skipped', started)
            return {}
        context = prefs.context(event['prompt'])
        if disposition == 'read_only':
            reason = 'read_applied' if context else 'read_only'
        else:
            reason = 'staged' if rows else 'applied' if context else 'checked'
        activity.record(name, diagnostics[0] if diagnostics else reason, started)
        return {'context': context} if context else {}
    except (sqlite3.Error, OSError, ValueError):
        activity.record(name, 'database_error', started)
        raise
    except Exception:
        activity.record(name, 'bridge_error', started)
        raise


def _handle_facts(event, session, turn, project, started):
    from . import facts, learning, llm, service
    if event['event'] == 'stop':
        facts.control_turn(session, turn, stop=True)
        learning.finish_turn(session, turn)
        if prefs.enabled():
            service.start()
        activity.record('stop', 'llm_queued' if prefs.enabled() else 'paused', started)
        return {}
    prompt = event['prompt']
    if not isinstance(prompt,str) or len(prompt.encode('utf8'))>65536:
        return {}
    if llm._ENVELOPE.search(prompt):
        activity.record('prompt','archive',started)
        return {}
    facts.control_turn(session,turn)
    if llm._OPT_OUT.search(prompt):
        facts.control_turn(session,turn,private=True)
        learning.finish_turn(session,turn,completed=False)
        activity.record('prompt','skipped',started)
        return {}
    if not prefs.enabled():
        activity.record('prompt','paused',started)
        return {}
    # Ordinary inputs are learned through project facts. Explicit corrections
    # retain the immediate user-source route used by the Codex implementation.
    queued = False
    if re.search(r'更正|纠正|撤回|撤销|改主意|不再|改成|改为|改用|取消.{0,15}偏好|(?i:no longer|retract|withdraw|correction)',prompt):
        queued = bool(learning.enqueue(session,turn,project,prompt,time.time(),source='control'))
    service.start()
    context=prefs.context(prompt)
    activity.record('prompt','llm_queued' if queued else 'applied' if context else 'checked',started)
    return {'context':context} if context else {}


def main():
    result = {}
    if sys.argv[1:] == ['dsh']:
        try:
            data = sys.stdin.buffer.read(256 * 1024 + 1)
            if len(data) <= 256 * 1024:
                result = handle(json.loads(data))
        except Exception:
            # Never relay request bodies, tracebacks or local paths to DSH.
            return
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
