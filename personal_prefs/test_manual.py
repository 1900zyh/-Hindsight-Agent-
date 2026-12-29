"""Exercise manual input without opening any preferences store or network socket."""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if __package__:
    from . import prefs
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import prefs


class ManualValidationTests(unittest.TestCase):
    def setUp(self):
        for target in ('sqlite3.connect', 'socket.socket'):
            guard = self.enterContext(patch(target, side_effect=AssertionError('I/O disabled')))
            self.addCleanup(guard.assert_not_called)

    def test_topics_and_literals_are_allowed(self):
        for text in ('密码字段默认带显示开关', '密钥说明用表格', '提示密码是否可见', '验证码输入框允许粘贴',
                     'API key 字段使用等宽字体', '密码管理器的界面用深色', '个人隐私说明单独一页',
                     '身份证号、手机、地址统一分组', '保留 https://example.test/help?ref=123456789',
                     r'默认导出到 D:\Example\reports', '联系示例用 name@example.test',
                     '保留 <name> 和 {id} 占位符', 'a' * 120):
            with self.subTest(text=text):
                self.assertEqual(prefs._validate(' ' + text + ' ', ' 密码 '), (text, '密码'))
        self.assertEqual(prefs._validate('说明', '例' * 24), ('说明', '例' * 24))

    def test_assigned_values_never_reach_storage(self):
        for value in ('password=sample-value', 'API key: sample-value', '密钥是示例值',
                      '口令为示例值', '令牌：示例值', 'ＡＰＩ＿ＫＥＹ＝示例值', '"token": "example"',
                      'password is demo', 'Authorization: Bearer demo-value',
                      'https://test:demo@example.test/', 'https://example.test/?token=demo'):
            for text, scope in [(value, '通用'), ('示例', value)]:
                if len(scope) <= 24:
                    with self.subTest(text=text, scope=scope), self.assertRaisesRegex(ValueError, '凭据值'):
                        prefs.save(text, scope)

    def test_validation_for_local_mode_and_aliased_scopes(self):
        for local in (True, False):
            self.assertEqual(prefs._validate('示例', '摄影|相机', local_only=local), ('示例', '摄影|相机'))
            with self.assertRaisesRegex(ValueError, '凭据值'):
                prefs._validate('password=fixture', '普通', local_only=local)
            for malformed in ('|相机', '摄影| |相机', '摄影｜'):
                with self.assertRaises(ValueError):
                    prefs._validate('示例', malformed, local_only=local)
        for key in ('require_new', 'local_only'):
            with self.assertRaises(ValueError):
                prefs.save('示例', '通用', **{key: 'false'})

    def test_size_and_single_line_rules_apply_to_both_fields(self):
        for invalid in (None, '', '   ', 'a\nb', 'a\rb', 'a\tb', 'a\u200bb', 'a\u2028b', 'a\u2029b', 'a\0b'):
            for text, scope in [(invalid, '通用'), ('示例', invalid)]:
                with self.subTest(text=text, scope=scope), self.assertRaises(ValueError):
                    prefs._validate(text, scope)
        for text, scope in [('a' * 121, '通用'), ('示例', '例' * 25)]:
            with self.assertRaises(ValueError):
                prefs._validate(text, scope)


if __name__ == '__main__':
    unittest.main(verbosity=2)
