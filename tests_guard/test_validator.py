"""Synthetic candidate tests. The real PostgreSQL round trip lives in pg_refresh."""

import unittest

from memory_guard.validator import check_candidate


class CandidateChecks(unittest.TestCase):
    def test_M041_M086_named_registration_and_quoted_sources(self):
        for denied, registered in (
            ("没有名为「专项甲」的立项", "存在一个以「专项甲」为标题的立项"),
            ("不存在“同步显示名”的对应记录", "已立项"),
            ("关于「项目」无对应记录", "「项目」已立项"),
            ("网页没有独立专项", "网页已有立项"),
            ('未找到标题为 "专项甲" 的独立专项记录', "专项甲已正式立项"),
            ("尚无对应的独立专项", "存在一条名为《专项甲》的立项记录"),
        ):
            with self.subTest(denied=denied):
                self.assertTrue(check_candidate(denied, registered))
                self.assertTrue(check_candidate("进度", f"# {denied}\n\n{registered}。"))
        for draft in (
            "没有名为「专项甲」的立项。存在一个以「专项乙」为标题的立项。",
            "关于「同步显示名」无对应记录。“切换配色”已立项。",
            "网页没有独立专项。桌面已立项。",
            "此前不存在“同步显示名”的对应记录。后来已立项。",
            "摘录：关于「项目」无对应记录。\n\n本项目已立项。",
            "文档曾写道“没有名为「专项甲」的立项”。目前专项甲已立项。",
            "用户引用了 ‘not registered’。本项目已立项。",
            "# 已立项\n\n> 网页没有独立专项。",
        ):
            with self.subTest(draft=draft):
                self.assertEqual([], check_candidate("进度", draft))

    def test_M041_five_appends_leave_a_conflicting_lead(self):
        page = "# Project A\n\n没有对应的独立专项记录。"
        for addition in ("范围已确定", "本专项已立项", "分配负责人", "已提交方案", "进度已更新"):
            page += "\n\n" + addition + "。"
        self.assertIn("立项", check_candidate("Project A", page)[0])
        self.assertFalse(check_candidate("Project A", page.replace("没有对应的独立专项记录", "已有专项记录")))

    def test_M042_history_time_and_unrelated_subjects(self):
        for draft in (
            "此前未立项，后来已立项。上周未部署，今天已部署。",
            "2025年1月1日未部署。当前已部署。",
            "2025 年 1 月 1 日已部署，现在未部署。",
            "当前已上线。2025-01-01 尚未上线。",
            "2025-01-01 Not deployed. Currently deployed.",
            "# 已部署\n\n2025-02-10 未部署。现在已部署。",
            "2025年1月1日尚未立项，今天已立项。",
            "甲产品未部署，乙产品已部署。",
            "A 系统已部署，B 系统尚未部署。",
            "系统乙未部署，系统甲已部署。",
            "System Alpha is deployed. System Beta is not deployed.",
            "历史回顾：2025-02-10 未部署。当前已部署。",
            "2025年2月10日未部署，2025年2月11日已部署。",
            "# 已部署\n\n2025-02-10 未部署。2025-02-11 已部署。",
            "上周未部署，昨天已部署。",
            "Previously not deployed. Now deployed.",
            "The app has not been deployed in production.",
            "项目甲未部署，项目乙已部署。",
            "组件 A 未部署，组件 B 已部署。",
            "前端未部署。后端已部署。",
            "前端未部署而后端已部署。",
            "测试环境已部署。生产环境未部署。",
            "v1.4.0 未部署。v1.4.1 已部署。",
            "## Production\nNot deployed.\n## Staging\nDeployed.",
            "Project Alpha has been registered. Project Beta is not registered.",
            "Version 2 has not yet been deployed while version 3 is deployed.",
            "# 已部署\n\n> 未部署\n\n是否已部署？\n\n如果未部署，请复核。",
            "# 已立项\n\n~~~text\n未立项\n~~~",
        ):
            with self.subTest(draft=draft):
                self.assertEqual([], check_candidate("Progress", draft))

    def test_M043_same_scope_conflicts_in_title_summary_or_conclusion(self):
        for label, draft in (
            ("部署", "系统甲未部署。甲系统已部署。"),
            ("部署", "A 系统未部署。系统 A 已部署。"),
            ("部署", "# 未部署\n\n2025-02-10 已部署。"),
            ("部署", "# 未部署\n\n2025-02-10 未部署。现在已部署。"),
            ("部署", "当前未部署。现在已部署。"),
            ("部署", "2025-01-01 当前未部署。当前已部署。2025年1月2日已部署。"),
            ("部署", "2025-01-01 当前未部署。2025 年 1 月 1 日已部署。"),
            ("部署", "甲产品未部署。甲产品于 2025-02-10 已部署。乙产品当前已部署。"),
            ("部署", "生产环境未部署。生产环境 2025 年 2 月 10 日已部署。测试环境现在已部署。"),
            ("立项", "当前没有独立专项记录。立项日期为 2025 年 1 月 1 日。"),
            ("部署", "# v1.4.1 未部署\n\n摘要：v1.4.1 已部署。"),
            ("部署", "Production v2 is not deployed.\n\n## Conclusion\nProduction v2 has been deployed."),
            ("部署", "2025-02-10 未部署。2025年2月10日已部署。"),
            ("部署", "部署失败。部署成功。"),
            ("撤回", "**未撤回**。资料已正式撤回。"),
            ("撤回", "Not withdrawn. It has been withdrawn."),
            ("验收", "首段未通过验收。\n\n验收通过。"),
            ("验收", "Not accepted. Accepted."),
            ("立项", "# No dedicated project record\n\nThe project is registered."),
            ("立项", "No project record.\n\n本项目已正式立项。"),
            ("立项", "Project not approved. The project has been approved."),
            ("立项", "目前尚无明确的立项记录。项目于 2025-02-10 立项。"),
        ):
            with self.subTest(draft=draft):
                reasons = check_candidate("Progress", draft)
                self.assertEqual(1, len(reasons))
                self.assertIn(label, reasons[0])

    def test_M086_negative_title_and_dated_registration(self):
        for title in ("尚未立项", "暂无独立专项记录", "Project not registered"):
            with self.subTest(title=title):
                reasons = check_candidate(title, "立项日期：2025-02-10。内部标记 EXAMPLE_PRIVATE。")
                self.assertEqual(1, len(reasons))
                self.assertNotIn("EXAMPLE_PRIVATE", reasons[0])
        self.assertTrue(check_candidate("进度", "# 未立项\n\n已于2025年2月10日立项。"))
        self.assertFalse(check_candidate("进度", "# 已立项\n\n已于2025年2月10日立项。"))
