"""Codex stdin hook for personal preferences. Only user prompts can add evidence."""

import json
from pathlib import Path
import re
import sys
import unicodedata

if __package__:
    from . import detect, project, semantic
else:
    # -I excludes the script directory. Never search the user's project for code.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import detect, project, semantic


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
_SENSITIVE = re.compile(
    r"隐私|私密|保密|秘密|机密|敏感|个人信息|密码|口令|令牌|密钥|秘钥|凭据|证件|身份证|账号|帐号|银行|"
    r"电话|手机|住址|地址|住在|姓名|名字|我叫|生日|邮箱|验证码|健康|病史|诊断|疾病|用药|宗教|政治|性取向|收入|工资|"
    r"@|https?://|[a-z]:[\\/]|\d{7}|[a-z0-9_-]{24}|"
    r"(?<![a-z])(?:sk-|ghp_|(?:private|privacy|confidential|secrets?|passwords?|passcode|credentials?|"
    r"tokens?|keys?|api[_-]?keys?|cookies?|address|phone|bank|salary|ssn|medical|diagnosis|religion|"
    r"political|my name|bearer)(?![a-z]))"
)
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


def _candidates(prompt, text):
    if _REPORTED.search(text) or not detect.safe_prompt(prompt):
        # Only a complete first-person delivery rule can match here. Keep
        # all action requests out of the general and semantic classifiers.
        return detect.github_delivery(prompt)
    rows = detect.scan(prompt)
    if rows or len(prompt) > 120:
        return rows
    try:
        return semantic.infer(prompt)
    except Exception:
        # A missing or damaged offline model must not disable existing preferences.
        return []


def _codex_event(event):
    # Reject contradictory metadata before checking the local Codex registry.
    for key in ('host', 'harness', 'client', 'source', 'agent', 'originator'):
        if key in event:
            accepted = ('codex', 'user') if key == 'source' else ('codex',)
            if event[key] not in accepted:
                return False
    if any(event.get(k, 'user') != 'user' for k in ('role', 'user_role', 'sender_role', 'userRole', 'senderRole')):
        return False
    if (any(event.get(k) not in (None, 'user', 'agent_created_thread') for k in ('thread_source', 'threadSource'))
            or any(event.get(k) not in (None, 'user') for k in ('turn_trigger', 'turnTrigger'))):
        return False
    return not any(event.get(k) for k in (
        'is_subagent', 'subagent_id', 'agent_id', 'agent_type', 'agent_role',
        'is_agent', 'is_automation', 'is_synthetic', 'is_replay', 'parent_thread_id',
        'attached_thread_parent_id', 'parent_turn_id', 'agent_path', 'agent_nickname',
        'isSubagent', 'subagentId', 'agentId', 'agentType', 'agentRole', 'isAgent',
        'isAutomation', 'isSynthetic', 'isReplay', 'parentThreadId', 'attachedThreadParentId',
        'parentTurnId', 'agentPath', 'agentNickname'))


def handle(event, prefs):
    if not isinstance(event, dict) or not _codex_event(event):
        return
    name = event.get("hook_event_name")
    if name not in ("UserPromptSubmit", "Stop"):
        return
    session, turn = event.get("session_id"), event.get("turn_id")
    if not all(isinstance(v, str) and _ID.fullmatch(v) for v in (session, turn)):
        return
    if not project.is_user_thread(session, event.get('transcript_path')):
        return
    if name == "Stop":
        # Never read the assistant's answer, transcript contents or workspace.
        if prefs.enabled() and prefs.finish(session, turn):
            prefs.sync()
        return

    prompt = event.get("prompt")
    if not isinstance(prompt, str) or not prompt:
        return
    # Respect a direct opt-out even before a long attachment. Never act on one
    # quoted inside an archive or classify a truncated prompt as a preference.
    text = unicodedata.normalize("NFKC", prompt[:400]).strip().casefold().replace("\r\n", "\n")
    archive, opt_out = _ARCHIVE.search(text), _OPT_OUT.search(text)
    if opt_out and (not archive or opt_out.start() < archive.start()):
        if prefs.enabled():
            prefs.stage(session, turn, "", [], skip=True)
        return
    if (not text or len(prompt) > 400 or archive or text.count("\n") > 3 or _SENSITIVE.search(text)
            or any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in text)
            or not prefs.enabled()):
        return
    head, *tail = re.split(r"[,.。;!\n]+", text, maxsplit=1)
    if _CANCEL.fullmatch(head.strip()):
        if not prefs.stage(session, turn, "", [], cancel=True) or not tail or not tail[0].strip():
            return
        prompt = text = tail[0].strip()

    # Check a prior opt-out before either classifier sees a follow-up prompt.
    if not prefs.stage(session, turn, "", []):
        return
    rows = _candidates(prompt, text)
    if rows:
        try:
            key = project.key(event.get("cwd"))
        except ValueError:
            key = None  # An unidentified project cannot supply evidence.
        if key and not prefs.stage(session, turn, key, rows):
            return
    context = prefs.context(prompt)
    if context:
        return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": context}}


def main():
    if sys.argv[1:] != ['codex']:
        return
    try:
        if __package__:
            from . import prefs
        else:
            import prefs
        data = sys.stdin.buffer.read(8 * 1024 * 1024 + 1)
        if len(data) <= 8 * 1024 * 1024:
            output = handle(json.loads(data), prefs)
            if output:
                print(json.dumps(output, ensure_ascii=False))
    except Exception:
        # A hook failure must not block Codex or echo prompts, IDs or exceptions.
        return


if __name__ == "__main__":
    main()
