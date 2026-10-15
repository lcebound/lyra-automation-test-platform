from __future__ import annotations

import unittest

from LyraTestAgent.tools.report_generator import render_report


class ReportGeneratorTests(unittest.TestCase):
    def test_report_renders_summary_and_diagnosis(self) -> None:
        report = render_report(
            {
                "task": "Generate a Lyra CQTest",
                "execution": {
                    "target_module_build": {"executed": True, "passed": True},
                    "build_scope": {"scope": "passed"},
                    "build": {"executed": True, "passed": True},
                    "test": {
                        "status": "failed",
                        "required_runner": {
                            "runner": "packaged_client_server",
                            "status": "failed",
                            "run_summary": {
                                "roles_started": [
                                    "Starting Win64 Development Server on LocalDevice1",
                                    "Starting Win64 Development Client on LocalDevice2",
                                ],
                                "artifact_dir": "E:/GauntletTemp/Logs/run",
                                "errors": ["* Fatal Error: sample"],
                            },
                        },
                    },
                },
                "diagnosis": {"runner_log": {"status": "failed", "error_count": 1}},
                "implementation_plan": {"implementation_spec": {"coverage": 1.0}},
                "quality": {"requirement_coverage": 1.0},
            }
        )

        self.assertIn("## 摘要", report)
        self.assertIn("- 编译：通过", report)
        self.assertIn("- 执行器：packaged_client_server / 失败", report)
        self.assertIn("- 已启动角色数：2", report)
        self.assertIn("## 日志诊断", report)
        self.assertIn("## 实现规格与需求追踪", report)
        self.assertIn("- 目标模块编译：通过", report)
        self.assertIn("- 构建范围与结果：passed", report)
        self.assertIn("- 需求—代码覆盖率：1.0", report)
        self.assertIn('"error_count": 1', report)


if __name__ == "__main__":
    unittest.main()
