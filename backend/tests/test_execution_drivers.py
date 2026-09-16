from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.config import UnrealProjectConfig
from app.services.automation import (
    AutomationRunCreate,
    AutomationService,
    EditorExperimentConfig,
    EditorMatrixRunCreate,
)
from app.services.execution_drivers import create_default_driver_registry
from app.services.execution_drivers.registry import ExecutionDriverRegistry
from app.services.performance import PerformanceCollector


class ExecutionDriverPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        project_root = root / "Lyra"
        self.config = UnrealProjectConfig(
            name="LyraStarterGame",
            engine_root=root / "UnrealEngine",
            project_root=project_root,
            uproject_path=project_root / "LyraStarterGame.uproject",
            package_name="com.example.lyra",
            default_map="/ShooterMaps/Maps/L_Expanse",
            android_apk=project_root / "LyraClient.apk",
            windows_client_exe=project_root / "LyraGame.exe",
            windows_server_exe=project_root / "LyraServer.exe",
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_default_registry_contains_explicit_trusted_drivers(self) -> None:
        registry = create_default_driver_registry(self.config, PerformanceCollector())

        self.assertEqual(
            {driver.id for driver in registry.list()},
            {
                "gauntlet.native",
                "unreal.target_automation",
                "unreal.cqtest_profiled",
                "unreal.editor_cqtest",
                "unreal.editor_pie_profiled",
            },
        )

    def test_duplicate_driver_registration_is_rejected(self) -> None:
        defaults = create_default_driver_registry(self.config, PerformanceCollector())
        registry = ExecutionDriverRegistry()
        driver = defaults.get("gauntlet.native")
        registry.register(driver)

        with self.assertRaisesRegex(ValueError, "already registered"):
            registry.register(driver)

    def test_suite_and_run_expose_selected_driver(self) -> None:
        service = AutomationService(self.config)

        suite = next(item for item in service.list_suites() if item["id"] == "automation_driver_target")
        run = service.create_run(
            AutomationRunCreate(
                suite_id="automation_driver_target",
                target_id="android_device",
                device_id="android-001",
                run_test="Project.CQTest.Smoke",
            )
        )

        self.assertEqual(suite["driver_id"], "unreal.target_automation")
        self.assertEqual(run["driver_id"], "unreal.target_automation")
        self.assertIn("-platform=Android", run["command"])
        self.assertIn("-Devices=Android:android-001", run["command"])

    def test_windows_and_android_use_the_same_driver_contract_with_platform_specific_arguments(self) -> None:
        service = AutomationService(self.config)
        android = service.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="android_device",
                device_id="android-002",
                run_test="B_Test_Smoke",
            )
        )
        windows = service.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="windows_client",
                run_test="B_Test_Smoke",
            )
        )

        self.assertEqual(android["driver_id"], windows["driver_id"])
        self.assertIn("-platform=Android", android["command"])
        self.assertNotIn("-AutomationHostAddress=", android["command"])
        self.assertIn("-platform=Win64", windows["command"])
        self.assertIn("-AutomationHostAddress=127.0.0.1", windows["command"])
        self.assertIn(str(self.config.project_root / "Saved" / "StagedBuilds" / "WindowsClient"), windows["command"])
        self.assertNotIn("-build=staged", windows["command"])

    def test_windows_insights_trace_is_started_by_cqtest_controller_not_process_startup(self) -> None:
        service = AutomationService(self.config)
        run = service.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="windows_client",
                run_test="B_Test_FireWeapon",
                performance_tool="unreal_insights",
            )
        )

        self.assertIn("-AutomationPlatformTraceFile=", run["command"])
        self.assertIn("-AutomationPlatformTraceChannels=", run["command"])
        self.assertNotIn("-trace=", run["command"])
        self.assertNotIn("-tracefile=", run["command"])
        self.assertTrue(run["trace_file_path"].endswith(f"{run['id']}.utrace"))

    def test_combined_windows_insights_run_uses_per_test_trace_directory(self) -> None:
        service = AutomationService(self.config)
        run = service.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="windows_client",
                run_test="Project.Test.One+Project.Test.Two",
                performance_tool="unreal_insights",
            )
        )

        self.assertIn("-AutomationPlatformTraceDirectory=", run["command"])
        self.assertNotIn("-AutomationPlatformTraceFile=", run["command"])
        self.assertIn("Project.Test.One+Project.Test.Two", run["command"])

    def test_windows_non_insights_run_does_not_enable_unreal_trace(self) -> None:
        service = AutomationService(self.config)
        run = service.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_cqtest",
                target_id="windows_client",
                run_test="B_Test_FireWeapon",
                performance_tool="csv_profiler",
            )
        )

        self.assertNotIn("-AutomationPlatformTraceFile=", run["command"])
        self.assertNotIn("-trace=", run["command"])

    def test_legacy_persisted_run_without_driver_id_is_mapped_by_suite(self) -> None:
        service = AutomationService(self.config)
        original = service.create_run(
            AutomationRunCreate(
                suite_id="gauntlet_boot",
                target_id="windows_client",
            )
        )
        original.pop("driver_id")

        restored = service._restore_automation(original, recover_interrupted=False)

        self.assertEqual(restored.driver_id, "gauntlet.native")

    def test_minimal_world_suite_uses_editor_without_game_map_or_profiler(self) -> None:
        service = AutomationService(self.config)
        run = service.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_minimal_cqtest",
                target_id="windows_client",
                run_test="CompareTeams_DistinguishesSameDifferentAndInvalidActors",
                performance_tool="none",
            )
        )

        self.assertEqual(run["driver_id"], "unreal.editor_cqtest")
        self.assertIn("UnrealEditor-Cmd.exe", run["command"])
        self.assertIn("-NullRHI", run["command"])
        self.assertIn("-NoSound", run["command"])
        self.assertNotIn("RunUAT", run["command"])
        self.assertNotIn("L_Expanse", run["command"])
        self.assertNotIn("-Map=", run["command"])
        self.assertNotIn("PerformanceTool", run["command"])

    def test_minimal_world_suite_rejects_maps_profilers_and_android(self) -> None:
        service = AutomationService(self.config)
        with self.assertRaisesRegex(ValueError, "does not accept a game map"):
            service.create_run(
                AutomationRunCreate(
                    suite_id="automation_platform_minimal_cqtest",
                    target_id="windows_client",
                    run_test="Lyra.Basic.MinimalWorld",
                    map_name="/ShooterMaps/Maps/L_Expanse",
                    performance_tool="none",
                )
            )
        with self.assertRaisesRegex(ValueError, "does not support performance capture"):
            service.create_run(
                AutomationRunCreate(
                    suite_id="automation_platform_minimal_cqtest",
                    target_id="windows_client",
                    run_test="Lyra.Basic.MinimalWorld",
                    performance_tool="csv_profiler",
                )
            )
        with self.assertRaisesRegex(ValueError, "does not support target kind android"):
            service.create_run(
                AutomationRunCreate(
                    suite_id="automation_platform_minimal_cqtest",
                    target_id="android_device",
                    device_id="android-1",
                    run_test="Lyra.Basic.MinimalWorld",
                    performance_tool="none",
                )
            )

    def test_editor_pie_suite_generates_real_rhi_profile_and_command(self) -> None:
        service = AutomationService(self.config)
        run = service.create_run(
            AutomationRunCreate(
                suite_id="automation_platform_editor_pie",
                target_id="windows_editor",
                run_test="Lyra.Editor.Performance.Profile",
                map_name="/Game/Maps/EditorPerf",
                performance_tool="csv_profiler",
                editor_experiment=EditorExperimentConfig(
                    rhi="dx12",
                    scalability="high",
                    data_layer_set="fx_off",
                    data_layers=[{"name": "FX", "state": "unloaded"}],
                    warmup_seconds=5,
                    sample_seconds=10,
                ),
            )
        )

        self.assertEqual(run["driver_id"], "unreal.editor_pie_profiled")
        self.assertIn("UnrealEditor.exe", run["command"])
        self.assertIn("-dx12", run["command"])
        self.assertNotIn("-NullRHI", run["command"])
        self.assertIn("LyraEditorPerfProfile=", run["command"])
        self.assertEqual(run["editor_experiment"]["data_layer_set"], "fx_off")
        profile_path = Path(run["report_path"]) / "EditorExperimentProfile.json"
        self.assertTrue(profile_path.exists())
        profile = profile_path.read_text(encoding="utf-8")
        self.assertIn('"state": "unloaded"', profile)
        self.assertIn('"sample_seconds": 10', profile)

    def test_editor_matrix_expands_rhi_quality_layers_and_repeats(self) -> None:
        service = AutomationService(self.config)
        result = service.create_editor_matrix_runs(
            EditorMatrixRunCreate(
                execute=False,
                map_name="/Game/Maps/EditorPerf",
                rhis=["dx11", "dx12"],
                scalability_levels=["high", "epic"],
                data_layer_sets=[
                    {"name": "baseline", "layers": []},
                    {"name": "fx_off", "layers": [{"name": "FX", "state": "unloaded"}]},
                ],
                repeat_count=2,
            )
        )

        self.assertEqual(result["count"], 16)
        self.assertEqual({run["target_id"] for run in result["runs"]}, {"windows_editor"})
        self.assertEqual(
            {run["editor_experiment"]["repeat_index"] for run in result["runs"]},
            {1, 2},
        )

    def test_editor_matrix_comparison_uses_variant_medians_and_control_delta(self) -> None:
        service = AutomationService(self.config)
        result = service.create_editor_matrix_runs(
            EditorMatrixRunCreate(
                execute=False,
                map_name="/Game/Maps/EditorPerf",
                rhis=["dx11", "dx12"],
                scalability_levels=["high"],
                repeat_count=2,
            )
        )
        for run_data in result["runs"]:
            run = service.runs[run_data["id"]]
            run.status = "passed"
            if run.editor_experiment["rhi"] == "dx11":
                value = 20.0 if run.editor_experiment["repeat_index"] == 1 else 22.0
            else:
                value = 15.0 if run.editor_experiment["repeat_index"] == 1 else 17.0
            run.performance_summary = {
                "avg_frame_time_ms": value,
                "avg_fps": 1000.0 / value,
            }

        listed = [
            run for run in service.list_runs()
            if (run.get("editor_experiment") or {}).get("matrix_id") == result["matrix_id"]
        ]
        dx11 = next(run for run in listed if run["editor_experiment"]["rhi"] == "dx11")
        dx12 = next(run for run in listed if run["editor_experiment"]["rhi"] == "dx12")

        self.assertTrue(dx11["editor_comparison"]["is_control"])
        self.assertEqual(dx11["editor_comparison"]["median_metrics"]["avg_frame_time_ms"], 21.0)
        self.assertFalse(dx12["editor_comparison"]["is_control"])
        self.assertEqual(dx12["editor_comparison"]["median_metrics"]["avg_frame_time_ms"], 16.0)
        self.assertAlmostEqual(
            dx12["editor_comparison"]["delta_percent"]["avg_frame_time_ms"],
            -23.81,
            places=2,
        )

    def test_editor_pie_suite_rejects_missing_profile_and_null_performance_tool(self) -> None:
        service = AutomationService(self.config)
        with self.assertRaisesRegex(ValueError, "require editor_experiment"):
            service.create_run(
                AutomationRunCreate(
                    suite_id="automation_platform_editor_pie",
                    target_id="windows_editor",
                    map_name="/Game/Maps/EditorPerf",
                )
            )
        with self.assertRaisesRegex(ValueError, "require CSV Profiler or Unreal Insights"):
            service.create_run(
                AutomationRunCreate(
                    suite_id="automation_platform_editor_pie",
                    target_id="windows_editor",
                    map_name="/Game/Maps/EditorPerf",
                    performance_tool="none",
                    editor_experiment=EditorExperimentConfig(),
                )
            )


if __name__ == "__main__":
    unittest.main()
