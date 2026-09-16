from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from LyraTestAgent.tools.packaged_client_server_runner import (
    _parse_run_log,
    _quarantine_shared_game_stage,
)
from LyraTestAgent.tools.ue_test_runner import (
    _automation_list_contains,
    cqtest_automation_name,
    evaluate_automation_result,
    run_automation_test,
)


LOCAL_GENERATED_PATCH = """diff --git a/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp
new file mode 100644
--- /dev/null
+++ b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp
@@ -0,0 +1,10 @@
+#include "CQTest.h"
+#if WITH_AUTOMATION_TESTS
+TEST_CLASS_WITH_FLAGS(FLyraGenerated_Local, "Project.CQTest.ShooterTests.Generated", EAutomationTestFlags::EditorContext | EAutomationTestFlags::ProductFilter)
+{
+    TEST_METHOD(B_Test_RepeatedCrouchFiveTimes)
+    {
+    }
+};
+#endif
"""


PATCH = """diff --git a/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp
new file mode 100644
--- /dev/null
+++ b/Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/Sample.cpp
@@ -0,0 +1,10 @@
+#include "CQTest.h"
+#if WITH_AUTOMATION_TESTS
+TEST_CLASS_WITH_FLAGS(FLyraGenerated_Sample, "Project.CQTest.ShooterTests.Generated.Network", EAutomationTestFlags::ClientContext | EAutomationTestFlags::ProductFilter)
+{
+    // Removed unrelated reference TEST_METHOD(B_Test_OldMethod) from generated draft.
+    TEST_METHOD(B_Test_FireDamage)
+    {
+    }
+};
+#endif
"""


class UeTestRunnerTests(unittest.TestCase):
    def test_return_code_zero_without_explicit_test_success_is_failure(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "run.log"
            log.write_text("LogAutomationController: Display: Automation Test Queue Empty", encoding="utf-8")
            result = evaluate_automation_result(
                log_path=log,
                automation_name="Project.CQTest.Sample.B_Test_Run",
                returncode=0,
            )
        self.assertFalse(result["passed"])
        self.assertFalse(result["explicit_success"])

    def test_explicit_success_record_is_required_and_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "run.log"
            log.write_text(
                "Test Completed. Result={Success} Name={Project.CQTest.Sample.B_Test_Run}",
                encoding="utf-8",
            )
            result = evaluate_automation_result(
                log_path=log,
                automation_name="Project.CQTest.Sample.B_Test_Run",
                returncode=0,
            )
        self.assertTrue(result["passed"])
        self.assertTrue(result["explicit_success"])

    def test_localized_child_results_ignore_pre_session_startup_noise(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "run.log"
            log.write_text(
                "\n".join(
                    [
                        "LogAutomationTest: Error: Condition failed",
                        "LogAutomationController: Display: Test Started. Name={One} Path={Lyra.Basic.Unit.One}",
                        "LogAutomationController: Display: Test Completed. Result={成功} Name={One} Path={Lyra.Basic.Unit.One}",
                        "LogAutomationController: Display: Test Started. Name={Two} Path={Lyra.Basic.Unit.Two}",
                        "LogAutomationController: Display: Test Completed. Result={成功} Name={Two} Path={Lyra.Basic.Unit.Two}",
                    ]
                ),
                encoding="utf-8",
            )
            result = evaluate_automation_result(
                log_path=log,
                automation_name="Lyra.Basic.Unit",
                returncode=0,
                output=log.read_text(encoding="utf-8"),
            )

        self.assertTrue(result["passed"])
        self.assertEqual(result["completion_results"], ["成功", "成功"])
        self.assertEqual(result["parsed_log"]["ignored_pre_session_errors"], 1)

    def test_localized_failed_child_prevents_parent_filter_success(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "run.log"
            log.write_text(
                "\n".join(
                    [
                        "LogAutomationController: Display: Test Started. Name={One} Path={Lyra.Basic.Unit.One}",
                        "LogAutomationController: Display: Test Completed. Result={成功} Name={One} Path={Lyra.Basic.Unit.One}",
                        "LogAutomationController: Display: Test Started. Name={Two} Path={Lyra.Basic.Unit.Two}",
                        "LogAutomationController: Error: Test Completed. Result={失败} Name={Two} Path={Lyra.Basic.Unit.Two}",
                    ]
                ),
                encoding="utf-8",
            )
            result = evaluate_automation_result(
                log_path=log,
                automation_name="Lyra.Basic.Unit",
                returncode=255,
            )

        self.assertFalse(result["passed"])
        self.assertEqual(result["completion_results"], ["成功", "失败"])

    def test_cqtest_automation_name_uses_class_and_method(self) -> None:
        self.assertEqual(
            cqtest_automation_name("Lyra.Weapon.FireDamage", PATCH),
            "Project.CQTest.ShooterTests.Generated.Network.FLyraGenerated_Sample.B_Test_FireDamage",
        )

    def test_local_generated_cqtest_uses_project_generated_namespace(self) -> None:
        self.assertEqual(
            cqtest_automation_name("Lyra.Generated.RepeatedCrouchFiveTimes", LOCAL_GENERATED_PATCH),
            "Project.CQTest.ShooterTests.Generated.FLyraGenerated_Local.B_Test_RepeatedCrouchFiveTimes",
        )

    def test_automation_list_parser_detects_registered_test(self) -> None:
        output = "\n".join(
            [
                "LogAutomationCommandLine: Display: \t'Project.CQTest.ShooterTests.Generated.FLyraGenerated_Local.B_Test_RepeatedCrouchFiveTimes'",
                "LogAutomationCommandLine: Display: \t'Project.CQTest.Other.Test'",
            ]
        )

        self.assertTrue(
            _automation_list_contains(
                output,
                "Project.CQTest.ShooterTests.Generated.FLyraGenerated_Local.B_Test_RepeatedCrouchFiveTimes",
            )
        )
        self.assertFalse(_automation_list_contains(output, "Project.CQTest.ShooterTests.Generated.Missing"))

    def test_client_context_command_uses_game_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_dir = root / "LyraTestAgent" / "config"
            config_dir.mkdir(parents=True)
            config = config_dir / "lyra_paths.json"
            config.write_text(
                json.dumps(
                    {
                        "editor_cmd": "UnrealEditor-Cmd.exe",
                        "project_path": "LyraStarterGame.uproject",
                        "project_root": str(root),
                        "run_uat": "RunUAT.bat",
                    }
                ),
                encoding="utf-8",
            )

            result = run_automation_test(config, "Lyra.Weapon.FireDamage", execute=False, patch_text=PATCH)

        self.assertIn("-game", result["command"])
        self.assertEqual(
            result["automation_name"],
            "Project.CQTest.ShooterTests.Generated.Network.FLyraGenerated_Sample.B_Test_FireDamage",
        )
        self.assertTrue(str(result["log_path"]).endswith(".log"))

    def test_client_server_test_requires_packaged_runner(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            config_dir = root / "LyraTestAgent" / "config"
            config_dir.mkdir(parents=True)
            config = config_dir / "lyra_paths.json"
            config.write_text(
                json.dumps(
                    {
                        "editor_cmd": "UnrealEditor-Cmd.exe",
                        "project_path": "LyraStarterGame.uproject",
                        "project_root": str(root),
                        "run_uat": "RunUAT.bat",
                    }
                ),
                encoding="utf-8",
            )

            result = run_automation_test(
                config,
                "Lyra.Weapon.FireDamage",
                execute=True,
                patch_text=PATCH,
                execute_required_runner=False,
                similar_tests=[
                    {
                        "source": "platform_test_case",
                        "automation_path": "Project.CQTest.ShooterTests.Generated.Network.AgentGeneratedPackagedNetworkTest.B_Test_AgentGeneratedPackagedClientFire_DamagesRemoteClient",
                        "map_name": "/ShooterTests/Maps/L_ShooterTest_Basic",
                        "tags": ["cqtest", "generated", "network", "packaged", "weapon", "damage"],
                        "target_platforms": ["windows_server"],
                        "implementation": {
                            "file": "Plugins/GameFeatures/ShooterTests/Source/ShooterTestsRuntime/Private/Generated/AgentGeneratedPackagedNetworkTest.cpp",
                            "run_filter": "B_Test_AgentGeneratedPackagedClientFire_DamagesRemoteClient",
                        },
                    }
                ],
            )
            graph_text = Path(result["required_runner"]["build_graph"]).read_text(encoding="utf-8")

        self.assertFalse(result["executed"])
        self.assertEqual(result["status"], "requires_runner")
        self.assertEqual(result["execution_plan"]["required_runner"], "packaged_client_server")
        self.assertEqual(result["execution_plan"]["steps"][1]["name"], "start_dedicated_server")
        self.assertEqual(result["execution_plan"]["steps"][2]["client_count"], 2)
        self.assertEqual(
            result["execution_plan"]["steps"][3]["automation_name"],
            "Project.CQTest.ShooterTests.Generated.Network.FLyraGenerated_Sample.B_Test_FireDamage",
        )
        self.assertEqual(result["required_runner"]["status"], "planned")
        self.assertEqual(result["required_runner"]["client_count"], 2)
        self.assertIn("AutomationPlatform.TargetAutomationWithProfiler", graph_text)
        self.assertIn("-CustomModuleRoles=&quot;LyraClient:Client+LyraServer:Server&quot;", graph_text)
        self.assertIn("-cook -iterate -skipstage", graph_text)
        self.assertIn("-WithServer=true", graph_text)
        self.assertIn("-ClientCount=2", graph_text)

    def test_packaged_runner_summary_detects_launch_failure_after_ready(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            log = Path(temp) / "runuat.log"
            log.write_text(
                "\n".join(
                    [
                        "Adding Win64 StagedBuild | Configuration: Development",
                        "Test AutomationPlatform.TargetAutomationWithProfiler(...) is ready to run",
                        "Test AutomationPlatform.TargetAutomationWithProfiler(...) threw an exception during launch. Skipping test. Ex: System.IO.IOException: file is being used by another process.",
                        "AutomationPlatform.TargetAutomationWithProfiler(...) result=Invalid",
                    ]
                ),
                encoding="utf-8",
            )

            summary = _parse_run_log(log)

        self.assertTrue(summary["build_discovery_succeeded"])
        self.assertTrue(summary["test_ready"])
        self.assertTrue(summary["launch_failed"])
        self.assertFalse(summary["gauntlet_started"])
        self.assertIn("result=Invalid", summary["result"])

    def test_packaged_runner_quarantines_stale_shared_windows_stage(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stale_stage = root / "Saved" / "StagedBuilds" / "Windows"
            stale_stage.mkdir(parents=True)
            (stale_stage / "LyraGame.exe").write_bytes(b"old")

            destination = Path(_quarantine_shared_game_stage(root, "Win64", "stamp"))

            self.assertFalse(stale_stage.exists())
            self.assertEqual(destination, root / "Saved" / "LyraTestAgentQuarantine" / "Windows_stamp")
            self.assertEqual((destination / "LyraGame.exe").read_bytes(), b"old")


if __name__ == "__main__":
    unittest.main()
