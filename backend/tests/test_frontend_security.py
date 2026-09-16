from __future__ import annotations

import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class FrontendSecurityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.javascript = (PROJECT_ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        cls.html = (PROJECT_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")

    def test_remote_and_llm_fields_are_escaped_before_html_insertion(self) -> None:
        unsafe_fragments = (
            "${device.model}",
            "${device.id}</span>",
            "${step.name}: ${step.detail}",
            "<strong>${run.name}</strong>",
            '<option value="${map.asset_path}">${map.group} / ${map.name}</option>',
            "<strong>${run.case_name}</strong>",
            "<div class=\"step\">${run.result_summary}</div>",
            'data-open-run-report="${run.id}"',
            'data-delete-run="${run.id}"',
            "${task.task_type} / ${task.created_at}",
            'data-select-recording="${recording.id}"',
            'data-edit-timeline="${selected.id}"',
            '<option value="${target.id}">${target.name}',
            "过滤器校验：${validation.status} / ${validation.message}",
            "<strong>${run.suite_name}</strong>",
            "<pre class=\"command\">${run.command}</pre>",
            "BuildGraph / ${run.target_name}",
            "<div>${result.message || result.status || \"\"}</div>",
            "匹配项：${matches}</div>",
            "<strong>${config.label}</strong>",
        )
        for fragment in unsafe_fragments:
            with self.subTest(fragment=fragment):
                self.assertNotIn(fragment, self.javascript)

    def test_content_security_policy_keeps_inline_script_execution_disabled(self) -> None:
        self.assertIn("script-src 'self'", self.html)
        self.assertNotIn("script-src 'self' 'unsafe-inline'", self.html)
        self.assertIn("object-src 'none'", self.html)


if __name__ == "__main__":
    unittest.main()
