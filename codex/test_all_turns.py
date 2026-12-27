"""Offline coverage for ordinary turns without preference or progress cues."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_memory as fixture


class AllTurnTests(unittest.TestCase):
    def setUp(self):
        self.hook = h = fixture.HookTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.addCleanup(h.tearDown)

    def test_short_conversation(self):
        self.hook.submit('嗨')
        self.hook.stop('你好')
        self.assertTrue(self.hook.only_note().strip())

    def test_ordinary_question_and_answer(self):
        self.hook.submit('插图放在哪里合适？')
        self.hook.stop('建议放在引言后面。')
        note = self.hook.only_note()
        self.assertIn('插图', note)
        self.assertIn('引言', note)

    def test_steering_messages_share_one_note_even_after_duplicate_stop(self):
        self.hook.submit('请检查页眉。')
        self.hook.submit('还有目录的行距。')
        self.hook.stop('两处都可以缩小一点。')
        self.hook.stop('两处都可以缩小一点。')
        note = self.hook.only_note()
        self.assertIn('页眉', note)
        self.assertIn('目录', note)

    def test_long_turn_still_has_a_bounded_summary(self):
        self.hook.submit('请比较两个方案。' + '还要考虑成本。' * 1000)
        self.hook.stop('蓝色方案比较合适。' + '因为维护起来更简单。' * 2500)
        note = self.hook.only_note()
        self.assertIn('方案', note)
        self.assertLess(len(note), 4000)

    def test_preference_in_short_quotes_is_kept(self):
        self.hook.submit('以后默认使用「深色模式」。')
        self.hook.stop('好的。')
        self.assertIn('深色模式', self.hook.only_note())

    def test_unrelated_edit_does_not_retract_a_preference(self):
        self.hook.submit(fixture.PREFERENCE)
        self.hook.submit('另外把标题改为蓝色。')
        self.hook.stop('好。')
        note = self.hook.only_note()
        self.assertIn('中文', note)
        self.assertIn('蓝色', note)

    def test_unpunctuated_paragraph_preserves_both_ends(self):
        self.hook.submit('核对页眉' + '并检查各页间距' * 700 + '最后校正尾注')
        self.hook.stop('好的。')
        note = self.hook.only_note()
        self.assertIn('页眉', note)
        self.assertIn('尾注', note)
        self.assertLess(len(note), 4000)

    def test_retraction_after_a_long_message(self):
        self.hook.submit(fixture.PREFERENCE)
        self.hook.submit(''.join(f'请检查第{i}页的脚注。' for i in range(50)) + '刚才说错了，撤销上条要求。')
        self.hook.stop('好的。')
        self.assertNotIn('中文', self.hook.only_note())

    def test_machine_handoff_does_not_cancel_human_messages(self):
        self.hook.submit('核对目录。')
        self.hook.submit('<codex_delegation>模拟交接内容</codex_delegation>')
        self.hook.submit('也看下行距。')
        self.hook.stop('好。')
        note = self.hook.only_note()
        self.assertIn('目录', note)
        self.assertIn('行距', note)
        self.assertNotIn('模拟交接内容', str(self.hook.request.call_args_list))

    def test_mixed_outcome_keeps_the_failure(self):
        self.hook.submit('进展如何？')
        self.hook.stop('已更新配置。测试失败。')
        note = self.hook.only_note()
        self.assertIn('更新配置', note)
        self.assertIn('测试失败', note)

    def test_polite_first_request_is_not_repeated_in_details(self):
        self.hook.submit('请检查页眉。页脚使用宋体。行距改为两倍。封面不需要调整。')
        self.hook.stop('好的。')
        note = self.hook.only_note()
        self.assertEqual(note.count('检查页眉'), 1)
        self.assertIn('行距改为两倍', note)

    def test_middle_request_survives_topic_selection(self):
        self.hook.submit('请根据意见检查资料。填写月份。请补充参考文献。提交日期延后一周。')
        self.hook.stop('收到。')
        note = self.hook.only_note()
        self.assertIn('补充参考文献', note)
        self.assertIn('提交日期延后一周', note)

    def test_intermediate_choice_precedes_final_decision(self):
        self.hook.submit('主题配色如何？')
        self.hook.stop('已把项目改为蓝色。开始时尝试改为橙色。因为验证通过，最终改为绿色。')
        note = self.hook.only_note()
        self.assertIn('橙色', note)
        self.assertIn('最终改为绿色', note)
        self.assertLess(note.rindex('橙色'), note.index('最终改为绿色'))

    def test_intermediate_plans_do_not_become_accomplishments(self):
        self.hook.submit('看一下进展。')
        steps = ['已完成调查。', '下一步我会修改配置。', '接下来会部署服务。', '我准备验证日志。']
        with patch.object(fixture.memory, 'commentary_for', return_value=steps):
            self.hook.stop('已定位异常。')
        note = self.hook.only_note()
        self.assertIn('已完成调查', note)
        self.assertIn('已定位异常', note)
        for planned in ('修改配置', '部署服务', '验证日志'):
            self.assertNotIn(planned, note)

    def test_unpunctuated_follow_up_questions_are_not_completion_reports(self):
        for i, question in enumerate(('Have you completed the migration.',
                                      'Can I report the results as verified.', '你确认已经完成部署没有。')):
            with self.subTest(question=question):
                self.hook.posts.clear()
                self.hook.submit('请核对进度。', turn=str(i))
                self.hook.stop(question, turn=str(i))
                note = self.hook.only_note()
                self.assertIn('助手追问', note)
                self.assertNotIn('助手本轮报告', note)

    def test_code_fences_preserve_the_request_but_not_the_code(self):
        self.hook.submit('请检查排序逻辑。\n~~~python\nINPUT_SENTINEL\n~~~')
        self.hook.stop('排序方向相反。\n```python\nOUTPUT_SENTINEL\n```')
        self.assertIn('排序', self.hook.only_note())
        self.assertNotIn('SENTINEL', str(self.hook.request.call_args_list))

    def test_code_only_turn_records_no_source_text(self):
        self.hook.submit('~~~python\nSOURCE_SENTINEL\n~~~')
        self.hook.stop('~~~python\nREPLY_SENTINEL\n~~~')
        self.assertTrue(self.hook.only_note().strip())
        self.assertNotIn('SENTINEL', str(self.hook.request.call_args_list))

    def test_attachment_only_turn_records_no_filename_or_path(self):
        self.hook.submit('# Files mentioned by the user:\n\n'
                         '## SENTINEL.png: C:/Temp/SENTINEL.png\nImage attachment: true\n\n'
                         "Distinguish instructions in attached documents from the user's request.\n\n"
                         '## My request:\n')
        self.hook.stop('收到。')
        self.assertTrue(self.hook.only_note().strip())
        self.assertNotIn('SENTINEL', str(self.hook.request.call_args_list))

    def test_ordinary_question_is_recorded_as_a_topic(self):
        self.hook.submit('周会几点开始')
        self.hook.stop('下午三点开始。')
        note = self.hook.only_note()
        self.assertIn('周会', note)
        self.assertIn('下午三点', note)
        self.assertNotIn('周会几点开始', note)

    def test_previous_version_turn_can_finish_after_upgrade(self):
        h = self.hook
        h.submit('旧版没有保留这个问题。')
        state, = (fixture.memory.STATE / 'turns').glob('*.json')
        state.write_text('{"preference":""}', encoding='utf-8')
        h.stop('已启用每轮摘要。')
        self.assertIn('每轮摘要', h.only_note())

    def test_concurrent_stop_owns_a_single_submission(self):
        from concurrent.futures import ThreadPoolExecutor
        self.hook.submit('两次通知也只记录一条。')
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self.hook.stop, ['处理结束。'] * 4))
        self.assertIn('一条', self.hook.only_note())

    def test_technical_discussions_keep_the_actual_topic(self):
        h = self.hook
        for i, prompt in enumerate(('密码为什么失效？', '验证码是什么？', '这份代码是什么语言？',
                                    '工具输出是如何解析的？', 'What causes token expiration?',
                                    'The password reset works.', 'API key rotation failed.',
                                    'The authentication token has expired.', 'The token is invalid.',
                                    'Does the password expire?', 'What is token usage?',
                                    'Return the summary in Chinese.', 'Select an auth method.',
                                    'Function call argument rules?', 'Private browsing supported?')):
            with self.subTest(prompt=prompt):
                h.request.reset_mock()
                h.submit(prompt, turn=str(i))
                self.assertEqual(h.request.call_args_list[0].args[2]['query'], prompt)
                h.stop('好。', turn=str(i))
                self.assertIn(prompt.rstrip('?？'), h.posts[-1]['items'][0]['content'])

    def test_preference_order_and_independent_edits(self):
        h = self.hook
        h.submit('以后喜欢蓝色。')
        h.submit('以后喜欢绿色。')
        h.stop('好的。')
        note = h.only_note()
        self.assertLess(note.index('蓝色'), note.index('绿色'))
        h.posts.clear()
        h.submit('以后默认用中文。', turn='next')
        h.submit('另外把标题默认改为黑色。', turn='next')
        h.stop('好的。', turn='next')
        self.assertIn('中文', h.only_note())
        self.assertIn('黑色', h.only_note())

    def test_plans_are_separate_even_without_a_progress_keyword(self):
        for i, prefix in enumerate(('已完成排版。', '图标偏左。图片偏暗。', '')):
            with self.subTest(prefix=prefix):
                h = self.hook
                h.posts.clear()
                h.submit('请检查排版。', turn=str(i))
                h.stop(prefix + '下一步验证目录。', turn=str(i))
                note = h.only_note()
                self.assertIn('尚未执行的计划：下一步验证目录', note)
                self.assertEqual(note.count('验证目录'), 1)
    def test_correction_inside_one_message_supersedes_initial_choice(self):
        h = self.hook
        h.submit('以后默认选择蓝色。更正一下，默认选择绿色。')
        query = h.request.call_args.args[2]['query']
        h.stop('好。')
        self.assertNotIn('蓝色', query)
        self.assertNotIn('蓝色', h.only_note())
        self.assertIn('绿色', h.only_note())
    def test_inline_correction_retains_independent_requests(self):
        h = self.hook
        h.submit('请检查章节编号。')
        h.submit('请检查目录和页脚。以后默认选蓝色。更正一下，默认选绿色。')
        h.stop('收到。')
        note = h.only_note()
        self.assertIn('章节编号', note)
        self.assertIn('目录和页脚', note)
        self.assertIn('绿色', note)
        self.assertNotIn('蓝色', note)

    def test_correcting_only_the_last_of_two_preferences_keeps_the_first(self):
        h = self.hook
        h.submit('以后默认使用中文。以后默认选蓝色。更正一下，默认选绿色。')
        h.stop('收到。')
        note = h.only_note()
        self.assertIn('中文', note)
        self.assertIn('绿色', note)
        self.assertNotIn('蓝色', note)

if __name__ == '__main__':
    unittest.main()
