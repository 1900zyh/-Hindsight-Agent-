"""Exercise Codex prompt and stop events with synthetic projects and a private test DB."""

import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import hook, prefs
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import hook, prefs


class LearningFlowTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HOME=str(root), USERPROFILE=str(root),
                                     CODEX_HOME=str(root / 'codex'), HINDSIGHT_CONFIG=str(root / 'config')))
        db = root / 'preferences.sqlite3'
        self.enterContext(patch.object(prefs, 'DB', db))
        connect = sqlite3.connect

        def local_only(database, *args, **kwargs):
            self.assertEqual(Path(database), db)
            return connect(database, *args, **kwargs)

        self.enterContext(patch.object(sqlite3, 'connect', local_only))
        for endpoint in ('socket.socket', 'socket.getaddrinfo'):
            network = self.enterContext(patch(endpoint, side_effect=AssertionError('network disabled')))
            self.addCleanup(network.assert_not_called)
        self.enterContext(patch.object(hook.project, 'is_user_thread', return_value=True))
        projects = {name: name * 64 for name in 'abc'}
        self.enterContext(patch.object(hook.project, 'key', side_effect=projects.__getitem__))
        self.sync = self.enterContext(patch.object(prefs, 'sync', return_value=0))
        self.turn = 0

    def submit(self, prompt, project='a'):
        self.turn += 1
        event = dict(session_id=f'chat-{self.turn}', turn_id=f'turn-{self.turn}', cwd=project)
        output = hook.handle(dict(event, hook_event_name='UserPromptSubmit', prompt=prompt), prefs)
        return event, output

    def stop(self, event):
        self.assertIsNone(hook.handle(dict(event, hook_event_name='Stop'), prefs))

    def run_turn(self, prompt, project='a'):
        event, output = self.submit(prompt, project)
        self.stop(event)
        return output

    def single(self, topic, stance, status='active', projects=1):
        items = prefs.list_items()
        self.assertEqual(len(items), 1, items)
        item = items[0]
        self.assertEqual((item['topic'], item['stance'], item['scope']), (topic, stance, '通用'))
        self.assertEqual((item['status'], item['projects']), (status, projects))
        self.assertEqual(item['text'], hook.detect.TEMPLATES[topic, stance])
        self.assertFalse(item['manual'])
        return item

    def test_desktop_default_applies_after_stop_and_corrections_replace_it(self):
        event, output = self.submit('今后默认不开发手机端。')
        self.assertIsNone(output)
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()
        self.stop(event)
        first = self.single('target_platform', 'desktop')
        self.assertIn('电脑端', first['text'])
        self.sync.assert_called_once_with()
        query = '给工具设计一个设置界面。'
        output = self.run_turn(query, 'b')
        self.assertIsNotNone(output)
        self.assertIn(first['text'], output['hookSpecificOutput']['additionalContext'])
        self.assertEqual(prefs.list_items(), [first])
        self.run_turn('往后默认只做电脑端。', 'b')
        desktop = self.single('target_platform', 'desktop', projects=2)
        self.assertEqual(desktop['id'], first['id'])
        previous = desktop
        for prompt, stance in (('更正，以后只开发手机端。', 'mobile'),
                               ('以后默认同时适配电脑端和手机端。', 'both')):
            self.run_turn(prompt, 'c')
            updated = self.single('target_platform', stance)
            self.assertEqual(updated['id'], first['id'])
            context = prefs.context(query)
            self.assertIn(updated['text'], context)
            self.assertNotIn(previous['text'], context)
            self.assertEqual(prefs.pending_count(), 1)
            previous = updated

    def test_three_distinct_projects_merge_brief_answers_across_wordings(self):
        query = '解释海浪的成因。'
        for project, prompt, count in (('a', '请简洁回答。', 1), ('a', '请简洁回答。', 1),
                                       ('b', '麻烦直接告诉我结果。', 2)):
            self.assertIsNone(self.run_turn(prompt, project))
            candidate = self.single('response_length', 'brief', 'candidate', count)
            self.assertEqual(candidate['sync'], 'local')
            self.assertFalse(prefs.context(query))
            self.assertEqual(prefs.pending_count(), 0)
            self.sync.assert_not_called()
        self.assertIsNone(self.run_turn('请不要说太多废话。', 'c'))
        active = self.single('response_length', 'brief', projects=3)
        self.assertEqual(active['id'], candidate['id'])
        self.assertEqual(active['sync'], 'pending')
        self.sync.assert_called_once_with()
        output = self.run_turn(query)
        self.assertIsNotNone(output)
        self.assertIn(active['text'], output['hookSpecificOutput']['additionalContext'])

    def test_stated_writing_habit_is_scoped_and_visual_taste_starts_as_candidate(self):
        self.run_turn('写论文时我喜欢自然一些的措辞。')
        self.sync.assert_called_once_with()
        self.run_turn('我个人不喜欢过分花哨的界面设计。')
        self.assertCountEqual(
            [(i['topic'], i['stance'], i['scope'], i['status']) for i in prefs.list_items()],
            [('writing_style', 'natural', '论文', 'active'),
             ('ui_style', 'minimal', '界面设计', 'candidate')])
        self.assertIn(hook.detect.TEMPLATES['writing_style', 'natural'], prefs.context('请润色论文。'))
        self.assertFalse(prefs.context('请设计界面。'))
        self.run_turn('今后写论文都用自然流畅的表达。')
        self.assertFalse(prefs.context('请设计界面。'))
        self.run_turn('今后界面设计要简洁清爽。')
        natural = hook.detect.TEMPLATES['writing_style', 'natural']
        minimal = hook.detect.TEMPLATES['ui_style', 'minimal']
        paper = prefs.context('请润色论文。')
        design = prefs.context('请设计界面。')
        self.assertIn(natural, paper)
        self.assertNotIn(minimal, paper)
        self.assertIn(minimal, design)
        self.assertNotIn(natural, design)
        self.assertFalse(prefs.context('请润色邮件。'))

    def test_project_only_temporary_and_question_prompts_do_not_add_evidence(self):
        for prompt in ('这个项目以后默认不做手机端。', '这个软件以后都用蓝色主题。',
                       '这个项目用 Python 开发原型。', '这次先别打包程序。',
                       '默认不开发手机端吗？', '你觉得深色界面怎么样呢？'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(self.run_turn(prompt))
                self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()

    def test_phone_number_alone_is_not_a_platform_preference(self):
        self.run_turn('我的手机号是00000000000。')
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()

    def test_explicit_opt_out_discards_both_staged_and_followup_preferences(self):
        event, _ = self.submit('往后用英文回答。')
        for prompt in ('本轮不要记住。', '以后请简洁回答。'):
            self.assertIsNone(hook.handle(dict(event, hook_event_name='UserPromptSubmit', prompt=prompt), prefs))
        self.stop(event)
        self.assertEqual(prefs.list_items(), [])
        self.sync.assert_not_called()
        self.run_turn('往后用中文回答。')
        self.single('response_language', 'zh')

    def test_activity_for_a_real_local_lifecycle_uses_only_canonical_outcomes(self):
        def latest():
            return prefs.activity.recent(limit=1)[0]['reason']

        event, _ = self.submit('我喜欢简短回答')
        self.assertEqual(latest(), 'staged')
        self.stop(event)
        self.assertEqual(latest(), 'candidate')
        self.run_turn('以后用中文回答')
        self.assertEqual(latest(), 'active')
        self.run_turn('解释风的成因。')
        self.assertEqual(latest(), 'no_match')
        self.run_turn('本轮不记。')
        self.assertEqual(latest(), 'skipped')
        self.run_turn('归档消息，今后只做手机端。')
        self.assertEqual(latest(), 'archive')
        prefs.set_enabled(False)
        self.run_turn('下一个问题。')
        self.assertEqual(latest(), 'paused')
        logs = (prefs.DB.parent / 'activity.jsonl').read_text(encoding='utf8')
        for private in ('chat-', 'turn-', 'a' * 64, '简短回答', '用中文', '风的成因', '手机端', str(prefs.DB)):
            self.assertNotIn(private, logs)

    def test_conditional_packaging_requires_explicit_permission(self):
        self.run_turn('今后每个项目未经允许都不能打包。')
        item = self.single('exe_packaging', 'ask')
        self.assertRegex(item['text'], '未经.*(?:允许|同意|许可|确认).*(?:不|禁止).*打包')
        context = prefs.context('检查交付文件。')
        self.assertIn(item['text'], context)
        self.assertIn('偏好不构成操作授权', context)


if __name__ == '__main__':
    unittest.main()
