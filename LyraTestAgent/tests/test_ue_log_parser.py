from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.ue_log_parser import parse_unreal_log


class UeLogParserTests(unittest.TestCase):
    def test_background_service_timeout_warning_is_preserved_as_a_warning(self):
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "automation.log"
            log.write_text('LogAutomationController: Display: Test Started. Name={Run} Path={Suite.Run}\n'
                           'LogHttp: Warning: HTTP request timed out after 3.00 seconds URL=https://example.org/status\n'
                           'LogAutomationController: Display: Test Completed. Result={Success} Path={Suite.Run}\n', encoding="utf8")
            result = parse_unreal_log(log, "Suite.Run")
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["warning_count"], 1)
        self.assertIn("LogHttp", result["warnings"][0]["message"])

    def test_localized_pie_blueprint_errors_are_recorded_in_the_requested_session(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "automation.log"
            log.write_text(
                'PIE: Error: startup blueprint error\n'
                'LogAutomationController: Display: Test Started. Name={Run} Path={Lyra.Map.Run}\n'
                '[2026.10.20-03.08.53:519][268]PIE: Error: 蓝图运行时错误：返回对象为空\n'
                'LogAutomationController: Error: PIE: 蓝图运行时错误：返回对象为空 [log]\n', encoding="utf-8")
            result = parse_unreal_log(log, "Lyra.Map.Run")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["ignored_pre_session_errors"], 1)
        self.assertEqual(result["errors"][0]["error_type"], "BlueprintRuntimeError")

    def test_detects_latent_timeout_without_startup_noise(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "automation.log"
            log.write_text(
                "\n".join(
                    [
                        "LogDerivedDataCache: EnginePak pak cache file DDC.ddp not found, will not use a pak cache.",
                        "LogWindows: Custom abort handler registered for crash reporting.",
                        "LogAbilitySystem: Display: Processing InitializeRuntimeObjectLibrary.",
                        "LogAutomationController: Error: Latent command timed out after 90013 milliseconds",
                    ]
                ),
                encoding="utf-8",
            )

            result = parse_unreal_log(log)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_count"], 1)
        self.assertEqual(result["errors"][0]["error_type"], "GauntletTimeout")

    def test_detects_condition_failed_as_assertion(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "automation.log"
            log.write_text("LogAutomationTest: Err0r: Condition failed\n", encoding="utf-8")

            result = parse_unreal_log(log)

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["error_type"], "AssertionFailed")

    def test_scoped_parse_ignores_unattributed_startup_assertions(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "automation.log"
            log.write_text(
                "\n".join(
                    [
                        "LogAutomationTest: Error: Condition failed",
                        "LogAutomationController: Display: Test Started. Name={Run} Path={Lyra.Basic.Unit.Run}",
                        "LogAutomationController: Display: Test Completed. Result={成功} Name={Run} Path={Lyra.Basic.Unit.Run}",
                    ]
                ),
                encoding="utf-8",
            )

            result = parse_unreal_log(log, "Lyra.Basic.Unit")

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["ignored_pre_session_errors"], 1)

    def test_scoped_parse_keeps_assertions_after_requested_test_starts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "automation.log"
            log.write_text(
                "\n".join(
                    [
                        "LogAutomationController: Display: Test Started. Name={Run} Path={Lyra.Basic.Unit.Run}",
                        "LogAutomationTest: Error: Condition failed",
                    ]
                ),
                encoding="utf-8",
            )

            result = parse_unreal_log(log, "Lyra.Basic.Unit")

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_count"], 1)


if __name__ == "__main__":
    unittest.main()
