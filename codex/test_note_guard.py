"""Synthetic fixtures for richer note candidates. No live hooks or service."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from note_guard import safe_line, strip_material


class GuardTests(unittest.TestCase):
    def test_ordinary_questions_and_technical_decisions(self):
        for sentence in ('嗯', '你是不是检查过，项目记忆', '以后默认支持密码登录和验证码登录。',
                         '已修复 API Key 配置页。', '已验证 token 计数和 Cookie 过期提示。',
                         '不要记录这些日志。', '命令执行失败，随后修复。', '口令用途是什么？',
                         '保留 Git 提交历史。', '配置文件怎么改？', '测试通过 84 项。',
                         'Use Python for testing.', 'The authentication token has expired.',
                         'Python is preferred.', 'Git is installed.', '项目采用 C++ 编写。',
                         '登录用户名是什么？', '建议在 2026/12/27 做回归测试。',
                         'Which system should we use?', 'Review the configuration and retry.'):
            with self.subTest(sentence=sentence):
                self.assertTrue(safe_line(sentence))
                self.assertEqual(strip_material(sentence), sentence)

    def test_personal_fields_and_short_values(self):
        for sample in ('姓名：示例花园', '我住在演示山路。', '请记住我的名字叫示例松。', '微信号为demo',
                       '电话 139 0000 0000', '0000 0000 0000 0000', '地址之外的收货地址：样例街。',
                       '口令 示例松', '密码＝样本', '地址：样例花园', 'my name is Sample User', 'phone: example', 'pin: x',
                       'email demo@example.invalid', 'My password is a', 'auth: test'):
            with self.subTest(sample=sample):
                self.assertFalse(safe_line(sample))

    def test_field_questions_and_command_discussion_keep_their_context(self):
        for topic in ('邮箱是否必填？', '姓名是必填项吗？', '用户名是不是区分大小写？', '代码里用户名是如何检查的？',
                      '密码 为什么会过期？', '验证码 是否还有效？', '地址为何无效？',
                      '工具调用是否有记录？', '输出应该是什么？', '配置如下问题怎么解决？', 'How do I use the logs?',
                      'The token is invalid.', 'The username is required.', 'The API key is missing.',
                      'git status 是什么意思？', 'Git commit 为什么失败？', 'Get-ChildItem 有什么用途？',
                      'npm install 失败了怎么办？', 'git status reports a clean tree.'):
            with self.subTest(topic=topic):
                text = topic + '\n请说明原因。'
                self.assertTrue(safe_line(topic))
                self.assertEqual(strip_material(text), text)

    def test_mixed_language_and_wrapped_personal_fields(self):
        for label in ('我的名字是', '我叫', '我的住址在', '我的账户是', '我的电子邮件为', '姓名是：',
                      '**姓名**：', '**姓名：**', '我的密码就是', '我的PIN 码是', '我的PIN is',
                      'my name is', 'I live at', '我的username是', '我的SSN为', '我的token是：'):
            with self.subTest(label=label):
                self.assertFalse(safe_line(label + '样本花园'))
                text = strip_material('请检查排版。\r\n' + label + '\r\n样本花园。\r\n保留页眉。')
                self.assertNotIn('样本花园', text)
                self.assertIn('请检查排版', text)
                self.assertIn('保留页眉', text)

    def test_technical_status_words_are_not_exempt_as_values(self):
        for text in ('token: invalid', 'password is missing_one', 'username is required-23',
                     '我的PIN是样本', '姓名 示例花园', '用户名是否定样例', 'SSN: 000-00-0000'):
            with self.subTest(text=text):
                self.assertFalse(safe_line(text))

    def test_commands_code_and_paths(self):
        for sample in ('print(1)', 'x += 1', 'console.log(1);', 'Get-ChildItem -Force',
                       'npm install demo', 'python test.py', 'git status', 'git --version', 'git add reports', 'echo foo',
                       'SELECT x FROM table', 'exit code: 0', '文件在/home/example/abc。',
                       '位置为 ../sample/a.txt', r'\\host\share\sample', r'C:\Sample\abc.txt',
                       'src/sample/module.py', '请打开~/demo.txt。'):
            with self.subTest(sample=sample):
                self.assertFalse(safe_line(sample))

    def test_transcripts_and_material(self):
        for marker in ('【本会话历史原文存档】', '[用户发言]', '用户：样本。',
                       'User: sample', 'Assistant: sample', 'Conversation history:',
                       '工具返回值如下', 'Tool output:', 'File contents:', 'stdout:',
                       '配置如下', '[server]\nport = 1', 'theme: blue\nsize: 12',
                       'def render():\n    pass', 'npm run test', 'Get-ChildItem -Force',
                       'Traceback (most recent call last):', '*** Begin Patch'):
            with self.subTest(marker=marker):
                self.assertEqual(strip_material('先检查排版。\n' + marker + '\n演示正文。').strip(), '先检查排版。')

    def test_wrapped_field_retains_neighboring_prose(self):
        for label in ('姓名：', '微信号为', 'client_secret:', 'PIN is', '密码＝'):
            with self.subTest(label=label):
                text = strip_material('检查页眉。\n' + label + '\n样例花园。\n增加行距。')
                self.assertNotIn('样例花园', text)
                self.assertIn('检查页眉', text)
                self.assertIn('增加行距', text)

    def test_exported_chat_and_terminal_headings(self):
        for marker in ('[user]', '【助手】', '**User**:', '<user>', '### Assistant', '### 用户', '我：示例',
                       '下面是聊天记录：', '**工具输出**', '标准输出：', '输出结果如下：', '完整对话如下：',
                       '工具调用结果如下所示：', '工具结果：', '工具返回：', '运行结果如下：',
                       'Tool output follows:', 'Tool result', 'Output:', 'Chunk ID: sample',
                       'Here is the file content:', 'Here are the logs:', 'Process exited with code 0',
                       'Name    Value\r\n----    -----'):
            with self.subTest(marker=marker):
                text = strip_material('校对页眉。\r\n' + marker + '\r\n样例花圃。')
                self.assertEqual(text.strip(), '校对页眉。')

    def test_unfenced_multiline_code_and_stack_traces(self):
        for block in ('const colors = [\n  fixture_iris,\n];', 'data = {\n  fixture_petal,\n}',
                      'SELECT item, price\nFROM fixture_iris\nWHERE price > 0;',
                      'ValueError: sample\n    at fixture_iris (line 5)'):
            with self.subTest(block=block):
                self.assertEqual(strip_material('检查结果。\n' + block).strip(), '检查结果。')

    def test_english_task_lists_and_yaml(self):
        for message in ('Questions:\n- Is Python supported?\n- 支持中文吗？',
                        'Tasks:\r\n- Check sorting.\r\n- Check pagination.',
                        'Problem: Cannot save.\nSteps: Open settings.'):
            with self.subTest(message=message):
                self.assertEqual(strip_material(message), message)
        for config in ('tasks:\n  - fixture_iris', 'tasks:\n  - name: fixture_iris.', 'colors:\n  - fixture_iris'):
            with self.subTest(config=config):
                self.assertEqual(strip_material(config), '')

    def test_line_breaks_match_the_sentence_extractor(self):
        for separator in ('\r', '\r\n', '\n', '\u2028', '\u2029'):
            with self.subTest(separator=separator):
                text = separator.join(('核对标题。', '姓名：', '样例花园', '再看页眉。', 'User:', '样本草地'))
                clean = strip_material(text)
                self.assertIn('核对标题', clean)
                self.assertIn('再看页眉', clean)
                self.assertNotIn('样例花园', clean)
                self.assertNotIn('样本草地', clean)


if __name__ == '__main__':
    unittest.main()
