"""Task-scope separators are ordinary text. Actual paths retain local-only checks."""
import unittest
from dsh_prefs import prefs


class SlashScopeTests(unittest.TestCase):
    def test_chinese_task_scope_with_slash_is_allowed(self):
        for scope in ('论文/报告','代码/文档','报告写作/代码审查','写作/排版/校对'):
            with self.subTest(scope=scope):
                self.assertEqual(prefs._validate('交付时附复现步骤。',scope),('交付时附复现步骤。',scope))

    def test_slash_in_prose_is_allowed(self):
        self.assertEqual(prefs._validate('代码/文档都应保持整洁。','通用'),('代码/文档都应保持整洁。','通用'))

    def test_real_paths_still_require_local_only(self):
        for text in ('输出到 /var/log','路径/var/log','目录/项目/资料','保存到./private',
                     '目录 ~/private',r'输出在 D:\private',r'输出在 \\host\share','提到人时用 @ 提及'):
            with self.subTest(text=text):
                with self.assertRaisesRegex(ValueError,'仅本机'):prefs._validate(text,'通用')

    def test_credentials_email_and_links_remain_rejected(self):
        for text in ('password=synthetic-secret','demo@example.invalid','https://example.invalid'):
            with self.subTest(text=text),self.assertRaises(ValueError):prefs._validate(text,'通用')


if __name__=='__main__':unittest.main()
