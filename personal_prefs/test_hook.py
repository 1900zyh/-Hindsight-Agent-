"""Synthetic stdin events. No real store, project resolver, model or bank."""

import io
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, call, patch

if __package__:
    from . import hook
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import hook


SUBMIT = dict(hook_event_name="UserPromptSubmit", session_id="s-1", turn_id="t-1", cwd="synthetic")
STOP = dict(hook_event_name="Stop", session_id="s-1", turn_id="t-1")
CONTEXT = "优先用纯文本交付。"
OUTPUT = {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": CONTEXT}}
BRIEF = "以后回答简短一些，附加描述蓝色小船"
IMPLICIT = "我更想先听结论，铺垫太多读起来累"
CHECK = call("s-1", "t-1", "", [])


class HookTests(unittest.TestCase):
    def setUp(self):
        self.store = Mock(spec=["enabled", "stage", "context", "finish", "sync"])
        self.store.enabled.return_value = self.store.stage.return_value = True
        self.store.context.return_value = CONTEXT
        self.store.finish.return_value = False
        self.log = self.enterContext(patch.object(hook, 'activity'))
        self.project = self.enterContext(patch.object(hook, "project"))
        self.project.is_user_thread.return_value = True
        self.project.key.return_value = "a" * 64
        self.model = self.enterContext(patch.object(hook, "semantic"))
        self.model.infer.return_value = []
        self.enterContext(patch("socket.socket", side_effect=AssertionError("network disabled")))

    def send(self, prompt, **overrides):
        return hook.handle({**SUBMIT, "prompt": prompt, **overrides}, self.store)

    def test_only_templates_are_staged_and_rules_take_precedence(self):
        self.assertEqual(self.send(BRIEF), OUTPUT)
        rows = hook.detect.scan(BRIEF)
        self.assertEqual([r["stance"] for r in rows], ["brief"])
        self.assertNotIn("蓝色小船", repr(rows))
        self.assertEqual(self.store.stage.call_args_list, [CHECK, call("s-1", "t-1", "a" * 64, rows)])
        self.project.key.assert_called_once_with("synthetic")
        self.model.infer.assert_not_called()
        self.store.finish.assert_not_called()
        self.store.sync.assert_not_called()

    def test_github_workflow_uses_only_a_fixed_template_and_never_a_model_guess(self):
        prompt = '我要求以后每个项目完成后自动推送到 GitHub。'
        self.assertEqual(self.send(prompt), OUTPUT)
        rows = self.store.stage.call_args.args[-1]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['text'], hook.detect.TEMPLATES['github_delivery', 'auto'])
        self.assertNotIn('我要求', rows[0]['text'])
        self.assertTrue(rows[0]['explicit'])
        for unsafe in ('客户要求以后每个项目完成后自动推送到 GitHub。',
                       '请把这个项目上传到 GitHub', '我希望以后每个项目完成后推送到 GitHub 并部署'):
            self.send(unsafe)
            self.assertEqual(self.store.stage.call_args, CHECK)
        self.model.infer.assert_not_called()
        self.store.sync.assert_not_called()

    def test_model_only_on_short_safe_unmatched_text(self):
        suggestion = hook.detect.scan("我喜欢回答简洁")
        self.model.infer.return_value = suggestion
        self.assertEqual(self.send(IMPLICIT), OUTPUT)
        self.model.infer.assert_called_once_with(IMPLICIT)
        self.assertEqual(self.store.stage.call_args, call("s-1", "t-1", "a" * 64, suggestion))
        self.model.infer.side_effect = RuntimeError("unavailable")
        self.assertEqual(self.send(IMPLICIT), OUTPUT)
        self.assertEqual(self.send(IMPLICIT + "啊" * 120), OUTPUT)
        self.assertEqual(self.model.infer.call_count, 2)
        self.assertEqual(self.project.key.call_count, 1)

    def test_regular_questions_and_temporary_requests_are_read_only(self):
        for prompt in ("这个词是什么意思？", "这一次用中文回答", "请临时详细解释", "今天只用英文回复",
                       "我喜欢哪一种文风？", "For this task please reply in English."):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.send(prompt), OUTPUT)
                self.assertEqual(self.store.stage.call_args, CHECK)
                self.store.context.assert_called_with(prompt)
        self.project.key.assert_not_called()
        self.model.infer.assert_not_called()

    def test_relayed_text_is_not_an_observation(self):
        for prompt in ("同学建议以后用英文回答", "小明希望以后默认用英文回答", "例句是以后回答简短些",
                       "Alice prefers that you always reply in Chinese.",
                       "“我喜欢简短的回复”", "如果以后默认用中文回答就好了"):
            self.send(prompt)
        self.model.infer.assert_not_called()
        self.project.key.assert_not_called()

    def test_skip_archives_and_machine_messages(self):
        for prompt in (None, 5, [BRIEF], "", "   ", "文" * 32001, BRIEF + "\x00", "[SA2:abc] " + BRIEF,
                       "<codex_delegation>" + BRIEF, "Session Assistant v2 · 任务交接 / Handoff",
                       "归档消息 " + BRIEF, "对话历史 " + BRIEF, "对话记录：本轮不记", "# AGENTS.md instructions\n" + BRIEF,
                       "助手：" + BRIEF, "TOOL: " + BRIEF, "<subagent_notification>" + BRIEF,
                       "\x60\x60\x60\n" + BRIEF, "Message Type: NEW_TASK\nPayload: " + BRIEF):
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.send(prompt))
        for metadata in (dict(role="system"), dict(role="assistant"), dict(source="agent"),
                         dict(subagent_id="other"), dict(is_automation=True), dict(is_replay=True)):
            self.assertIsNone(self.send(BRIEF, **metadata))
        self.store.enabled.assert_not_called()
        self.store.stage.assert_not_called()
        self.store.context.assert_not_called()
        self.model.infer.assert_not_called()
        self.project.key.assert_not_called()

    def test_long_task_can_use_defaults_but_is_not_an_observation(self):
        long_prompt = '请优化布局。' + '交互说明。' * 150 + '以后只适配移动端。'
        self.assertEqual(self.send(long_prompt), OUTPUT)
        self.assertEqual(self.store.stage.call_args_list, [CHECK])
        self.store.context.assert_called_once_with(long_prompt)
        self.model.infer.assert_not_called()
        self.assertIsNone(self.send(long_prompt + '本轮不记。'))
        self.assertEqual(self.store.stage.call_args, call('s-1', 't-1', '', [], skip=True))
        self.assertIsNone(self.send(long_prompt + '以下为对话记录。'))
        self.store.context.assert_called_once()

    def test_subject_words_do_not_disable_personal_preferences(self):
        for subject in ('手机端布局', '健康', '密码管理', '隐私设置', '姓名排序', '邮箱验证', '银行业务', 'API'):
            with self.subTest(subject=subject):
                self.assertEqual(self.send(f'请检查{subject}。'), OUTPUT)
                self.assertEqual(self.store.stage.call_args, CHECK)
        for private_value in ('user@example.invalid', 'api_key=synthetic-test-value-1', '我的密码是样例。'):
            self.assertEqual(self.send(private_value), OUTPUT)
            self.assertEqual(self.store.stage.call_args, CHECK)
        self.model.infer.assert_not_called()

    def test_mixed_fields_leave_only_the_preference(self):
        for extra in ('手机号：000 0000 0000', '邮箱是demo@example.invalid',
                      '姓名为测试对象', '我叫蓝 天', 'API key: sample-value'):
            for prompt in (extra + '。今后只做桌面版。', '今后只做桌面版，' + extra):
                with self.subTest(prompt=prompt):
                    self.assertEqual(self.send(prompt), OUTPUT)
                    rows = self.store.stage.call_args.args[-1]
                    self.assertEqual(rows, hook.detect.scan('今后只做桌面版。'))
                    self.assertNotIn(extra, repr(rows))
        self.model.infer.assert_not_called()

    def test_topic_is_distinct_from_an_opt_out(self):
        for prompt in ('浏览器的隐私模式是什么？', '隐私模式是什么？', '无痕浏览怎么用？',
                       '我需要保密设置', '请介绍隐私控制功能。'):
            self.assertEqual(self.send(prompt), OUTPUT)
            self.assertEqual(self.store.stage.call_args, CHECK)
        for prompt in ('隐私模式', '本轮无痕处理', '请保密', '进入无痕模式',
                       '我希望使用隐私模式。以后回答简短。', '现在进入隐私模式。以后回复详细。',
                       '我要使用无痕模式。以后用中文回答。'):
            self.assertIsNone(self.send(prompt))
            self.assertEqual(self.store.stage.call_args, call('s-1', 't-1', '', [], skip=True))

    def test_attachment_envelope_only_uses_the_users_request(self):
        header = ('# Files mentioned by the user:\n## fake file\n今后只设计移动版。\n' + 'x' * 500
                  + '\n## My request:\n')
        self.assertEqual(self.send(header + '以后默认只开发桌面端。'), OUTPUT)
        self.assertEqual(self.store.stage.call_args.args[-1], hook.detect.scan('以后默认只开发桌面端。'))
        self.assertIsNone(self.send(header + header + BRIEF))
        self.assertIsNone(self.send(header + '本轮不要记。'))
        self.assertEqual(self.store.stage.call_args, call('s-1', 't-1', '', [], skip=True))

    def test_separate_defaults_do_not_undo_a_later_correction(self):
        for prompt, stance in (('以后用中文回答，改用英文。', 'en'), ('以后回答详细，改成简短。', 'brief'),
                               ('以后只做桌面端，改成只做移动端', 'mobile'),
                               ('请检查邮箱设置。今后只做桌面版。', 'desktop'),
                               ('今后不要帮我做移动端，除非我明确要求。', 'desktop')):
            self.send(prompt)
            actual, = self.store.stage.call_args.args[-1]
            self.assertEqual(actual['stance'], stance, prompt)
        self.send('以后只做桌面版。以后回复简短。')
        self.assertEqual({r['stance'] for r in self.store.stage.call_args.args[-1]}, {'desktop', 'brief'})
        for tail in ('可以吗？', '仅今天有效。', '待我确认。', '仅限这个项目。', '如果方便的话。'):
            self.send('以后回答附上流程图，' + tail)
            self.assertEqual(self.store.stage.call_args, CHECK, tail)
        self.send('以后只做桌面版，只做移动端。')
        self.assertEqual(self.store.stage.call_args, CHECK)

    def test_removing_data_fields_preserves_corrections_and_scopes(self):
        for prompt in ('今后写报告，默认用表格。', '今后写报告，默认用表格。手机号是00000000000。',
                       '姓名是测试。今后写报告，默认用表格。'):
            self.send(prompt)
            row, = self.store.stage.call_args.args[-1]
            self.assertEqual((row['scope'], row['stance']), ('报告', 'table'))
        self.send('以后默认不开发手机端，改成只开发手机端。姓名是测试。')
        platform, = self.store.stage.call_args.args[-1]
        self.assertEqual(platform['stance'], 'mobile')
        self.send('以后用英文回答，改用中文。手机号是00000000000。')
        language, = self.store.stage.call_args.args[-1]
        self.assertEqual(language['stance'], 'zh')
        self.send('默认只做电脑端。今后写报告，默认用表格。')
        self.assertCountEqual([(r['scope'], r['stance']) for r in self.store.stage.call_args.args[-1]],
                              [('通用', 'desktop'), ('报告', 'table')])

    def test_opt_out_and_followups_stop_before_classification(self):
        for prompt in ("无痕", "本轮不记", "请保密", "这是保密内容", "别存了", "请不要保存", "请别把这句话记下来", "我喜欢简洁回答，请勿记录",
                       "不要保存这轮聊天记录", "无痕，后面是附件\n" + "文" * 800,
                       "请勿学习我的偏好", "不要使用个人偏好", "Off the record", "Don't remember this."):
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.send(prompt))
                self.assertEqual(self.store.stage.call_args, call("s-1", "t-1", "", [], skip=True))
        self.store.stage.return_value = False
        for prompt in (BRIEF, IMPLICIT, "请写一封邮件"):
            self.assertIsNone(self.send(prompt))
        self.store.context.assert_not_called()
        self.project.key.assert_not_called()
        self.model.infer.assert_not_called()

    def test_cancel_only_discards_pending_observations(self):
        for prompt in ("取消刚才的要求", "请撤销上一条。", "撤回我刚才说的话", "刚才的要求作废！",
                       "Cancel my last request.", "Undo that."):
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.send(prompt))
                self.assertEqual(self.store.stage.call_args, call("s-1", "t-1", "", [], cancel=True))
        self.store.context.assert_not_called()
        self.assertEqual(self.send("取消会议需要哪些手续？"), OUTPUT)
        self.assertEqual(self.store.stage.call_args, CHECK)

    def test_cancel_and_replace_in_one_message(self):
        replacement = "以后默认用英文回答"
        self.assertEqual(self.send("撤回刚才的指令，" + replacement), OUTPUT)
        self.assertEqual(self.store.stage.call_args_list, [
            call("s-1", "t-1", "", [], cancel=True), CHECK,
            call("s-1", "t-1", "a" * 64, hook.detect.scan(replacement)),
        ])
        self.store.context.assert_called_once_with(replacement)

    def test_no_identifier_no_inference_and_no_context(self):
        for value in (None, "", "\n", "a/b", "a" * 500, 2, []):
            self.assertIsNone(self.send(BRIEF, session_id=value))
            self.assertIsNone(self.send(BRIEF, turn_id=value))
        for event in (None, {}, [], {**SUBMIT, "hook_event_name": "PreToolUse", "prompt": BRIEF}):
            self.assertIsNone(hook.handle(event, self.store))
        self.store.enabled.assert_not_called()

    def test_disabled_and_empty_context(self):
        self.store.enabled.return_value = False
        self.assertIsNone(self.send(BRIEF))
        self.assertIsNone(hook.handle(STOP, self.store))
        self.store.stage.assert_not_called()
        self.store.finish.assert_not_called()
        self.store.context.assert_not_called()
        self.store.enabled.return_value = True
        self.store.context.return_value = ""
        self.assertIsNone(self.send("帮我解释一下云是怎样形成的。"))

    def test_unknown_project_never_manufactures_evidence(self):
        self.project.key.side_effect = ValueError
        self.assertEqual(self.send(BRIEF, cwd=None), OUTPUT)
        self.assertEqual(self.store.stage.call_args_list, [CHECK])

    def test_foreign_host_and_child_events_do_not_read_or_commit(self):
        for fields in (dict(host='dsh'), dict(client='another'), dict(harness='other'),
                       dict(host='codex', source='dsh'), dict(agent='unknown'), dict(originator='dsh'),
                       dict(source='agent'), dict(agent_id='child'), dict(parent_thread_id='root'),
                       dict(role='assistant'), dict(is_replay=True), dict(is_automation=True)):
            self.assertIsNone(self.send(BRIEF, **fields))
            self.assertIsNone(hook.handle(dict(STOP, **fields), self.store))
        self.assertFalse(self.store.mock_calls)
        self.model.infer.assert_not_called()
        self.project.key.assert_not_called()

    def test_flagged_events_rejected_before_registry_or_store(self):
        for fields in (dict(turnTrigger='automation'), dict(turn_trigger='automation'),
                       dict(turn_trigger='user', turnTrigger='automation'),
                       dict(threadSource='automation'), dict(thread_source='automation'),
                       dict(isAutomation=True), dict(isReplay=True), dict(agentId='child'),
                       dict(subagentId='child'), dict(senderRole='assistant'), dict(parentTurnId='parent')):
            with self.subTest(fields=fields):
                self.assertIsNone(self.send(BRIEF, **fields))
                self.assertIsNone(hook.handle(dict(STOP, **fields), self.store))
        self.project.is_user_thread.assert_not_called()
        self.assertFalse(self.store.mock_calls)
        self.model.infer.assert_not_called()

    def test_unknown_thread_cannot_read_or_finish_an_open_turn(self):
        self.project.is_user_thread.return_value = False
        self.assertIsNone(self.send(BRIEF, transcript_path='unknown'))
        self.assertIsNone(hook.handle(dict(STOP, transcript_path='other'), self.store))
        self.assertEqual(self.project.is_user_thread.call_args_list,
                         [call('s-1', 'unknown'), call('s-1', 'other')])
        self.assertFalse(self.store.mock_calls)
        self.model.infer.assert_not_called()

    def test_diagnostics_reject_foreign_sources_and_never_emit_raw_errors(self):
        self.send(BRIEF, host='dsh')
        self.send(BRIEF, agent_role='worker')
        self.log.record.assert_not_called()
        self.model.infer.side_effect = RuntimeError('private-fixture')
        self.assertEqual(self.send(IMPLICIT), OUTPUT)
        self.assertEqual(self.log.record.call_args.args[:2], ('prompt', 'model_error'))
        self.store.context.side_effect = OSError('private-fixture')
        with self.assertRaises(OSError):
            self.send('普通问题。')
        self.assertEqual(self.log.record.call_args.args[:2], ('prompt', 'database_error'))
        self.assertNotIn('private-fixture', repr(self.log.record.mock_calls))
        self.assertNotIn(IMPLICIT, repr(self.log.record.mock_calls))

    def test_fences_never_supply_commands_or_observations(self):
        for marker in ('\x60' * 3, '~' * 3):
            code = marker + '\n本轮不记\n今后只做手机端。\n' + marker
            self.assertIsNone(self.send(code))
            self.assertEqual(self.send('检查代码。\n' + code), OUTPUT)
            self.assertEqual(self.store.stage.call_args, CHECK)
            self.assertEqual(self.log.record.call_args.args[:2], ('prompt', 'read_applied'))
            self.assertIsNone(self.send('本轮不要记。\n' + code))
            self.assertEqual(self.store.stage.call_args, call('s-1', 't-1', '', [], skip=True))
            self.assertEqual(self.log.record.call_args.args[:2], ('prompt', 'skipped'))
        self.project.key.assert_not_called()
        self.model.infer.assert_not_called()

    def test_technical_templates_are_detached_from_literals(self):
        for raw, label in (('今后回复里提到人要 @ 对方', ('mention_style', 'at')),
                           (r'以后终端用 PowerShell，安装路径 D:\Tools\PowerShell', ('terminal_shell', 'powershell')),
                           ('默认 Python 用 pytest，参考文档 https://docs.pytest.org/en/stable/',
                            ('python_test', 'pytest')),
                           ('前端框架默认选用 React', ('frontend_framework', 'react'))):
            self.assertEqual(self.send(raw), OUTPUT)
            row, = self.store.stage.call_args.args[-1]
            self.assertEqual(row['text'], hook.detect.TEMPLATES[label])
            self.assertNotIn(raw, repr(row))
            self.assertEqual(self.log.record.call_args.args[:2], ('prompt', 'staged'))
        self.model.infer.assert_not_called()

    def test_stop_ignores_content(self):
        class StopEvent(dict):
            def get(self, key, default=None):
                if key in ('last_assistant_message', 'prompt', 'cwd'):
                    raise AssertionError("unexpected Stop field")
                return super().get(key, default)

        event = StopEvent(STOP, last_assistant_message=BRIEF, prompt=BRIEF, transcript_path="never-read")
        self.assertIsNone(hook.handle(event, self.store))
        self.store.finish.assert_called_once_with("s-1", "t-1", outcomes=[])
        self.store.sync.assert_not_called()
        self.store.finish.return_value = True
        self.assertIsNone(hook.handle(event, self.store))
        self.store.sync.assert_called_once_with()
        self.store.context.assert_not_called()
        self.store.stage.assert_not_called()
        self.project.key.assert_not_called()
        self.model.infer.assert_not_called()

    def test_standalone_stdin_contract_and_no_error_echo(self):
        def execute(raw, *args):
            modules = dict(prefs=self.store, project=self.project, semantic=self.model, detect=hook.detect,
                           activity=self.log, matching=hook.matching)
            stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")
            stdout, stderr = io.StringIO(), io.StringIO()
            with patch.dict(sys.modules, modules), patch.object(sys, "path", sys.path.copy()), \
                    patch.multiple(sys, argv=[hook.__file__, *args], stdin=stdin, stdout=stdout, stderr=stderr):
                runpy.run_path(hook.__file__, run_name="__main__")
            self.assertEqual(stderr.getvalue(), "")
            return stdout.getvalue()

        raw = json.dumps(dict(SUBMIT, prompt=BRIEF), ensure_ascii=False).encode()
        for args in ((), ('dsh',), ('codex','other'), ('Codex',)):
            self.assertEqual(execute(raw, *args), "")
        self.assertFalse(self.store.mock_calls)
        self.assertEqual(json.loads(execute(raw, 'codex')), OUTPUT)
        self.assertEqual(execute(json.dumps(dict(STOP, last_assistant_message=BRIEF)).encode(), 'codex'), "")
        self.assertEqual(execute(b"\xffinvalid", 'codex'), "")
        self.store.context.side_effect = RuntimeError(BRIEF)
        self.assertEqual(execute(raw, 'codex'), "")


if __name__ == "__main__":
    unittest.main()
