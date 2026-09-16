from __future__ import annotations

import unittest
import json
import tempfile
from pathlib import Path

from pydantic import ValidationError

from app.services.performance_faults import (
    DetectionInterval,
    DetectorConfig,
    FaultPlanConfig,
    FaultRequest,
    GroundTruthInterval,
    RobustPerformanceDetector,
    ResourceTelemetryPoint,
    TelemetryPoint,
    evaluate_detections,
    generate_fault_plan,
)
from app.database import Database
from app.services.execution_queue import PersistentExecutionQueue
from app.services.performance_fault_service import PerformanceFaultRunCreate, PerformanceFaultService
from app.services.catalog import TestCaseRunCreate as CatalogRunCreate


class PerformanceFaultTests(unittest.TestCase):
    def test_frontend_submit_is_not_silently_blocked_by_native_validation(self):
        frontend = Path(__file__).resolve().parents[2] / "frontend"
        html = (frontend / "index.html").read_text(encoding="utf-8")
        javascript = (frontend / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="performanceFaultForm" class="performance-fault-form" novalidate', html)
        self.assertIn("validatePerformanceFaultForm(control)", javascript)
        self.assertIn("正在提交环境验证任务", javascript)
        self.assertRegex(html, r'<script src="\./app\.js\?v=[^"\s]+"></script>')
        self.assertNotIn('class="performance-fault-hero"', html)
        self.assertIn('class="performance-fault-layout"', html)
        self.assertIn('class="fault-form-actions"', html)
        self.assertIn("fault-score-grid", javascript)
        self.assertIn("followPerformanceFaultRun(created.id)", javascript)

    def test_legacy_recorded_windows_platform_is_normalized(self):
        request = CatalogRunCreate(device_id="local-windows-client", target_platform="windows")
        self.assertEqual(request.target_platform, "windows_client")

    def test_same_seed_produces_identical_plan(self):
        config = FaultPlanConfig(seed=42, faults=[
            FaultRequest(type="game_thread_cpu"),
            FaultRequest(type="memory_retention"),
        ])
        first = generate_fault_plan(config)
        second = generate_fault_plan(config)
        self.assertEqual(first.model_dump(), second.model_dump())
        self.assertEqual(first.digest, second.digest)

    def test_different_seed_changes_generated_plan(self):
        faults = [FaultRequest(type="game_thread_cpu")]
        self.assertNotEqual(
            generate_fault_plan(FaultPlanConfig(seed=1, faults=faults)).digest,
            generate_fault_plan(FaultPlanConfig(seed=2, faults=faults)).digest,
        )

    def test_control_validation_run_can_reference_calibration_control(self):
        config = FaultPlanConfig(seed=7, control=True, reference_control_run_id="calibration-run")
        self.assertEqual(config.reference_control_run_id, "calibration-run")

    def test_time_aligned_control_ignores_matching_dynamic_action(self):
        reference_start = 1_700_000_000_000_000_000
        current_start = reference_start + 60_000_000_000

        def series(start: int) -> list[TelemetryPoint]:
            return [TelemetryPoint(
                timestamp_ns=start + index * 100_000_000,
                frame_time_ms=28 if index >= 70 else 10,
                game_thread_ms=7 if index >= 70 else 2,
                render_thread_ms=26 if index >= 70 else 2,
                rhi_thread_ms=23 if index >= 70 else 2,
                gpu_frame_ms=25 if index >= 70 else 3,
            ) for index in range(120)]

        detector = RobustPerformanceDetector(
            reference_telemetry=series(reference_start),
            reference_anchor_ns=reference_start + 6_000_000_000,
            current_anchor_ns=current_start + 6_000_000_000,
        )
        self.assertEqual(detector.detect(series(current_start)), [])
        self.assertEqual(detector.last_metadata["baseline_source"], "control_run_time_aligned")

    def test_time_aligned_control_ignores_matching_memory_loading_curve(self):
        reference_start = 1_700_000_000_000_000_000
        current_start = reference_start + 60_000_000_000
        frames = lambda start: [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=10,
            game_thread_ms=2,
        ) for index in range(160)]
        resources = lambda start: [ResourceTelemetryPoint(
            timestamp_ns=start + index * 1_000_000_000,
            process_rss_mb=500 + max(0, index - 7) * 8,
        ) for index in range(16)]
        detector = RobustPerformanceDetector(
            reference_telemetry=frames(reference_start),
            reference_resources=resources(reference_start),
            reference_anchor_ns=reference_start + 6_000_000_000,
            current_anchor_ns=current_start + 6_000_000_000,
        )
        self.assertEqual(detector.detect(frames(current_start), resources(current_start)), [])
        self.assertTrue(detector.last_metadata["resource_time_aligned"])

    def test_safety_limits_and_sync_asset_are_validated(self):
        with self.assertRaises(ValidationError):
            FaultRequest(type="memory_retention", intensity=129)
        with self.assertRaises(ValidationError):
            FaultRequest(type="synchronous_asset_load")

    def test_fault_patterns_are_type_checked(self):
        self.assertEqual(FaultRequest(type="game_thread_cpu", pattern="ramp").pattern, "ramp")
        self.assertEqual(FaultRequest(type="memory_retention", pattern="growth").pattern, "growth")
        with self.assertRaises(ValidationError):
            FaultRequest(type="gpu", pattern="burst")
        with self.assertRaises(ValidationError):
            FaultRequest(type="synchronous_asset_load", asset_path="/Game/Test.Asset", pattern="ramp")

    def test_background_telemetry_invalidates_experiment_input(self):
        start = 1_700_000_000_000_000_000
        points = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=10,
            game_thread_ms=2,
            app_foreground=index < 50,
        ) for index in range(100)]
        detector = RobustPerformanceDetector()
        self.assertEqual(detector.detect(points), [])
        self.assertEqual(detector.last_metadata["status"], "invalid_environment")
        self.assertEqual(detector.last_metadata["quality"]["reason"], "application_not_foreground")

    def test_detector_finds_game_thread_interval_without_ground_truth_input(self):
        start = 1_700_000_000_000_000_000
        points = []
        for index in range(120):
            in_fault = 70 <= index <= 89
            points.append(TelemetryPoint(
                timestamp_ns=start + index * 100_000_000,
                frame_number=index,
                frame_time_ms=18 if in_fault else 10,
                game_thread_ms=14 if in_fault else 2 + (index % 3) * 0.05,
                render_thread_ms=2,
                gpu_frame_ms=3,
                physical_used_mb=500,
            ))
        detected = RobustPerformanceDetector().detect(points)
        self.assertEqual(len(detected), 1)
        self.assertEqual(detected[0].type, "game_thread_cpu")
        self.assertGreater(detected[0].confidence, 0.5)
        self.assertEqual(detected[0].evidence["metric"], "game_thread_ms")

    def test_missing_gpu_is_not_treated_as_zero(self):
        start = 1_700_000_000_000_000_000
        points = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=10,
            game_thread_ms=2,
            render_thread_ms=2,
            gpu_frame_ms=None,
            physical_used_mb=500,
        ) for index in range(80)]
        self.assertEqual(RobustPerformanceDetector().detect(points), [])

    def test_baseline_excludes_warmup_and_records_metric_specific_scales(self):
        start = 1_700_000_000_000_000_000
        points = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=30 if index < 20 else 10,
            game_thread_ms=8 if index < 20 else 2,
            render_thread_ms=2,
            gpu_frame_ms=3,
            process_rss_mb=500,
        ) for index in range(100)]
        detector = RobustPerformanceDetector()
        self.assertEqual(detector.detect(points), [])
        metadata = detector.last_metadata
        self.assertGreaterEqual(metadata["baseline_start_ns"], start + 2_000_000_000)
        self.assertEqual(metadata["baseline_metrics"]["game_thread_ms"]["scale"], 0.3)
        self.assertEqual(metadata["baseline_metrics"]["process_memory_mb"]["scale"], 4.0)

    def test_frame_attribution_uses_largest_effective_thread_delta(self):
        start = 1_700_000_000_000_000_000
        points = []
        for index in range(130):
            fault = 75 <= index <= 95
            points.append(TelemetryPoint(
                timestamp_ns=start + index * 100_000_000,
                frame_time_ms=22 if fault else 10,
                game_thread_ms=15 if fault else 2,
                render_thread_ms=6 if fault else 2,
                gpu_frame_ms=3,
                process_rss_mb=500,
            ))
        detected = RobustPerformanceDetector().detect(points)
        self.assertEqual(detected[0].type, "game_thread_cpu")
        self.assertIn("frame_time_regression", detected[0].secondary_signals)
        self.assertIn("render_thread_ms_regression", detected[0].secondary_signals)

    def test_synchronous_load_detector_accepts_a_single_hitch_with_load_evidence(self):
        start = 1_700_000_000_000_000_000
        points = []
        for index in range(100):
            hitch = index == 70
            points.append(TelemetryPoint(
                timestamp_ns=start + index * 100_000_000,
                frame_time_ms=120 if hitch else 10,
                game_thread_ms=110 if hitch else 2,
                render_thread_ms=2,
                gpu_frame_ms=3,
                process_rss_mb=500,
                load_event_count=1 if index >= 70 else 0,
            ))
        detected = RobustPerformanceDetector().detect(points)
        self.assertEqual(len(detected), 1)
        self.assertEqual(detected[0].type, "synchronous_asset_load")
        self.assertEqual(detected[0].detection_kind, "spike")

    def test_injector_private_sync_counter_is_not_detection_evidence(self):
        start = 1_700_000_000_000_000_000
        points = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=120 if index == 70 else 10,
            game_thread_ms=110 if index == 70 else 2,
            synchronous_load_count=1 if index >= 70 else 0,
        ) for index in range(100)]
        self.assertEqual(RobustPerformanceDetector().detect(points), [])

    def test_ambiguous_thread_attribution_is_reported_as_unknown(self):
        start = 1_700_000_000_000_000_000
        points = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=25 if 75 <= index <= 90 else 10,
            game_thread_ms=10 if 75 <= index <= 90 else 2,
            render_thread_ms=10 if 75 <= index <= 90 else 2,
            gpu_frame_ms=3,
        ) for index in range(120)]
        detected = RobustPerformanceDetector().detect(points)
        self.assertEqual(detected[0].type, "unknown_frame_degradation")
        self.assertFalse(detected[0].confidence_calibrated)
        self.assertEqual(detected[0].severity, "budget_violation")

    def test_component_regression_is_detected_when_masked_by_existing_gpu_bottleneck(self):
        start = 1_700_000_000_000_000_000
        points = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=35,
            game_thread_ms=13 if 75 <= index <= 95 else 4.5,
            render_thread_ms=34,
            gpu_frame_ms=34,
        ) for index in range(120)]
        detected = RobustPerformanceDetector().detect(points)
        self.assertEqual(len(detected), 1)
        self.assertEqual(detected[0].type, "game_thread_cpu")
        self.assertEqual(detected[0].category, "component_regression")
        self.assertEqual(detected[0].severity, "regression_only")
        self.assertFalse(detected[0].evidence["frame_impact"])

    def test_memory_retention_uses_slope_not_point_z_score(self):
        start = 1_700_000_000_000_000_000
        points = []
        for index in range(160):
            seconds = index / 10
            memory = 500 if seconds < 8 else 500 + (seconds - 8) * 4
            points.append(TelemetryPoint(
                timestamp_ns=start + index * 100_000_000,
                frame_time_ms=10,
                game_thread_ms=2,
                render_thread_ms=2,
                gpu_frame_ms=3,
                process_rss_mb=memory,
            ))
        detected = RobustPerformanceDetector().detect(points)
        memory = [item for item in detected if item.type == "memory_retention"]
        self.assertEqual(len(memory), 1)
        self.assertEqual(memory[0].category, "resource_state")
        self.assertGreater(memory[0].evidence["max_slope_mb_s"], 3.5)

    def test_memory_trend_uses_independent_resource_timestamps(self):
        start = 1_700_000_000_000_000_000
        frames = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=10,
            game_thread_ms=2,
        ) for index in range(160)]
        resources = [ResourceTelemetryPoint(
            timestamp_ns=start + index * 1_000_000_000,
            process_rss_mb=500 if index < 8 else 500 + (index - 8) * 5,
        ) for index in range(16)]
        detected = RobustPerformanceDetector().detect(frames, resources)
        self.assertEqual([item.type for item in detected], ["memory_retention"])

    def test_memory_churn_requires_allocation_and_free_rates(self):
        config = DetectorConfig(churn_rate_per_second=100)
        start = 1_700_000_000_000_000_000
        points = [TelemetryPoint(
            timestamp_ns=start + index * 100_000_000,
            frame_time_ms=10,
            game_thread_ms=2,
            process_rss_mb=500,
            allocation_rate=500 if 70 <= index <= 80 else 0,
            free_rate=450 if 70 <= index <= 80 else 0,
        ) for index in range(100)]
        detected = RobustPerformanceDetector(config=config).detect(points)
        self.assertEqual([item.type for item in detected], ["memory_churn"])

    def test_evaluator_reports_interval_and_classification_metrics(self):
        truth = [GroundTruthInterval(
            fault_id="fault-001",
            type="game_thread_cpu",
            actual_start_ns=1_000,
            actual_end_ns=2_000,
            actual_intensity=8,
        )]
        detected = [DetectionInterval(
            start_ns=1_100,
            end_ns=2_100,
            type="game_thread_cpu",
            confidence=0.9,
            evidence={"metric": "game_thread_ms"},
        )]
        report = evaluate_detections(truth, detected, 10)
        self.assertEqual(report.precision, 1)
        self.assertEqual(report.recall, 1)
        self.assertEqual(report.f1, 1)
        self.assertGreater(report.mean_iou, 0.8)
        self.assertEqual(report.type_accuracy, 1)

    def test_control_run_measures_false_positives(self):
        false_alarm = DetectionInterval(
            start_ns=1_000,
            end_ns=2_000,
            type="gpu",
            confidence=0.8,
            evidence={"metric": "gpu_frame_ms"},
        )
        report = evaluate_detections([], [false_alarm], 3600)
        self.assertEqual(report.false_positives, 1)
        self.assertEqual(report.false_positives_per_hour, 1)
        self.assertEqual(report.precision, 0)
        self.assertEqual(report.recall, 1)

    def test_sync_load_uses_point_tolerance_and_memory_uses_observable_effect(self):
        truth = [
            GroundTruthInterval(
                fault_id="sync", type="synchronous_asset_load", actual_start_ns=1_000_000_000,
                actual_end_ns=1_010_000_000, actual_intensity=1,
            ),
            GroundTruthInterval(
                fault_id="memory", type="memory_retention", actual_start_ns=2_000_000_000,
                actual_end_ns=3_000_000_000, observable_effect_start_ns=2_100_000_000,
                observable_effect_end_ns=5_000_000_000, actual_intensity=32,
            ),
        ]
        detections = [
            DetectionInterval(start_ns=1_300_000_000, end_ns=1_300_000_001,
                              type="synchronous_asset_load", confidence=.9, evidence={}),
            DetectionInterval(start_ns=2_100_000_000, end_ns=5_000_000_000,
                              type="memory_retention", confidence=.9, evidence={}, category="resource_state", detection_kind="trend"),
        ]
        report = evaluate_detections(truth, detections, 10)
        self.assertEqual(report.f1, 1)
        self.assertEqual(report.mean_iou, 1)
        self.assertEqual(report.matches[0]["matching_method"], "observable_effect_iou")
        self.assertEqual(report.matches[1]["matching_method"], "point_tolerance_500ms")

    def test_run_reuses_queue_and_writes_separated_artifacts(self):
        class FakeBridge:
            stopped = False
            ended = False
            replay_payload = None

            def query_performance_fault(self, device_id):
                return {"capabilities": {"game_thread_cpu": True}}

            def begin_observation_window(self, device_id, session_id):
                return {"event": "observation_window_started"}

            def clear_events(self, device_id):
                return None

            def send(self, device_id, payload):
                self.replay_payload = payload

            def wait_for_event(self, device_id, event_names, timeout_seconds):
                if "replay_started" in event_names:
                    return {"event": "replay_started", "action_count": 2}
                return {"event": "replay_complete", "executed_actions": 2}

            def start_performance_fault(self, device_id, fault):
                return "request-1", {
                    "event": "performance_fault_started",
                    "actual_start_ns": 1_700_000_007_000_000_000,
                    "actual_intensity": fault["intensity"],
                }

            def wait_performance_fault_finished(self, device_id, request_id, timeout_seconds):
                return {
                    "event": "performance_fault_stopped",
                    "actual_end_ns": 1_700_000_009_000_000_000,
                    "detail": "duration_elapsed",
                }

            def stop_performance_fault(self, device_id, timeout_seconds=5):
                self.stopped = True
                return {"event": "performance_fault_stopped"}

            def end_observation_window(self, device_id, session_id):
                self.ended = True
                return {"event": "observation_window_stopped"}

        class FakeIngest:
            def telemetry_for_session(self, session_id, wait_for_final_seconds=0):
                start = 1_700_000_000_000_000_000
                return [TelemetryPoint(
                    timestamp_ns=start + index * 100_000_000,
                    frame_number=index,
                    frame_time_ms=18 if 70 <= index <= 90 else 10,
                    game_thread_ms=14 if 70 <= index <= 90 else 2,
                    render_thread_ms=2,
                    gpu_frame_ms=3,
                    physical_used_mb=500,
                ) for index in range(120)]

        class Context:
            def raise_if_cancelled(self):
                return None

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            database = Database.for_sqlite(root / "platform.db")
            queue = PersistentExecutionQueue(database)
            bridge = FakeBridge()
            recording_dir = root / "recordings"
            recording_dir.mkdir()
            (recording_dir / "recording-1.json").write_text(json.dumps({
                "id": "recording-1",
                "name": "Moving combat scenario",
                "map_name": "/Game/TestMap",
                "source_platform": "windows",
                "viewport": {"width": 1920, "height": 1080},
                "actions": [
                    {"at_ms": 0, "type": "move", "vector": [0, 1], "duration_ms": 1000},
                    {"at_ms": 20000, "type": "button", "name": "fire", "state": "press"},
                ],
            }), encoding="utf-8")
            service = PerformanceFaultService(database, queue, bridge, FakeIngest(), root / "artifacts")
            service._wait_until = lambda deadline, context: None
            created = service.create_run(PerformanceFaultRunCreate(
                target_platform="android",
                device_id="serial-1",
                plan=FaultPlanConfig(seed=9, recording_id="recording-1", faults=[FaultRequest(
                    type="game_thread_cpu", duration_seconds=2, intensity=8
                )]),
            ))
            job = queue.get(created["job_id"])
            self.assertEqual(job["kind"], "performance_fault_run")
            self.assertEqual(job["target_id"], "android:serial-1")
            report = service.execute_job({"run_id": created["id"]}, Context())
            artifact_dir = Path(created["artifact_dir"])
            self.assertTrue((artifact_dir / "ground_truth.jsonl").exists())
            self.assertTrue((artifact_dir / "telemetry.jsonl").exists())
            self.assertTrue((artifact_dir / "resource_telemetry.jsonl").exists())
            self.assertTrue((artifact_dir / "detector_manifest.json").exists())
            self.assertTrue((artifact_dir / "detections.json").exists())
            self.assertEqual(report["experiment_validity"], "valid")
            self.assertEqual(report["evaluation"]["f1"], 1)
            self.assertEqual(report["evaluation"]["environment"]["target_platform"], "android")
            self.assertEqual(report["scenario_replay"]["status"], "completed")
            self.assertEqual(report["recording_id"], "recording-1")
            self.assertEqual(bridge.replay_payload["action"], "start_replay")
            self.assertTrue(bridge.stopped)
            self.assertTrue(bridge.ended)


if __name__ == "__main__":
    unittest.main()
