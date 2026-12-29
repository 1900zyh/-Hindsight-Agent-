"""Codex stdin hook for personal preferences. Only user prompts can add evidence."""

import json
from pathlib import Path
import re
import sqlite3
import sys
import time
import unicodedata

if __package__:
    from . import activity, detect, matching, project, semantic
else:
    # -I excludes the script directory. Never search the user's project for code.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import activity, detect, matching, project, semantic


_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,191}")
_ARCHIVE = re.compile(
    r"交接|归档|转述|摘录|引用|截图(?:显示|上|里|中|内容|如下|文字|[:：])|聊天记录|会话记录|对话记录|历史(?:记录|消息|会话|对话|聊天)|"
    r"(?:聊天|会话|对话)历史|上下文(?:摘要|压缩)|机器消息|工具(?:输出|返回)|系统(?:消息|指令)|"
    r"(?m:^\s*(?:[>{\[]|(?:用户|系统|开发者|助手|助理|user|system|developer|assistant|tool|agent|"
    r"message type|task name|sender|payload)\s*:))|"
    r"</?[\w:-]+[\s/>]|\x60{3}|agents\.md|codex://|\[sa\d+:|"
    r"\b(?:session assistant|handoff|hand-off|archives?|archived|transcript|conversation history|"
    r"chat history|machine.generated|tool (?:output|result)|system (?:message|prompt))\b"
)
_OPT_OUT = re.compile(
    r"(?:^|[,。;!\n])\s*(?:(?:我想|我希望|我要|现在|请你?|这次|这轮|本次|本轮|开启|打开|开|使用|进入|用|全程|保持|切换到|以|给我|帮我)\s*)*"
    r"(?:无痕(?:模式)?|不留痕|隐身模式|隐私模式)(?=$|[\s,。;!]|处理|进行|回答|回复|聊天|运行)|"
    r"(?:关闭|禁用|停用|暂停|跳过|屏蔽).{0,10}(?:偏好|学习|记忆)|"
    r"(?:别|不|勿|禁止|无需|不要|拒绝)[^,。.!;?\n]{0,18}(?:记录|记住|记下|记得|记入|记到|记在|记为|记忆|"
    r"[记存](?:了|吧|啊|下|进|到|为|$|[\s,。.!;?])|存储|保存|留存|保留|学习|提取|收集|存入|写入|偏好)|"
    r"(?:^|[,.;!\n])\s*(?:please\s+)?(?:use\s+)?(?:incognito|private mode)(?=$|[,.;!\n])|"
    r"\b(?:off[ -]the[ -]record|no (?:memory|tracking|logging)|"
    r"(?:do not|don['’]t|never|stop|disable|skip) (?:ever )?(?:sav|stor|learn|log|record|retain|remember)\w*|"
    r"(?:disable|ignore|skip|do not use|don['’]t use) (?:my |personal )?(?:preferences|memory))\b"
)
_PRIVATE_REQUEST = re.compile(r"(?:请|务必|需要|要求|必须|本轮|这次|本次|这轮)(?:你|替我|帮我)?保密(?=$|[。!,\s]|处理)|"
                              r"^保密[。!,\s]*$|这是(?:我的)?(?:个人隐私|私密信息|保密内容)(?=$|[。!,\s])")
_CANCEL = re.compile(
    r"(?:请|麻烦)?(?:取消|撤销|撤回|收回|作废|忘掉|忘记)(?:我)?(?:刚才|刚刚|上(?:一)?条|前(?:一)?条)?"
    r"(?:说|发|提)?(?:的)?(?:那|这)?(?:一)?(?:条|个|句)?(?:话|消息|指令|偏好|要求|请求|设置)?|"
    r"(?:刚才|刚刚|上(?:一)?条)(?:说|发|提)?(?:的)?(?:要求|请求|指令|偏好)?(?:作废|不算了?|取消)|"
    r"(?:please )?(?:cancel|undo|retract|withdraw|forget|disregard)"
    r"(?: that| what i just said| (?:my |the )?(?:last |previous )?(?:message|request|instruction|preference))?"
)
_REPORTED = re.compile(
    r"示例(?!图片|文件|图表|数据|代码)|范例|例句|原话|原文|转发|台词|写道|写着|别人|同学|老师|同事|朋友|客户|家人|父母|老板|领导|"
    r"(?:说|建议|告诉我|让我|表示|提到|(?<!我)要求)(?:以后|今后|默认|每次)|"
    r"(?:^|[,。;!\n])[^\s我,。;!]{1,12}(?:希望|喜欢|偏好|认为|建议|要求)[你我]?(?:以后|今后|每次|默认)|"
    r"\b(?:said|says|wrote|asked|asks|wants|prefers|likes|requires|suggests|quoted?|example)\b"
)


def _classify(prompt, text, diagnostics):
    # Narrow full-sentence technical patterns can safely replace a generic @
    # or an approved reference with a template. Never keep the literal data.
    if not _REPORTED.search(text) and (canonical := detect.technical_prompt(prompt)):
        return detect.scan(canonical)
    if _REPORTED.search(text) or not detect.safe_prompt(prompt):
        # Only complete statements about defaults or limitations are allowed here.
        return (detect.github_delivery(prompt) or detect.platform_preference(prompt)
                or detect.packaging_preference(prompt))
    rows = detect.scan(prompt)
    if rows or len(prompt) > 120:
        return rows
    try:
        if matched := semantic.infer(prompt):
            return matched
        if __package__:
            from . import adaptive
        else:
            import adaptive
        return adaptive.infer(prompt)
    except Exception:
        # A missing or damaged offline model must not disable existing preferences.
        diagnostics.append('model_error')
        return []


# Omit a standalone data field before classification. Presence of a topic
# (even several times) is never a reason to suppress the rest of the request.
_FIELD = re.compile(
    r'(?i)^(?:(?:我的?|my\s+)?(?:手机(?:号(?:码)?)?|电话(?:号码)?|姓名|住址|邮箱|密码|口令|验证码|'
    r'账号|帐号|密钥|秘钥|令牌|身份证号?|地址|api[_ -]?key|password|token|e-?mail|phone|name|address)'
    r'\s*(?:是|为|[:=]|\bis\b)\s*\S[\w.+@/ =:~-]*|我叫[\w ]{1,16}|[\w.+-]+@[\w.-]+|[+\d][\d -]{6,}|'
    r'(?:https?://|[a-z]:[\\/])\S+)$')
_STANDING = re.compile(r'^(?:请(?:你)?|我希望|我要求|请记住[, ]?)?(?:以后|今后|往后|从现在起|每次|默认|所有项目|每个项目)')
_QUOTED = re.compile(r'[“”「」『』\x60"<>]|转述|举例|原话|据说|例子|如下|转发|提到|别人|对方|说过|他人')
_QUALIFIER = re.compile(
    r'要是|除非|否则|例外|除外|除了|如果|但是|仅限|只在|仅在|仅对|不过|前提|仅供|不算|取消|作废|撤回|'
    r'不是|并非|假设|假如|比如|例如|之前|以前|上次|过去|说了|要求是|建议是|仅此|本项目|这个项目|这个软件|'
    r'这次|这轮|本次|本轮|当前项目|临时|暂时|今天|明天|待我|保留意见|可以吗|特殊情况|别的项目|那个项目|'
    r'\b(?:if|unless|except|only|previously)\b')


def _without_fields(text):
    # Preserve commas between a scope and its value and between an instruction
    # and its correction. A data field between two clauses becomes a boundary.
    out = []
    omitted = False
    for match in re.finditer(r'([^,。;!\n]+)([,。;!\n]*)', text):
        part, delimiter = match.groups()
        if _FIELD.fullmatch(part.strip()):
            omitted = True
            continue
        if out and omitted:
            out[-1] = '。'
        out.extend((part, delimiter))
        omitted = False
    return ''.join(out).strip(' ,;。!\n')


def _candidates(prompt, text, diagnostics):
    if _OPT_OUT.search(text) or _PRIVATE_REQUEST.search(text) or _ARCHIVE.search(text):
        return []
    if _QUOTED.search(text):
        return _classify(prompt, text, diagnostics)
    clean = _without_fields(text)
    if not clean:
        return []
    if clean != text.strip(' ,;。!\n'):
        prompt = text = clean
    if re.search(r'除外|例外|仅限|仅当|仅今天|待我|只在|仅在|仅对|前提', text):
        return []
    whole = _classify(prompt, text, diagnostics)
    # Keep questions, corrections, exceptions and restrictive policies intact.
    if (_REPORTED.search(text) or _QUALIFIER.search(text) or not detect.safe_prompt(prompt)
            or re.search(r'更正|纠正|改[成用为回]|换[成用为回]|[?吗呢]|酌情|或许|大概', text)):
        return whole
    parts = [p.strip() for p in re.split(r'[。!\n]+', text) if p.strip()]
    if len(parts) == 1:
        # Multiple directives may share a comma. In that case, recover only
        # missing subjects: never widen a known scope or undo a correction.
        parts = [p.strip() for p in re.split('[,;]', text) if p.strip()]
        if not all(_STANDING.match(p) for p in parts):
            return whole
    if not 1 < len(parts) <= 4:
        return whole
    known = {r['topic'] for r in whole} | {'github_delivery', 'exe_packaging'}
    rows = {(r['topic'], r['scope']): r for r in whole}
    for part in parts:
        if _STANDING.match(part):
            for row in _classify(part, part, diagnostics):
                if row['explicit'] and row['topic'] not in known:
                    rows[row['topic'], row['scope']] = row
    return list(rows.values())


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
    kind = 'stop' if name == 'Stop' else 'prompt'
    started = time.monotonic()
    try:
        return _process(event, prefs, session, turn, name, started)
    except (sqlite3.Error, OSError, ValueError):
        activity.record(kind, 'database_error', started)
        raise
    except Exception:
        activity.record(kind, 'bridge_error', started)
        raise


def _process(event, prefs, session, turn, name, started):
    if getattr(prefs, 'learning_enabled', lambda: False)():
        return _process_llm(event, prefs, session, turn, name, started)
    if name == "Stop":
        _finish_suspended(prefs,session,turn,completed=event.get('stop_reason') not in
                          ('cancelled','interrupted','error','aborted'))
        # Never read the assistant's answer, transcript contents or workspace.
        if not prefs.enabled():
            return
        outcomes = []
        pending = prefs.finish(session, turn, outcomes=outcomes)
        reason = next((value for value in ('active', 'candidate', 'unchanged', 'no_stage', 'skipped')
                       if value in outcomes), 'no_match')
        if reason not in ('no_stage', 'skipped'):
            activity.record('stop', reason, started)
        if pending:
            try:
                prefs.sync()
            except Exception:
                # sync() records its own outcome and retains outstanding changes.
                pass
        return

    prompt = event.get("prompt")
    if not isinstance(prompt, str) or not prompt:
        return
    # A Codex attachment envelope is not an utterance. Only classify the direct
    # request following its fixed delimiter. Never read a referenced file.
    if prompt.lstrip().startswith('# Files mentioned by the user:'):
        envelope = prompt.replace('\r\n','\n')
        delimiter = '\n## My request:\n'
        if envelope.count(delimiter) != 1:
            activity.record('prompt', 'archive', started)
            return
        prompt = envelope.split(delimiter, 1)[1].strip()
    # Respect a direct opt-out even before a long attachment. Never act on one
    # quoted inside an archive or classify a truncated prompt as a preference.
    text = unicodedata.normalize("NFKC", prompt[:32000]).strip().casefold().replace("\r\n", "\n")
    prose = matching.prose(text).strip()
    read_only = prose != text or len(prompt) > 400 or text.count('\n') > 3
    text = prose
    archive = _ARCHIVE.search(text)
    opt_out = _OPT_OUT.search(text) or _PRIVATE_REQUEST.search(text)
    if opt_out and (not archive or opt_out.start() < archive.start()):
        _finish_suspended(prefs,session,turn,completed=False)
        if prefs.enabled():
            prefs.stage(session, turn, "", [], skip=True)
        activity.record('prompt', 'skipped', started)
        return
    if (not text or len(prompt) > 32000 or archive
            or any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in text)):
        activity.record('prompt', 'too_large' if len(prompt) > 32000 else 'archive' if archive else 'protected', started)
        return
    if not prefs.enabled():
        activity.record('prompt', 'paused', started)
        return
    head, *tail = re.split(r"[,.。;!\n]+", text, maxsplit=1)
    if _CANCEL.fullmatch(head.strip()):
        if not prefs.stage(session, turn, "", [], cancel=True) or not tail or not tail[0].strip() or read_only:
            activity.record('prompt', 'skipped', started)
            return
        prompt = text = tail[0].strip()

    # Check a prior opt-out before either classifier sees a follow-up prompt.
    if not prefs.stage(session, turn, "", []):
        activity.record('prompt', 'skipped', started)
        return
    # A lengthy specification can use existing preferences. Do not learn new
    # ones from a fragment or from arbitrary lines of pasted source material.
    diagnostics = []
    rows = [] if read_only else _candidates(prompt, text, diagnostics)
    if rows:
        try:
            key = project.key(event.get("cwd"))
        except ValueError:
            key = None  # An unidentified project cannot supply evidence.
        if not key:
            diagnostics.append('not_eligible')
        elif not prefs.stage(session, turn, key, rows):
            activity.record('prompt', 'skipped', started)
            return
    context = prefs.context(prompt)
    if read_only:
        reason = 'read_applied' if context else 'read_only'
    else:
        reason = 'staged' if rows else 'applied' if context else 'checked'
    activity.record('prompt', diagnostics[0] if diagnostics else reason, started)
    if context:
        return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": context}}


def _finish_suspended(store,session,turn,*,completed):
    # Mode changes must not hide cancellation events from an existing inbox.
    if not hasattr(store,'_db'):
        return
    with store._db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='learning_jobs'").fetchone():
            return
    if __package__:
        from . import facts,learning
    else:
        import facts,learning
    if facts.mode():
        facts.control_turn(session,turn,stop=True,private=not completed)
    learning.finish_turn(session,turn,completed=completed)


def _process_llm(event, store, session, turn, name, started):
    if __package__:
        from . import facts, learning, llm, service
    else:
        import facts, learning, llm, service
    if name == 'Stop':
        completed = event.get('stop_reason') not in ('cancelled', 'interrupted', 'error', 'aborted')
        if facts.mode():
            facts.control_turn(session,turn,stop=True,private=not completed)
        learning.finish_turn(session, turn, completed=completed)
        if store.enabled():
            service.start()
        activity.record('stop', ('llm_queued' if store.enabled() else 'paused') if completed else 'interrupted', started)
        return
    prompt = event.get('prompt')
    if not isinstance(prompt, str) or not prompt:
        return
    if prompt.startswith('# Files mentioned by the user:'):
        marker = '\n## My request:\n'
        if prompt.count(marker) != 1:
            return
        prompt = prompt.split(marker, 1)[1].strip()
    if llm._ENVELOPE.search(prompt):
        activity.record('prompt', 'archive', started)
        return
    fact_mode=facts.mode()
    if fact_mode:
        facts.control_turn(session,turn)
    if llm._OPT_OUT.search(prompt):
        if fact_mode:
            facts.control_turn(session,turn,private=True)
        learning.finish_turn(session, turn, completed=False)
        activity.record('prompt', 'skipped', started)
        return
    if not store.enabled():
        activity.record('prompt','paused',started)
        return
    clean = llm.prepare(prompt)
    queued = False
    correction=bool(re.search(r'更正|纠正|撤回|撤销|改主意|不再|改成|改为|改用|取消.{0,15}偏好|'
                              r'(?i:no longer|retract|withdraw|correction)',prompt))
    if clean and (not fact_mode or correction):
        try:
            key = project.key(event.get('cwd'))
            queued = bool(learning.enqueue(session, turn, key, prompt, time.time(),source='control' if fact_mode else 'hook',
                                           project_name=Path(event['cwd']).name))
        except ValueError:
            activity.record('prompt', 'not_eligible', started)
    service.start()
    context = store.context(prompt)
    activity.record('prompt', 'llm_queued' if queued else 'applied' if context else 'checked', started)
    if context:
        return {'hookSpecificOutput': {'hookEventName': name, 'additionalContext': context}}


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
