from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.ue_log_parser import parse_unreal_log


class UeLogParserTests(unittest.TestCase):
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
