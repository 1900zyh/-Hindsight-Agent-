"""Deterministic local matching with synthetic rows, including sqlite3.Row."""

from contextlib import closing
import sqlite3
import unittest

if __package__:
    from . import matching
else:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import matching


def item(topic, scope, text):
    return dict(topic=topic, scope=scope, text=text)


def values(prompt, active):
    return [i['偏好'] for i in matching.select(prompt, active)]


class MatchingTests(unittest.TestCase):
    def test_firmware_actions_are_related_but_a_device_alone_is_not(self):
        rows = [item('preparation', '刷机', '核对型号')]
        for prompt in ('给路由器刷固件', '重刷固件', '刷机前做什么', '给手机刷入官方固件',
                       '帮我升级路由器的固件', 'How to flash new firmware?'):
            with self.subTest(prompt=prompt):
                self.assertEqual(values(prompt, rows), ['核对型号'])
        for prompt in ('怎么改路由器的密码', '查一下固件版本', '解释固件格式', '升级浏览器', '刷题'):
            with self.subTest(prompt=prompt):
                self.assertEqual(values(prompt, rows), [])

    def test_manual_aliases_are_literal_and_nfkc_folded(self):
        group = '摄影 | 拍照｜相机'
        rows = [item('lens', group, '用定焦'), item('t', 'C++|C#', '运行测试'),
                item('git', 'Git', '显示分支名'), item('star', '.*||', '文字')]
        for prompt in ('相机选哪款', '拍照时应该注意什么', '学习摄影'):
            with self.subTest(prompt=prompt):
                self.assertEqual(matching.select(prompt, rows), [{'场景': group, '偏好': '用定焦'}])
        self.assertEqual(values('ｃ＋＋模板', rows), ['运行测试'])
        self.assertEqual(values('C#的用法', rows), ['运行测试'])
        self.assertEqual(values('给我介绍git', rows), ['显示分支名'])
        self.assertEqual(values('GitHub Actions C Tutorial', rows), [])

    def test_specific_scope_before_parent_then_general_with_one_entry_per_topic(self):
        rows = [item('length', '通用', '简洁'), item('culture', '通用', '汉语'),
                item('tone', '写作', '自然'), item('length', '写作', '具体'),
                item('length', '论文', '详细'), item('length', '报告', '简明')]
        self.assertEqual(values('学术写作要点，简洁介绍', rows), ['详细', '自然', '汉语'])
        self.assertEqual(values('给我写一份报告', rows), ['简明', '自然', '汉语'])
        self.assertEqual(values('如何写一封邮件', rows), ['自然', '具体', '汉语'])
        self.assertEqual(values('怎么换轮胎', rows), ['简洁', '汉语'])

    def test_technical_and_non_technical_are_distinct(self):
        rows = [item('length', '技术问题', '详细'), item('length', '普通问题', '概述')]
        self.assertEqual(values('这是个非技术问题', rows), ['概述'])
        self.assertEqual(values('a non-technical question', rows), ['概述'])
        self.assertEqual(values('请解释这个技术问题', rows), ['详细'])

    def test_multiple_scopes_and_coding_fallback(self):
        rows = [item('priority', '编程', '保留注释'), item('risk', '代码审查', '指出风险'),
                item('data', '数据库', '检查索引'), item('tone', '写作', '平实')]
        self.assertEqual(values('Review this PR for SQLite', rows), ['指出风险', '检查索引', '保留注释'])
        self.assertEqual(values('审查代码使用的正则表达式', rows), ['指出风险', '保留注释'])
        self.assertEqual(values('修改脚本', rows), ['保留注释'])

    def test_technical_scopes_and_programming_parent(self):
        rows = [item('generic', '编程', '静态检查'), item('test', 'Python 测试', '单元测试要求'),
                item('terminal_shell', '终端', '终端设置'), item('frontend', '前端开发', '组件说明')]
        for prompt in ('给Python补测试', '用 Python 写单测', '修复pytest错误', '运行 unittest'):
            with self.subTest(prompt=prompt):
                self.assertEqual(values(prompt, rows), ['单元测试要求', '静态检查'])
        self.assertEqual(values('PowerShell 怎么看当前目录', rows), ['终端设置'])
        self.assertEqual(values('Vue 组件怎么布局', rows), ['组件说明', '静态检查'])
        self.assertEqual(values('How should I react to this?', rows), [])
        self.assertEqual(values('如何测试网速', rows), [])

    def test_custom_scope_excluded_despite_overlapping_terms(self):
        rows = [item('format', '摄影', '图像以 PDF 交付'), item('tone', '写作', '朴素')]
        self.assertEqual(values('图片转换为 PDF', rows), [])

    def test_relevance_beats_recency_and_preserves_order_on_ties(self):
        rows = [item('manual-' + str(i), '通用', '无关习惯' + str(i)) for i in range(15)]
        rows.extend([item('manual-backup', '通用', '数据库备份请标明日期'),
                     item('exe_packaging', '通用', '保留源码')])
        actual = values('数据库备份工具打包为 EXE', rows)
        self.assertEqual(actual[:2], ['数据库备份请标明日期', '保留源码'])
        self.assertEqual(actual[2:], ['无关习惯' + str(i) for i in range(10)])

    def test_duplicate_topics_do_not_consume_extra_slots(self):
        rows = [item('topic', '通用', '重复')] * 30 + [item('unique', '通用', '保留')]
        self.assertEqual(values('普通问题', rows), ['重复', '保留'])

    def test_long_multiline_text_and_code_fences(self):
        rows = [item('language', '通用', '中文'), item('d', '数据库', '测试模式'),
                item('upgrade', '刷机', '备份设置')]
        prompt = ('普通段落\n' * 1024) + '```python\nprint("刷机")\n```\n检查 SQLite 连接'
        self.assertEqual(values(prompt, rows), ['测试模式', '中文'])
        self.assertEqual(values('```\n刷机检查', rows), ['中文'])

    def test_sqlite_rows_return_only_selected_scope_and_preference(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute("SELECT 'private-id' AS id, 'example' AS topic, '通用' AS scope, '内容' AS text")
            self.assertEqual(matching.select('合成输入', rows), [{'场景': '通用', '偏好': '内容'}])

    def test_empty_input(self):
        self.assertEqual(matching.select('提问', []), [])
        self.assertEqual(matching.select('   ', [item('format', '通用', 'PDF')]), [])


if __name__ == '__main__':
    unittest.main()
