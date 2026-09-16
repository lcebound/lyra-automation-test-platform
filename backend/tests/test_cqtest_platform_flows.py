from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import patch

from app.config import get_unreal_project_config
from app.services.adb import AdbService
from app.services.automation import (
    AutomationMatrixRunCreate,
    AutomationRunCreate,
    BuildGraphRunCreate,
    AutomationService,
)
from app.services.catalog import (
    TestCatalogService as CatalogService,
    TestCaseCreate as CaseCreate,
    TestCaseRunCreate as CaseRunCreate,
)
from app.services.ci import CiPipelineService
from app.services.performance import PerformanceCollector
from app.services.runner import RunCreate, TestRunner as BasicTestRunner


class CqStylePlatformFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = get_unreal_project_config()
        self.automation = AutomationService(self.config)

    def test_given_lyra_project_when_targets_are_loaded_then_android_client_and_server_exist(self):
        targets = {target["id"]: target for target in self.automation.list_targets()}

        self.assertIn("android_device", targets)
        self.assertIn("windows_client", targets)
        self.assertIn("windows_server", targets)
        self.assertTrue(targets["android_device"]["build_exists"])
        self.assertTrue(targets["windows_client"]["build_exists"])
        self.assertTrue(targets["windows_server"]["build_exists"])

    def test_given_gauntlet_boot_when_android_command_is_generated_then_uses_lyra_boot_test(self):
        run = self.automation.create_run(
            AutomationRunCreate(
                suite_id="gauntlet_boot",
                target_id="android_device",
                device_id="cqtest-device",
                execute=False,
            )
        )

        self.assertEqual(run["status"], "dry_run")
        self.assertIn("RunUnreal", run["command"])
        self.assertIn("-platform=Android", run["command"])
        self.assertIn("-Tests=LyraTest.BootTest", run["command"])
        self.assertIn("-CustomModuleRoles=LyraClient:Client", run["command"])
        self.assertIn("-IgnoreEnsures=true", run["command"])

    def test_given_csv_profiler_default_when_command_is_generated_then_upload_dir_is_set_without_profile_seconds(self):
        run = self.automation.create_run(
            AutomationRunCreate(
                suite_id="automation_driver_target",
                target_id="android_device",
                device_id="cqtest-device",
                execute=False,
                run_test="B_Test_FireWeapon",
            )
        )

        self.assertEqual(run["performance_tool"], "csv_profiler")
        self.assertIn("-uploaddir=", run["command"])
        self.assertNotIn("-ProfileSeconds=", run["command"])
        self.assertIn("-ClientExecCmds=", run["command"])
        self.assertIn("CsvProfile STARTFILE=", run["command"])
        self.assertIn("-CsvProfile.csv", run["command"])
        self.assertIn("CsvProfile START", run["command"])
        self.assertNotIn("CsvProfile STARTFILE=E:", run["command"])
        self.assertTrue(run["upload_dir"].endswith("Performance"))
        self.assertIn("AutomationPlatformCache", run["command"])

    def test_given_cqtest_case_run_when_command_is_generated_then_uses_platform_gauntlet_entry(self):
        run = self.automation.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="android_device",
                device_id="cqtest-device",
                execute=False,
                run_test="B_Test_FireWeapon",
            )
        )

        self.assertEqual(run["performance_tool"], "csv_profiler")
        self.assertIn("-Tests=AutomationPlatform.TargetAutomationWithProfiler", run["command"])
        self.assertIn("-RunTest=B_Test_FireWeapon", run["command"])
        self.assertIn("-PerformanceTool=csv_profiler", run["command"])
        self.assertNotIn("-ProfileSeconds=", run["command"])
        self.assertIn("-CsvProfileName=", run["command"])
        self.assertNotIn("-Tests=UE.TargetAutomation", run["command"])
        self.assertNotIn("-ClientExecCmds=", run["command"])

    def test_given_case_run_helper_when_command_is_generated_then_defaults_to_platform_gauntlet_entry(self):
        with patch.object(self.automation, "_execute", return_value=None):
            run = self.automation.run_target_automation(
                target_platform="android",
                device_id="cqtest-device",
                run_test="B_Test_ReloadWeapon",
            )

        self.assertEqual(run["suite_id"], "automation_platform_cqtest")
        self.assertIn("-Tests=AutomationPlatform.TargetAutomationWithProfiler", run["command"])
        self.assertIn("-RunTest=B_Test_ReloadWeapon", run["command"])
        self.assertIn("-PerformanceTool=csv_profiler", run["command"])
        self.assertNotIn("-ProfileSeconds=", run["command"])

    def test_given_ci_apk_when_android_command_is_generated_then_gauntlet_uses_staged_build(self):
        ci_apk = Path(tempfile.gettempdir()) / "ci-artifacts" / "Lyra-CI.apk"
        run = self.automation.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="android_device",
                device_id="cqtest-device",
                execute=False,
                run_test="B_Test_FireWeapon",
                build_path=str(ci_apk),
            )
        )

        self.assertIn("-build=staged", run["command"])
        self.assertNotIn(str(ci_apk.resolve()), run["command"])

    def test_given_automation_driver_when_windows_command_is_generated_then_uses_target_automation(self):
        run = self.automation.create_run(
            AutomationRunCreate(
                suite_id="automation_driver_target",
                target_id="windows_client",
                device_id="local-win64",
                execute=False,
                run_test="Group:Project",
            )
        )

        self.assertEqual(run["status"], "dry_run")
        self.assertIn("-platform=Win64", run["command"])
        self.assertIn("-Tests=UE.TargetAutomation", run["command"])
        self.assertIn('-RunTest="Group:Project"', run["command"])
        self.assertIn("-CustomModuleRoles=LyraGame:Client+LyraClient:Client", run["command"])
        self.assertIn("-IgnoreEnsures=true", run["command"])
        self.assertIn("validation", run)
        self.assertEqual(run["validation"]["run_test"], "Group:Project")

    def test_given_windows_cqtest_when_command_is_generated_then_cold_start_is_hardened(self):
        run = self.automation.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="windows_client",
                device_id="local-win64",
                execute=False,
                run_test="B_Test_AgentGeneratedPickUpRifle_EquipsRifle",
            )
        )

        self.assertIn("-MaxDuration=900", run["command"])
        self.assertIn("-AutomationHostAddress=127.0.0.1", run["command"])
        self.assertIn("-EditorAssetRegistryCacheRoot=", run["command"])
        self.assertIn("SharedEditorAssetRegistry", run["command"])
        self.assertIn("-nosteam", run["command"])

    def test_given_android_cqtest_when_command_is_generated_then_lan_messaging_is_unchanged(self):
        run = self.automation.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="android_device",
                device_id="cqtest-device",
                execute=False,
                run_test="B_Test_FireWeapon",
            )
        )

        self.assertIn("-MaxDuration=600", run["command"])
        self.assertNotIn("-AutomationHostAddress=", run["command"])
        self.assertNotIn("-EditorAssetRegistryCacheRoot=", run["command"])

    def test_given_generated_filter_when_validated_then_static_match_is_returned(self):
        result = self.automation.validate_run_filter("B_Test_Jump")

        self.assertTrue(result["matched"])
        self.assertEqual(result["status"], "matched")
        self.assertTrue(any("B_Test_Jump" in match["text"] for match in result["matches"]))
        self.assertIn("Automation List", result["list_command"])

    def test_given_matrix_request_when_created_then_all_combinations_are_generated(self):
        result = self.automation.create_matrix_runs(
            AutomationMatrixRunCreate(
                suite_id="automation_driver_target",
                target_ids=["windows_client", "android_device"],
                device_ids=["device-a", "device-b"],
                execute=False,
                run_tests=["B_Test_A", "B_Test_B"],
                map_names=["/Engine/Maps/Entry"],
            )
        )

        self.assertEqual(result["count"], 6)
        self.assertTrue(all(run["status"] == "dry_run" for run in result["runs"]))
        self.assertEqual(
            sorted({run["target_id"] for run in result["runs"]}),
            ["android_device", "windows_client"],
        )

    def test_given_buildgraph_dry_run_when_created_then_xml_and_command_are_generated(self):
        run = self.automation.create_buildgraph_run(
            BuildGraphRunCreate(
                target_id="windows_client",
                execute=False,
                run_test="Project.CQTest.ShooterTests",
                map_name="/Engine/Maps/Entry",
            )
        )

        self.assertEqual(run["status"], "dry_run")
        self.assertIn("BuildGraph", run["command"])
        self.assertIn("Full Automation", run["command"])
        self.assertTrue(Path(run["script_path"]).exists())
        script = Path(run["script_path"]).read_text(encoding="utf-8")
        self.assertIn("Run Target Automation", script)
        self.assertIn("Project.CQTest.ShooterTests", script)

    def test_given_android_csv_profiler_when_statunit_exists_then_it_is_used_for_frame_time(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "profile.csv"
            csv_path.write_text(
                "FrameTime,FrameTime_StatUnit,PhysicalUsedMB\n"
                "33.3,16.6,1500\n"
                "34.0,16.7,1510\n",
                encoding="utf-8",
            )

            metrics = PerformanceCollector().metrics_from_csv_profiler(csv_path, prefer_stat_unit=True)

        self.assertEqual(metrics["frame_column"], "FrameTime_StatUnit")
        self.assertAlmostEqual(metrics["avg_frame_time_ms"], 16.65)
        self.assertGreater(metrics["avg_fps"], 59)

    def test_given_case_skip_reason_when_run_starts_then_run_is_recorded_as_skipped_and_junit_marks_skip(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")
            test_case = catalog.create_case(
                CaseCreate(
                    id="case.skip.prereq",
                    name="Skip Prereq Case",
                    framework="cqtest",
                    suite="ShooterTests",
                    description="Skipped while the device prerequisite is unavailable.",
                    target_platforms=["android"],
                    automation_path="Project.CQTest.SkipPrereq",
                    run_filter="SkipPrereq",
                    map_name="/Engine/Maps/Entry",
                    skip_reason="device prerequisite unavailable",
                    assumptions=["Android package is installed"],
                )
            )

            run = catalog.run_case(
                test_case["id"],
                CaseRunCreate(device_id="demo-device-001", target_platform="android"),
            )
            junit = catalog.junit_report(case_id=test_case["id"])

        self.assertEqual(run["status"], "skipped")
        self.assertEqual(run["performance_summary"]["skip_reason"], "device prerequisite unavailable")
        self.assertIn('<skipped message="Skipped: device prerequisite unavailable" />', junit)

    def test_given_failed_run_when_report_is_requested_then_artifacts_junit_and_diagnosis_are_grouped(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")
            test_case = catalog.create_case(
                CaseCreate(
                    id="case.report.failure",
                    name="Report Failure Case",
                    framework="cqtest",
                    suite="ShooterTests",
                    description="Fixture case for report center.",
                    target_platforms=["android"],
                    automation_path="Project.CQTest.ReportFailure",
                    run_filter="Missing.Filter",
                    map_name="/Engine/Maps/Entry",
                    tags=["fixture"],
                    status="ready",
                    priority=10,
                )
            )
            with catalog._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO test_case_runs (
                      id, case_id, case_name, device_id, target_platform, package_name,
                      status, started_at, finished_at, result_summary, log_excerpt,
                      performance_summary
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "run-report-failure",
                        test_case["id"],
                        test_case["name"],
                        "demo-device-001",
                        "android",
                        "com.example",
                        "failed",
                        "2026-07-06T00:00:00+00:00",
                        "2026-07-06T00:01:00+00:00",
                        "Automation Test not found: Missing.Filter",
                        "No automation tests matched Missing.Filter",
                        json.dumps(
                            {
                                "tool": "csv_profiler",
                                "sample_count": 0,
                                "artifacts": {
                                    "csv_paths": ["E:\\unreal\\Project\\LyraStarterGame\\Saved\\AutomationPlatformReports\\run\\Frame.csv"],
                                    "trace_paths": ["E:\\unreal\\Project\\LyraStarterGame\\Saved\\AutomationPlatformReports\\run\\Trace.utrace"],
                                },
                            }
                        ),
                    ),
                )

            report = catalog.run_report("run-report-failure")
            junit = catalog.junit_report_for_run("run-report-failure")

        self.assertEqual(report["diagnosis"]["primary_category"], "automation_test_not_found")
        self.assertEqual(report["junit"]["download_url"], "/api/test-case-runs/run-report-failure/junit.xml")
        self.assertIn("Frame.csv", report["performance_csv"]["paths"][0])
        self.assertIn("Trace.utrace", report["unreal_insights"]["trace_paths"][0])
        self.assertIn("<failure", junit)

    def test_given_android_vulkan_driver_crash_when_report_is_requested_then_gpu_is_primary_cause(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")
            log_path = Path(temp_dir) / "ClientOutput.log"
            log_path.write_text(
                "signal 11 (SIGSEGV), code 1; RenderThread\n"
                "#00 pc 00000000 /vendor/lib64/hw/vulkan.adreno.so "
                "(qglinternal::vkCmdBindPipeline(...)+4)\n"
                "Automation Test Queue Empty 0 tests performed.\n",
                encoding="utf-8",
            )
            run = {
                "status": "failed",
                "result_summary": "Gauntlet failed",
                "log_excerpt": "",
                "performance_summary": {
                    "tool": "csv_profiler",
                    "sample_count": 0,
                    "artifacts": {"raw_log_paths": [str(log_path)]},
                },
            }

            diagnosis = catalog._diagnose_run(run)

        self.assertEqual(diagnosis["primary_category"], "gpu_driver_crash")
        categories = [signal["category"] for signal in diagnosis["signals"]]
        self.assertNotIn("automation_test_not_found", categories)
        self.assertNotIn("automation_assertion", categories)

    def test_given_performance_tool_none_when_no_samples_then_missing_data_is_not_reported(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")
            run = {
                "status": "passed",
                "result_summary": "Gauntlet passed",
                "log_excerpt": "",
                "performance_summary": {"tool": "none", "sample_count": 0},
            }

            diagnosis = catalog._diagnose_run(run)

        self.assertEqual(diagnosis["primary_category"], "none")

    def test_given_new_case_when_created_then_performance_budget_shape_is_present_but_empty(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")
            test_case = catalog.create_case(
                CaseCreate(
                    id="case.performance.budget",
                    name="Performance Budget Case",
                    framework="cqtest",
                    suite="ShooterTests",
                    description="Budget model exists before concrete values are configured.",
                    target_platforms=["android"],
                    automation_path="Project.CQTest.PerformanceBudget",
                    run_filter="PerformanceBudget",
                    map_name="/Engine/Maps/Entry",
                )
            )

        self.assertIn("frame_time_statunit_ms", test_case["performance_budget"])
        self.assertTrue(all(value is None for value in test_case["performance_budget"].values()))

    def test_given_native_cqtest_when_catalog_initializes_then_registered_path_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")
            case = catalog.get_case("lyra.cqtest.animation.crouch_forward")
            configs = catalog.list_execution_configs("lyra.cqtest.animation.crouch_forward")

        expected_path = "Project.Functional Tests.ShooterTests.Actor.Animation.InputCrouchAnimationTest.PlayerCrouched_ForwardMovement"
        self.assertEqual(case["automation_path"], expected_path)
        self.assertEqual(case["run_filter"], expected_path)
        self.assertTrue(configs)
        self.assertTrue(all(config["run_filter"] == expected_path for config in configs))

    def test_generated_player_movement_cases_have_real_packaged_execution_configs(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            catalog = CatalogService(AdbService(), db_path=Path(temp_dir) / "catalog.db")

            expected = {
                "lyra.cqtest.movement.jump": "Player_JumpLeavesGroundAndLands",
                "lyra.cqtest.movement.crouch_stand": "Player_CrouchAndStandTransitions",
            }
            for case_id, method_name in expected.items():
                case = catalog.get_case(case_id)
                self.assertIsNotNone(case)
                self.assertEqual(case["category_id"], "functional")
                self.assertEqual(case["target_platforms"], ["windows", "android"])
                self.assertEqual(case["status"], "ready")
                self.assertIn("InputMovementStateTest", case["automation_path"])
                self.assertTrue(case["automation_path"].endswith(method_name))
                self.assertEqual(case["run_filter"], case["automation_path"])
                configs = catalog.list_execution_configs(case_id)
                self.assertEqual({config["target_platform"] for config in configs}, {"windows", "android"})
                self.assertTrue(all(config["run_filter"] == case["automation_path"] for config in configs))

    def test_given_ci_device_lease_when_manual_case_starts_then_collision_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "catalog.db"
            catalog = CatalogService(AdbService(), db_path=db_path)
            ci_service = CiPipelineService(catalog, db_path=db_path)
            ci_service._acquire_device_lease("device-001", "pipeline-001")
            payload = CaseRunCreate(
                device_id="device-001",
                target_platform="android",
            )

            with self.assertRaisesRegex(ValueError, "reserved by CI pipeline"):
                catalog._assert_device_lease(payload)

            catalog._assert_device_lease(
                payload.model_copy(update={"lease_owner": "pipeline-001"})
            )

    def test_given_real_android_device_when_smoke_run_starts_then_logcat_is_collected(self):
        device_id = self._first_adb_device()
        if not device_id:
            self.skipTest("No adb device connected.")
        if not self._package_installed(device_id, self.config.package_name):
            self.skipTest(f"{self.config.package_name} is not installed on {device_id}.")

        runner = BasicTestRunner(adb_service=AdbService())
        run = runner.create_run(
            RunCreate(
                name="CQ-style Lyra Android smoke",
                package_name=self.config.package_name,
                map_name=self.config.default_map,
                device_id=device_id,
                case_file="sample_tests/lyra_smoke.yaml",
            )
        )

        self.assertEqual(run["status"], "passed")
        self.assertGreaterEqual(len(run["logs"]), 1)
        self.assertTrue(
            any("LoadMap(/ShooterMaps/Maps/L_Expanse)" in line for line in run["logs"])
        )

    @staticmethod
    def _first_adb_device() -> str | None:
        adb = shutil.which("adb")
        if not adb:
            return None
        output = subprocess.check_output([adb, "devices"], text=True, timeout=5)
        for line in output.splitlines()[1:]:
            parts = line.split()
            if len(parts) == 2 and parts[1] == "device":
                return parts[0]
        return None

    @staticmethod
    def _package_installed(device_id: str, package_name: str) -> bool:
        adb = shutil.which("adb")
        if not adb:
            return False
        output = subprocess.check_output(
            [adb, "-s", device_id, "shell", "pm", "list", "packages", package_name],
            text=True,
            timeout=5,
        )
        return package_name in output


if __name__ == "__main__":
    unittest.main()
