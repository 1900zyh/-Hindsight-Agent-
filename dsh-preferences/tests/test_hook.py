"""Live DSH events with a disposable home, SQLite store and offline classifiers."""

import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dsh_prefs import activity, detect, hook, prefs, semantic, workspace


BRIEF = '以后回答简短一些'
CHINESE = '以后用中文回答'
QUESTION = '为什么会下雨？'
CANCEL = '撤回我刚才的要求'
SESSION, TURN = 'synthetic-session', 'synthetic-turn'


class HookTests(unittest.TestCase):
    def bind(self, mock):
        value = mock.start()
        self.addCleanup(mock.stop)
        return value

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.bind(patch.object(Path, 'home', return_value=self.home))
        self.bind(patch.object(workspace.os, 'environ', {}))
        self.config = self.home / '.hindsight' / 'coding-agent.json'
        self.config.parent.mkdir()
        self.a, self.b, self.c = [self.home / name for name in ('fixture-one', 'fixture-two', 'fixture-three')]
        for folder in (self.a, self.b, self.c):
            (folder / '.git').mkdir(parents=True)
        self.db = self.home / 'isolated.sqlite3'
        self.bind(patch.object(prefs, 'DB', self.db))
        connect = sqlite3.connect

        def local_only(database, *args, **kwargs):
            self.assertEqual(Path(database), self.db)
            return connect(database, *args, **kwargs)

        self.bind(patch.object(sqlite3, 'connect', local_only))
        self.sync = self.bind(patch.object(prefs, 'sync', return_value=0))
        self.available = self.bind(patch.object(semantic, 'available', return_value=False))
        self.infer = self.bind(patch.object(semantic, 'infer', return_value=[]))
        network = self.bind(patch('socket.socket', side_effect=AssertionError('network disabled')))
        self.addCleanup(network.assert_not_called)

    def event(self, prompt=None, *, cwd=None, session=SESSION, turn=TURN):
        event = dict(harness='dsh', origin='user', cwd=str(cwd or self.a), session_id=session, turn_id=turn)
        if prompt is None:
            return dict(event, event='stop')
        return dict(event, event='prompt', prompt=prompt)

    def send(self, prompt=None, **identity):
        return hook.handle(self.event(prompt, **identity))

    def stored(self):
        with prefs._db() as db:
            return '\n'.join(db.iterdump())

    def test_malformed_or_non_user_event_is_rejected_before_workspace_lookup(self):
        event = self.event(BRIEF)
        invalid = [None, [], {}, dict(event, harness='codex'), dict(event, origin='assistant'),
                   dict(event, event='history'), dict(event, extra=True), dict(event, event='stop'),
                   dict(event, session_id=''), dict(event, session_id='a' * 193), dict(event, turn_id=3),
                   dict(event, turn_id='step/1'), {k: v for k, v in event.items() if k != 'prompt'}]
        with patch.object(workspace, 'project_key') as lookup:
            for value in invalid:
                with self.subTest(value=type(value).__name__):
                    self.assertEqual(hook.handle(value), {})
            lookup.assert_not_called()
        self.assertFalse(self.db.exists())
        self.sync.assert_not_called()

    def test_disabled_or_reserved_project_cannot_read_or_stage(self):
        for config in ({'disabled': True}, {'harnesses': {'dsh': {'disabled': True}}},
                       {'paths': {str(self.a): {'disabled': True}}}, {'bankId': 'codex-example'},
                       {'bankId': 'personal-preferences'}, {'bankId': 'personal-preferences-dsh'},
                       {'bankId': 'dsh-demo', 'banks': {'dsh-demo': {'disabled': True}}}):
            with self.subTest(config=config):
                self.config.write_text(json.dumps(config), encoding='utf8')
                self.assertEqual(self.send(BRIEF), {})
                self.assertEqual(self.send(), {})
        self.assertFalse(self.db.exists())
        self.sync.assert_not_called()

    def test_private_or_archived_prompts_get_no_context_or_inference(self):
        prefs.save('仅用于验证上下文隔离', '通用')
        self.available.return_value = True
        before = self.stored()
        examples = [None, '', ' ', 5, ['示例'], '密钥：模拟值，' + BRIEF, '密码 ' + BRIEF,
                    'https://example.invalid?a=1&token=fixture ' + BRIEF, 't@example.invalid ' + BRIEF,
                    '系统消息：' + BRIEF, '用户：' + BRIEF, '工具返回：' + BRIEF,
                    '历史消息：不要记录，' + BRIEF, 'Session Assistant handoff\n' + BRIEF,
                    '> ' + BRIEF, 'assistant: ' + BRIEF, '截图中的要求是' + BRIEF,
                    '<message>' + BRIEF + '</message>', 'a\u200b' + BRIEF, 'https://fixture@localhost/',
                    '会话记录\n' + '甲\n乙\n丙\n丁\n' + BRIEF, '用户：' + '云' * 401]
        for index, value in enumerate(examples):
            with self.subTest(case=index):
                self.assertEqual(hook.classify(value), ('ignore', []))
                self.assertEqual(hook.handle(dict(self.event(BRIEF), prompt=value)), {})
        self.assertEqual(self.stored(), before)
        self.available.assert_not_called()
        self.infer.assert_not_called()
        self.sync.assert_not_called()

    def test_long_or_technical_input_can_recall_but_cannot_teach_from_examples(self):
        prefs.save('仅用于验证已有偏好', '通用', local_only=True)
        self.available.return_value = True
        for index, prompt in enumerate((r'分析 D:\demo\logs 的问题', 'https://example.invalid ' + BRIEF,
                                       '帮我看这个页面 https://example.invalid/a/20260101', '帮我找一下 @demo 的样式',
                                       '检查下面的代码\n\x60\x60\x60js\nconst key = 1;\n\x60\x60\x60',
                                       '云' * 401, '甲\n乙\n丙\n丁\n' + BRIEF,
                                       '请检查这段代码\n\x60\x60\x60python\nprint("' + BRIEF + '")\n\x60\x60\x60')):
            with self.subTest(index=index):
                self.assertEqual(hook.classify(prompt), ('read_only', []))
                self.assertIn('仅用于验证已有偏好', self.send(prompt, turn=str(index))['context'])
                self.assertEqual(activity.recent(1)[0]['reason'], 'read_applied')
                self.send(turn=str(index))
        self.assertEqual(len(prefs.list_items()), 1)
        self.sync.assert_not_called()
        self.infer.assert_not_called()
        log = (self.home / 'activity.jsonl').read_text('utf8')
        for text in ('example.invalid', '已有偏好', 'demo', BRIEF, SESSION, TURN):
            self.assertNotIn(text, log + self.stored().replace('仅用于验证已有偏好', ''))

    def test_python_only_preference_does_not_become_global(self):
        self.send('以后我写 Python 时默认用中文回答')
        self.send()
        self.assertEqual(prefs.list_items()[0]['scope'], 'Python')
        self.assertIn('默认用中文回答', prefs.context('请帮我写一个 Python 脚本'))
        self.assertIn('默认用中文回答', prefs.context('给这个函数写 pytest 测试'))
        self.assertFalse(prefs.context('请润色这篇文章'))

    def test_explicit_technical_preferences_only_use_templates(self):
        prompts = ('以后 Python 测试用 pytest，参考 https://docs.pytest.org/en/stable/',
                   '以后终端用 PowerShell，安装路径 D:/Tools/PowerShell',
                   '以后回复里提到人要 @ 对方', '以后前端开发用 React')
        for number, prompt in enumerate(prompts):
            self.send(prompt, turn=str(number))
            self.send(turn=str(number))
            self.assertEqual(activity.recent(1)[0]['reason'], 'active')
        self.assertEqual({item['topic'] for item in prefs.list_items()},
                         {'python_test', 'terminal_shell', 'mention_style', 'frontend_framework'})
        for literal in ('https://', 'D:/', '@', '参考'):
            self.assertNotIn(literal, self.stored())

    def test_read_only_input_cannot_reopen_skipped_turn_or_learn_fenced_examples(self):
        prefs.save('已有偏好', '通用', local_only=True)
        self.send(BRIEF)
        self.assertEqual(self.send('请看以下代码\n\x60\x60\x60py\npass\n\x60\x60\x60\n这轮不要记录'), {})
        self.assertEqual(self.send(r'看看 D:\demo 的文件'), {})
        self.send()
        self.assertEqual(len(prefs.list_items()), 1)
        self.assertFalse(prefs.pending_count())

    def test_status_reports_real_updates_and_missing_model(self):
        self.send('我喜欢简短回答')
        self.send()
        self.assertEqual(activity.recent(1)[0]['reason'], 'candidate')
        with patch.object(hook.settings, 'RUNTIME', self.home / 'runtime.json'):
            hook.settings.RUNTIME.write_text('{"semanticEnabled":true}', encoding='utf8')
            self.send('我更想直接听要点，铺垫多了看着累', turn='missing')
        self.assertEqual(activity.recent(1)[0]['reason'], 'model_error')
        self.assertEqual(self.send('本轮不记', turn='secret'), {})
        self.send(turn='secret')
        self.assertEqual(activity.recent(1)[0]['reason'], 'skipped')

    def test_reported_requests_never_reach_semantic_model_or_become_preferences(self):
        self.available.return_value = True
        for n, prompt in enumerate(('同事喜欢简短回答', '客户要求以后用中文回答',
                                    'She said always reply in English', '例句：' + BRIEF)):
            self.send(prompt, turn=str(n))
            self.send(turn=str(n))
        self.infer.assert_not_called()
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()

    def test_pause_blocks_recall_learning_and_pending_commit(self):
        prefs.save('验证已有偏好', '通用')
        self.assertIn('验证已有偏好', self.send(BRIEF)['context'])
        prefs.set_enabled(False)
        with patch.object(hook, 'classify') as classify, patch.object(prefs, 'finish') as finish:
            self.assertEqual(self.send(CHINESE, turn='next'), {})
            self.assertEqual(self.send(), {})
            classify.assert_not_called()
            finish.assert_not_called()
        prefs.set_enabled(True)
        self.send()
        self.send(turn='next')
        self.assertEqual([row['text'] for row in prefs.list_items()], ['验证已有偏好'])
        self.sync.assert_not_called()

    def test_duplicate_events_commit_once_and_do_not_persist_raw_input(self):
        prompt = BRIEF + '，春天的样本'
        for _ in range(2):
            self.assertEqual(self.send(prompt), {})
        pending = self.stored()
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()
        self.send()
        self.assertEqual(self.send(CHINESE), {})
        self.send()
        self.sync.assert_called_once_with()
        row, = prefs.list_items()
        self.assertEqual((row['text'], row['status'], row['projects']),
                         (detect.TEMPLATES['response_length', 'brief'], 'active', 1))
        for value in (prompt, '春天的样本', SESSION, TURN, str(self.home), self.a.name):
            self.assertNotIn(value, pending + self.stored())
        context = self.send(QUESTION, cwd=self.b, turn='next')
        self.assertEqual(set(context), {'context'})
        self.assertIn(row['text'], context['context'])
        self.assertNotIn('春天的样本', context['context'])

    def test_stop_requires_same_project_session_and_turn(self):
        self.send(BRIEF)
        self.send(cwd=self.b)
        self.send(session='different')
        self.send(turn='different')
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()
        self.send()
        self.sync.assert_called_once_with()
        self.assertEqual(prefs.list_items()[0]['stance'], 'brief')

    def test_same_turn_in_other_project_is_independent(self):
        self.send(BRIEF)
        self.send(CHINESE, cwd=self.b)
        self.send(CANCEL, cwd=self.b)
        self.send(cwd=self.b)
        self.assertEqual(prefs.list_items(), [])
        self.send()
        self.assertEqual([row['stance'] for row in prefs.list_items()], ['brief'])
        self.sync.assert_called_once_with()

    def test_change_of_bank_between_prompt_and_stop_does_not_commit(self):
        self.send(BRIEF)
        self.config.write_text(json.dumps({'mapPathToBank': {str(self.a): 'dsh-mapped'}}), encoding='utf8')
        self.send()
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()
        self.config.unlink()
        self.send()
        self.assertEqual([row['stance'] for row in prefs.list_items()], ['brief'])
        self.sync.assert_called_once_with()

    def test_project_aliases_count_once_and_three_distinct_projects_promote(self):
        alias = self.a / 'subfolder'
        alias.mkdir()
        for index, cwd in enumerate((self.a, alias, self.b, self.c)):
            turn = f'observation-{index}'
            self.send('我喜欢简短回答', cwd=cwd, turn=turn)
            self.send(cwd=cwd, turn=turn)
            row, = prefs.list_items()
            self.assertEqual(row['projects'], (1, 1, 2, 3)[index])
            if index < 3:
                self.assertEqual(row['status'], 'candidate')
                self.sync.assert_not_called()
        self.assertEqual(row['status'], 'active')
        self.sync.assert_called_once_with()

    def test_skip_or_cancel_clears_this_turn_and_blocks_later_steps(self):
        for n, prompt in enumerate((CANCEL, '不要记录', '不要记录，下面是截图', '请取消刚才的要求。',
                                    'Do not remember this', 'Undo my last request',
                                    '云' * 401 + '，本轮别记录', '云' * 65537)):
            with self.subTest(prompt=prompt):
                self.assertEqual(hook.classify(prompt), ('skip', []))
                self.send(BRIEF, turn=str(n))
                self.assertEqual(self.send(prompt, turn=str(n)), {})
                self.assertEqual(self.send(CHINESE, turn=str(n)), {})
                self.send(turn=str(n))
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()
        self.send(CHINESE, turn='next')
        self.send(turn='next')
        self.assertEqual([row['stance'] for row in prefs.list_items()], ['zh'])

    def test_cancel_with_replacement_clears_prior_topics_in_same_turn(self):
        replacement = CANCEL + '，' + CHINESE
        self.assertEqual(hook.classify(replacement), ('replace', detect.scan(CHINESE)))
        self.send(BRIEF)
        self.send(replacement)
        self.send(replacement)
        self.assertEqual(prefs.list_items(), [])
        self.send()
        self.send()
        self.assertEqual([row['stance'] for row in prefs.list_items()], ['zh'])
        self.sync.assert_called_once_with()

    def test_replacement_cannot_reopen_a_private_turn_or_expose_context(self):
        prefs.save('已有偏好', '通用')
        self.assertEqual(self.send('不要记录'), {})
        self.assertEqual(self.send(CANCEL + '，' + CHINESE), {})
        self.send()
        self.assertEqual([row['text'] for row in prefs.list_items()], ['已有偏好'])
        self.sync.assert_not_called()

    def test_multiple_steps_contribute_distinct_topics_before_one_stop(self):
        self.send(BRIEF)
        self.send(CHINESE)
        self.assertEqual(prefs.list_items(), [])
        self.send()
        self.assertCountEqual([row['stance'] for row in prefs.list_items()], ['brief', 'zh'])
        self.sync.assert_called_once_with()

    def test_broken_local_model_does_not_suppress_existing_preferences(self):
        prefs.save('保留原有偏好', '通用')
        self.available.return_value = True
        self.infer.side_effect = ValueError('simulated model failure')
        prompt = '我更想直接听要点，铺垫多了看着累'
        self.assertIn('保留原有偏好', self.send(prompt)['context'])
        self.infer.assert_called_once_with(prompt)
        self.assertEqual([row['text'] for row in prefs.list_items()], ['保留原有偏好'])

    def test_cli_rejects_malformed_oversize_or_wrong_client_without_echo(self):
        payload = json.dumps(self.event(BRIEF)).encode()
        # No stdout signals a parse/handler failure to the plugin, preventing
        # a stop event from committing observations from a partial turn.
        for client, data, expected in (('other', payload, '{}\n'), ('dsh', b'not json', ''),
                                       ('dsh', payload + b' ' * 262144, '{}\n'), ('dsh', payload, '')):
            output, errors = io.StringIO(), io.StringIO()
            with patch.object(sys, 'argv', ['hook.py', client]), patch.object(sys, 'stdin') as stream, \
                    patch.object(sys, 'stdout', output), patch.object(sys, 'stderr', errors), \
                    patch.object(hook, 'handle', side_effect=ValueError('private diagnostic')) as handle:
                stream.buffer = io.BytesIO(data)
                hook.main()
                if client == 'dsh' and data == payload:
                    handle.assert_called_once_with(self.event(BRIEF))
                else:
                    handle.assert_not_called()
            self.assertEqual(output.getvalue(), expected)
            self.assertEqual(errors.getvalue(), '')

    def test_cli_success_without_context_still_returns_a_json_object(self):
        output, errors = io.StringIO(), io.StringIO()
        with patch.object(sys, 'argv', ['hook.py', 'dsh']), patch.object(sys, 'stdin') as stream, \
                patch.object(sys, 'stdout', output), patch.object(sys, 'stderr', errors):
            stream.buffer = io.BytesIO(json.dumps(self.event(BRIEF)).encode())
            hook.main()
        self.assertEqual(output.getvalue(), '{}\n')
        self.assertEqual(errors.getvalue(), '')
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
