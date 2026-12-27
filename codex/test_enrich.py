"""Synthetic inputs only. No project, hook state or network access."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from enrich import extra_points


class ExtraPointsTests(unittest.TestCase):
    def test_brief_answer_is_already_covered(self):
        self.assertEqual(extra_points(['收到。', '已完成检查。'], '助手本轮报告：已完成检查。'), '')
        self.assertEqual(extra_points(['We ran tests.'], 'Report: WE   ran tests'), '')
        self.assertEqual(extra_points([], ''), '')

    def test_distinct_details_retain_order_and_do_not_change_input(self):
        lines = ['已更新主题。', '先备份了旧版。', '因字体缺失导致导出失败。',
                 '默认改为宋体。', 'We reran the export.', 'WE  reran the export!',
                 'The comparison passed.', 'Only local previews are supported.']
        snapshot = lines.copy()
        self.assertEqual(extra_points(lines, '助手本轮报告：已更新主题。'),
                         ' '.join(lines[1:5] + lines[6:]))
        self.assertEqual(lines, snapshot)

    def test_all_categories_survive_long_run_of_similar_checks(self):
        lines = [f'检查了第{i}行。' for i in range(3000)]
        lines[135:135] = ['因为版本不一致。', '决定改用增量模式。', '缓存上限为两天。']
        lines += ['复测失败。', '第二次复测通过。']
        result = extra_points(lines, '', 110)
        self.assertLessEqual(len(result), 110)
        for text in ('检查', '因为版本不一致', '增量模式', '上限为两天', '复测失败', '复测通过'):
            self.assertIn(text, result)
        self.assertLess(result.index('复测失败'), result.index('复测通过'))
        self.assertEqual(result, extra_points(lines, '', 110))

    def test_complete_items_only_under_tight_budgets(self):
        lines = ['发布流程受阻且验证失败。', '已恢复。']
        for budget in (-1, 0, 1, 3):
            self.assertEqual(extra_points(lines, '', budget), '')
        self.assertEqual(extra_points(lines, '', 4), '已恢复。')
        self.assertEqual(extra_points(lines, '', len(lines[0])), lines[0])
        self.assertEqual(extra_points(['已完成' + '示例' * 500 + '失败。'], ''), '')

    def test_latest_decision_wins_when_only_one_fits(self):
        lines = ['决定采用蓝色。', '决定采用绿色。', '决定采用紫色。']
        self.assertEqual(extra_points(lines, '', len(lines[-1])), lines[-1])
        self.assertEqual(extra_points(['通过验证。'], '未通过验证。'), '通过验证。')

    def test_questions_are_not_results(self):
        lines = ['为什么验证失败', '已经测试了吗', '你有没有更新配置', '是否恢复',
                 '已修改配置？', 'Were the tests successful?', 'Did export fail', 'How did you restore it']
        self.assertEqual(extra_points(lines, ''), '')

    def test_residual_unsafe_fragments_and_transcript_markers(self):
        lines = ['已修改密码为示例。', 'The token was updated.', '已验证邮箱 user@example.invalid。',
                 '工具输出如下，检查失败。', 'INFO: backup failed', '助手：已恢复。', 'User: tests passed',
                 '已完成“原文内容”。', 'Checked https://example.invalid/path', 'verified = true',
                 'def verified():', 'verified(data)', '已备份到 D:/Temp/sample。', '已完成。\n示例']
        self.assertEqual(extra_points(lines, ''), '')


if __name__ == '__main__':
    unittest.main()
