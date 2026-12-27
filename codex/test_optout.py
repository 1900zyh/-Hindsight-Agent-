"""Offline checks for distinguishing explicit opt-outs from ordinary discussion."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_memory as fixture


class OptOutTests(unittest.TestCase):
    def setUp(self):
        self.hook = h = fixture.HookTests()
        self.addCleanup(h.doCleanups)
        h.setUp()
        self.addCleanup(h.tearDown)

    def assert_recorded(self, prompt, answer, turn):
        h = self.hook
        h.request.reset_mock()
        before = len(h.posts)
        h.submit(prompt, turn=turn)
        self.assertIn('memories/recall', [call.args[1] for call in h.request.call_args_list])
        h.stop(answer, turn=turn)
        self.assertEqual(len(h.posts), before + 1)

    def test_normal_questions_and_technical_terms(self):
        for i, prompt in enumerate(('你是不是检查过，项目记忆', '每轮都记，不用提示',
                                    '为什么自动记忆不生效？', '这个改动不影响写入吧？',
                                    '浏览器无痕模式有什么作用？', '解释一下保密协议的用途。',
                                    'Do not save the file.', "I don't remember this.",
                                    '不要记录日志。', '为什么“这轮不记”有效？',
                                    '这个需求不需要记忆功能。')):
            with self.subTest(prompt=prompt):
                self.assert_recorded(prompt, '好的。', str(i))

    def test_file_and_log_instructions_are_not_memory_opt_outs(self):
        for i, (prompt, topic) in enumerate((('不要保存这个文件，只预览。', '预览'),
                                             ('不要记录这些日志。', '日志'),
                                             ('别保存到桌面。', '桌面'),
                                             ('你忘记这件事了吗？', '这件事'),
                                             ('口令用途是什么？', '口令用途'),
                                             ('你忘记这一步了吗？', '这一步'))):
            with self.subTest(prompt=prompt):
                self.assert_recorded(prompt, '好。', str(i))
                self.assertIn(topic, self.hook.posts[-1]['items'][0]['content'])

    def test_assistant_mention_does_not_cancel_a_user_request(self):
        self.assert_recorded(fixture.PREFERENCE, '如果需要退出，可以说“本轮不要记录”。', 'guide')

    def test_explicit_opt_out_covers_followups_and_expires_next_turn(self):
        h = self.hook
        for i, prompt in enumerate(('这轮不记。', '本轮不要记录。', '请保密。', '这轮无痕。',
                                    "Don't remember this.", '请不要把这段话写入记忆。',
                                    '以下内容请保密。', 'Do not add this to memory.',
                                    '这轮不要用记忆。', 'Please do not save this chat.',
                                    '这轮就别记录了。', '请对以下内容保密。', '这次聊天请不要加入记忆。',
                                    '这句不要记。', '忘记这次对话。', '这次别用 Hindsight。',
                                    '这次只讨论，不进记忆。', '把这句话忘掉。',
                                    '请检查。\n<tool_result>样例</tool_result>\n本轮不记。',
                                    '请检查。\n日志如下：\n模拟文本。\n\n请保密。',
                                    '请不要记住以下内容。', '不要把我这次说的内容记住。')):
            with self.subTest(prompt=prompt):
                turn = str(i)
                before = len(h.posts)
                h.request.reset_mock()
                h.submit(prompt, turn=turn)
                h.submit(fixture.PREFERENCE, turn=turn)
                h.stop(turn=turn)
                h.request.assert_not_called()
                self.assertEqual(len(h.posts), before)
        self.assert_recorded('再试一次。', '好。', 'next')

    def test_memory_questions_and_file_instructions_do_not_end_the_turn(self):
        for i, prompt in enumerate(('你不记录了吗？', '你不记了吗？', '你忘记这件事了？',
                                    '不要保存本地文件。', '不要保存这个 PDF 文件。', '不要写入这个数据库。',
                                    '检查错误。\nUser: 老对话\n请保密。\nAssistant: 收到。')):
            with self.subTest(prompt=prompt):
                self.assert_recorded(prompt, '好。', str(i))

    def test_extended_explicit_instructions_prevent_reads_and_writes(self):
        h = self.hook
        for i, prompt in enumerate(('这一轮不要记。', '这回别记了。', '此轮不要记录。', '这次不用记忆库。',
                                    '请勿保留本轮记录。', '请不要将本次会话记录到记忆中。',
                                    '别把这段对话加入记忆库。', '本轮不读取也不写入记忆。',
                                    '本轮不要调用或写入记忆。', '这轮不要读写记忆。', '这轮别记，可以吗？',
                                    'Do not save this conversation to memory.', 'Do not store this in memory.',
                                    'Please do not use memory this turn.')):
            with self.subTest(prompt=prompt):
                h.request.reset_mock()
                h.submit(prompt, turn=str(i))
                h.submit('继续。', turn=str(i))
                h.stop(turn=str(i))
                h.request.assert_not_called()
    def test_memory_destination_and_reported_state_are_distinct(self):
        h = self.hook
        for i, prompt in enumerate(('不要上传这次对话到记忆库。', '这一轮不允许记录。', '此轮禁止记忆。',
                                    '不要把本次对话写进记忆库。', '请不要把任何信息写进长期记忆。',
                                    'This is off the record.', '本轮不记。\n请处理附件。', '你不记了。', '这轮不记了。',
                                    '请看。\n用户名是\n本轮不记。\n请检查。')):
            with self.subTest(prompt=prompt):
                h.request.reset_mock()
                h.submit(prompt, turn=str(i))
                h.stop(turn=str(i))
                h.request.assert_not_called()
        for i, prompt in enumerate(('你不记录了吗', '你不记了吗。', '这轮不记了吗？', '不要上传这个文件。', '不要写进这个文档。')):
            self.assert_recorded(prompt, '好。', 'normal-' + str(i))
    def test_direct_memory_instructions_and_questions_with_followups(self):
        h = self.hook
        for i, prompt in enumerate(('不要把这段对话写进项目记忆。', '只回答，不要写记忆。',
                                    '请把这次对话保密。', '本轮不要把内容保存到项目记忆。',
                                    '这轮别记。你不记录了吗？', '你不记了吗，那这次也别记。')):
            with self.subTest(prompt=prompt):
                h.request.reset_mock()
                h.submit(prompt, turn=str(i))
                h.stop(turn=str(i))
                h.request.assert_not_called()
        for i, prompt in enumerate(('你这轮不记了吗？', '你不记了吗，怎么没反应？', '你不记录了吗 怎么没反应？',
                                    '你这一轮不记录了？', '不要把内容写进项目文件。', '不要写这个程序。')):
            with self.subTest(prompt=prompt):
                self.assert_recorded(prompt, '好。', 'question-' + str(i))
    def test_answer_only_without_punctuation(self):
        h = self.hook
        for i, prompt in enumerate(('只回答不记录。', '请只分析不要记住。', '只回答不存入记忆。')):
            with self.subTest(prompt=prompt):
                h.request.reset_mock()
                h.submit(prompt, turn=str(i))
                h.stop(turn=str(i))
                h.request.assert_not_called()
        self.assert_recorded('只回答不要保存这个文件。', '好。', 'normal')

if __name__ == '__main__':
    unittest.main()
