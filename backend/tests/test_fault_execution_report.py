from __future__ import annotations

import unittest
import json
import tempfile
from pathlib import Path

from pydantic import ValidationError

from app.services.fault_execution_report import assess_effect, build_fault_execution_report
from app.services.fault_workload import FaultWorkload, require_workload_capability
from app.services.performance_faults import FaultPlanConfig, FaultRequest, generate_fault_plan
from app.services.chaos import ChaosFaultChainStep


class FaultReportTests(unittest.TestCase):
    start = 1_700_000_000_000_000_000

    def frames(self, during=10, component=2, *, field="game_thread_ms"):
        return [{"timestamp_ns": self.start + (index - 200) * 10_000_000,
                 "frame_time_ms": during if index >= 200 else 10,
                 field: component if index >= 200 else 2} for index in range(401)]

    def test_execution_success_with_missing_effect_is_inconclusive(self):
        fault = {"id": "churn", "type": "memory_churn", "duration_seconds": 10,
                 "workload": {"target_allocations_per_sec": 1000, "max_mib_per_sec": 200}}
        report = build_fault_execution_report(fault, {"actual_start_ns": str(self.start)}, {
            "event": "performance_fault_stopped", "actual_end_ns": str(self.start + 10_030_000_000),
            "stop_requested_ns": str(self.start + 10_000_000_000), "restoration_verified": True,
            "workload_evidence": {"elapsed_seconds": 10, "released": True, "stopped": True,
                "allocation_count": 9500, "achieved_allocation_per_second": 950, "live_bytes": 0}},
        )
        self.assertEqual(report["execution"]["status"], "completed")
        self.assertEqual(report["performance_observation"]["status"], "inconclusive")
        self.assertEqual(report["recovery"]["status"], "completed")
        self.assertAlmostEqual(report["recovery"]["stop_confirmation_seconds"], 0.03)

    def test_valid_unchanged_measurements_are_not_observed(self):
        effect = assess_effect(self.frames(), [], "game_thread_cpu", self.start, self.start + 2_000_000_000)
        self.assertEqual(effect["status"], "not_observed")
        self.assertEqual(effect["frame_effect"], "not_observed")

    def test_component_regression_does_not_claim_frame_impact(self):
        effect = assess_effect(self.frames(component=8, field="render_thread_ms"), [], "render_thread_cpu",
                               self.start, self.start + 2_000_000_000)
        self.assertEqual(effect["status"], "confirmed")
        self.assertEqual(effect["frame_effect"], "not_observed")
        self.assertEqual(effect["metrics"][1]["source"], "frame_telemetry")

    def test_invalid_or_missing_windows_never_claim_no_effect(self):
        frames = self.frames()
        self.assertEqual(assess_effect(frames, [], "gpu", self.start, self.start + 2_000_000_000,
                                      comparable=False)["status"], "inconclusive")
        partial = [point for point in frames if point["timestamp_ns"] < self.start + 300_000_000]
        self.assertEqual(assess_effect(partial, [], "game_thread_cpu", self.start,
                                      self.start + 2_000_000_000)["status"], "inconclusive")

    def test_injector_counts_cannot_confirm_performance_effect(self):
        report = build_fault_execution_report({"type": "memory_bandwidth", "duration_seconds": 2}, {}, {
            "event": "performance_fault_stopped", "restoration_verified": True,
            "workload_evidence": {"operation_count": 1000, "processed_bytes": 999999999,
                                  "work_time_ms": 9999, "released": True}}, frames=[])
        self.assertEqual(report["performance_observation"]["status"], "inconclusive")

    def test_limited_execution_and_timeout_remain_separate(self):
        fault = {"type": "memory_churn", "duration_seconds": 2, "workload": {"target_allocations_per_sec": 1000}}
        finished = {"event": "performance_fault_stopped", "restoration_verified": True,
            "workload_evidence": {"elapsed_seconds": 2, "allocation_count": 10,
                "achieved_allocation_per_second": 5, "released": True, "limited_reasons": {"byte_budget": 50}}}
        report = build_fault_execution_report(fault, {}, finished)
        self.assertEqual(report["execution"]["status"], "limited")
        self.assertIn("byte_budget", report["execution"]["limited_reasons"])
        timed_out = build_fault_execution_report(fault, {}, {**finished,
            "event": "performance_fault_failed", "task_status": "timed_out", "restoration_verified": False})
        self.assertEqual(timed_out["execution"]["status"], "failed")
        self.assertEqual(timed_out["recovery"]["status"], "timed_out")

    def test_late_cleanup_updates_recovery_without_erasing_timeout_failure(self):
        finished = {"event": "performance_fault_failed", "task_status": "timed_out",
                    "restoration_verified": False, "stop_requested_ns": self.start + 2_000_000_000,
                    "actual_end_ns": self.start + 7_000_000_000}
        cleanup = {"event": "performance_fault_failed", "task_status": "completed_after_timeout",
                   "actual_end_ns": self.start + 8_000_000_000, "restoration_verified": True,
                   "workload_evidence": {"elapsed_seconds": 2, "operation_count": 10,
                                         "released": True, "live_bytes": 0}}
        report = build_fault_execution_report({"type": "render_thread_cpu", "duration_seconds": 2},
                                             {"actual_start_ns": self.start}, finished, cleanup=cleanup)
        self.assertEqual(report["execution"]["status"], "failed")
        self.assertEqual(report["recovery"]["status"], "timed_out")
        self.assertTrue(report["recovery"]["completed"])
        self.assertTrue(report["recovery"]["confirmed_after_deadline"])
        self.assertEqual(report["recovery"]["stop_confirmation_seconds"], 6)
        self.assertEqual(report["actual"]["duration_seconds"], 2)

    def test_phase_duration_is_derived_and_frozen(self):
        workload = FaultWorkload(ramp_up_seconds=10, hold_seconds=10, ramp_down_seconds=5, max_live_mib=128)
        fault = FaultRequest(type="memory_retention", intensity=100, workload=workload)
        self.assertEqual(fault.duration_seconds, 25)
        self.assertEqual(fault.workload_version, 3)
        plan = generate_fault_plan(FaultPlanConfig(seed=42, faults=[fault]))
        self.assertEqual(plan.faults[0].duration_seconds, 25)
        self.assertEqual(plan.faults[0].workload.hold_seconds, 10)
        self.assertEqual(ChaosFaultChainStep(type="memory_retention", intensity=100,
                                           workload=workload).duration_seconds, 25)
        with self.assertRaises(ValidationError):
            FaultRequest(type="memory_retention", duration_seconds=10, workload=workload)
        with self.assertRaises(ValidationError):
            FaultWorkload(ramp_up_seconds=1, hold_seconds=1)
        with self.assertRaises(ValidationError):
            FaultWorkload(ramp_up_seconds=10, hold_seconds=10, ramp_down_seconds=20)

    def test_v3_requires_correct_runtime_and_retains_legacy_profiles(self):
        new = FaultRequest(type="memory_churn", workload=FaultWorkload(target_allocations_per_sec=1000, max_mib_per_sec=200))
        self.assertEqual(new.workload_version, 3)
        with self.assertRaises(RuntimeError):
            require_workload_capability(new.model_dump(), {"workload_version": 2})
        require_workload_capability(new.model_dump(), {"workload_version": 3})
        legacy = FaultRequest(type="memory_retention", workload=FaultWorkload(growth_seconds=2))
        self.assertEqual(legacy.workload_version, 2)
        explicit = FaultRequest(type="memory_bandwidth", workload_version=3)
        self.assertEqual(explicit.workload_version, 3)

    def test_matched_control_prevents_scene_change_from_becoming_fault_effect(self):
        frames = self.frames(during=20, component=8)
        reference = [{**point, "frame_time_ms": 20, "game_thread_ms": 8} for point in frames[:200]]
        effect = assess_effect(frames, [], "game_thread_cpu", self.start, self.start + 2_000_000_000,
                               baseline_frames=reference, comparison_basis="control_run_time_aligned")
        self.assertEqual(effect["status"], "not_observed")
        self.assertEqual(effect["comparison_basis"], "control_run_time_aligned")

    def test_timeout_report_is_persisted_after_cleanup_attempt(self):
        from app.database import Database
        from app.services.execution_queue import PersistentExecutionQueue
        from app.services.performance_fault_service import PerformanceFaultService, PerformanceFaultRunCreate

        class Bridge:
            cleaned = False
            def query_performance_fault(self, *args):
                return {"capabilities": {"workload_version": 3, "memory_bandwidth": True}}
            def begin_observation_window(self, *args): return {}
            def start_performance_fault(self, device, fault):
                return "request", {"actual_start_ns": str(FaultReportTests.start)}
            def wait_performance_fault_finished(self, *args):
                return {"event": "performance_fault_failed", "task_status": "timed_out", "detail": "stop timed out",
                        "fault_id": "fault-001", "actual_end_ns": str(FaultReportTests.start + 2_000_000_000),
                        "restoration_verified": False, "workload_evidence": {"workload_version": 3,
                            "operation_count": 10, "processed_bytes": 1000, "released": False}}
            def stop_performance_fault(self, *args, **kwargs):
                self.cleaned = True
                return self.wait_performance_fault_finished()
            def end_observation_window(self, *args): return {}

        class Context:
            def raise_if_cancelled(self): pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database.for_sqlite(root / "platform.db")
            bridge = Bridge()
            service = PerformanceFaultService(database, PersistentExecutionQueue(database), bridge, object(), root / "runs")
            service._wait_until = lambda *args: None
            service._wait_for_stable_baseline = lambda *args: (True, {})
            created = service.create_run(PerformanceFaultRunCreate(target_platform="windows_client", device_id="test",
                plan=FaultPlanConfig(seed=42, faults=[FaultRequest(type="memory_bandwidth", workload_version=3)])))
            with self.assertRaisesRegex(RuntimeError, "stop timed out"):
                service.execute_job({"run_id": created["id"]}, Context())
            self.assertTrue(bridge.cleaned)
            report = json.loads((Path(created["artifact_dir"]) / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["fault_reports"][0]["recovery"]["status"], "timed_out")
            self.assertEqual(report["fault_reports"][0]["execution"]["status"], "failed")
            saved = service.get_run(created["id"])
            self.assertEqual(saved["status"], "failed")
            self.assertTrue(saved["evaluation"]["cleanup_errors"])


if __name__ == "__main__":
    unittest.main()
